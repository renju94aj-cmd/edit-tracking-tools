"""Timer snapshots of the live vector layer; compression uses only staged files."""
import datetime as dt
import hashlib
import os
import re
from pathlib import Path
import tempfile
import shutil
import zipfile
from concurrent.futures import ThreadPoolExecutor
from qgis.PyQt.QtCore import QTimer
from qgis.PyQt.QtWidgets import (QDialog,QFormLayout,QCheckBox,QSpinBox,QLineEdit,QPushButton,QHBoxLayout,QFileDialog,QLabel)
from qgis.core import QgsVectorFileWriter,QgsProject


def publish(stage, folder, prefix, layer_name):
    folder=Path(folder)
    label=re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', layer_name).strip(' .')[:80] or 'Layer'
    stamp=dt.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
    target=folder/('ETT_'+label+'_'+stamp+'.zip')
    if target.exists():
        target=folder/('ETT_'+label+'_'+stamp+'_'+dt.datetime.now().strftime('%f')+'.zip')
    marker=prefix.encode('ascii')
    legacy=re.compile(re.escape(prefix)+r'\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_\d{6}\.zip')
    fd,tmp=tempfile.mkstemp(suffix='.partial',dir=str(folder));os.close(fd)
    try:
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
            z.comment=marker
            for f in Path(stage).iterdir():
                if f.is_file():z.write(f,f.name)
        with zipfile.ZipFile(tmp) as z:
            if not z.namelist() or z.testzip() is not None:raise IOError('ZIP verification failed')
        os.replace(tmp,target)
        owned=[]
        for candidate in folder.glob('ETT_*.zip'):
            try:
                with zipfile.ZipFile(candidate) as z:
                    if z.comment==marker or (not z.comment and legacy.fullmatch(candidate.name)):
                        owned.append(candidate)
            except (OSError, zipfile.BadZipFile):
                continue
        # Always keep the newly verified snapshot; rotate only this dataset.
        older=sorted((f for f in owned if f!=target),key=lambda f:f.stat().st_mtime_ns,reverse=True)
        for old in older[1:]:old.unlink()
        return str(target)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
        shutil.rmtree(stage,ignore_errors=True)


class BackupController:
    def __init__(self,p):
        self.p=p;self.timer=QTimer();self.timer.timeout.connect(self.due)
        self.warning=QTimer();self.warning.setSingleShot(True);self.warning.timeout.connect(self.run)
        self.poll=QTimer();self.poll.timeout.connect(self.done)
        self.pool=ThreadPoolExecutor(max_workers=1);self.future=None;self.layer_id=None
        self.notice=None
    def select_layer(self,layer,force=False):
        ident=layer.id() if self.p._alive(layer) else None
        if ident==self.layer_id and not force:return
        self.timer.stop();self.warning.stop();self.layer_id=ident
        if ident and self.p.config.value('ETT/backup_enabled',False,type=bool):
            folder=self.p.config.value('ETT/backup_folder','',type=str)
            if folder and Path(folder).is_dir():
                self.timer.start(self.p.config.value('ETT/backup_minutes',10,type=int)*60000)
    def settings(self):
        p=self.p;layer=p.chosen_layer()
        d=QDialog(p.iface.mainWindow());d.setWindowTitle('Automatic rotating backup');form=QFormLayout(d)
        enabled=QCheckBox();enabled.setChecked(p.config.value('ETT/backup_enabled',False,type=bool))
        minutes=QSpinBox();minutes.setRange(1,1440);minutes.setValue(p.config.value('ETT/backup_minutes',10,type=int))
        folder=QLineEdit(p.config.value('ETT/backup_folder','',type=str));browse=QPushButton('Browse…')
        def choose():
            path=QFileDialog.getExistingDirectory(d,'Backup folder',folder.text())
            if path:folder.setText(path)
        browse.clicked.connect(choose);row=QHBoxLayout();row.addWidget(folder);row.addWidget(browse)
        notify=QCheckBox();notify.setChecked(p.config.value('ETT/backup_notify',True,type=bool))
        form.addRow('Enable',enabled);form.addRow('Interval (minutes)',minutes);form.addRow('Folder',row);form.addRow('Show 5-second notification',notify)
        form.addRow(QLabel('Keeps two ZIP snapshots per layer, including unsaved edits.'))
        save=QPushButton('Save settings');now=QPushButton('Backup now');buttons=QHBoxLayout();buttons.addWidget(save);buttons.addWidget(now);form.addRow(buttons)
        now.setEnabled(p._alive(layer))
        def apply(immediate=False):
            if (enabled.isChecked() or immediate) and (not folder.text().strip() or not Path(folder.text()).is_dir()):p.error('Select an existing backup folder');return
            for k,v in [('enabled',enabled.isChecked()),('minutes',minutes.value()),('folder',folder.text()),('notify',notify.isChecked())]:p.config.setValue('ETT/backup_'+k,v)
            self.select_layer(p.chosen_layer(),force=True)
            d.accept()
            if immediate:self.run()
        save.clicked.connect(lambda:apply());now.clicked.connect(lambda:apply(True));d.exec()
    def due(self):
        if not self.layer_id or self.future or self.warning.isActive():return
        if self.p.config.value('ETT/backup_notify',True,type=bool):
            self.p.iface.messageBar().pushMessage('ETT backup','Automatic backup starts in 5 seconds',duration=5);self.warning.start(5000)
        else:self.run()
    def run(self):
        if self.future:return
        p=self.p;layer=p.chosen_layer()
        if not p._alive(layer) or layer.id()!=self.layer_id:return
        folder=p.config.value('ETT/backup_folder','',type=str)
        if not folder or not Path(folder).is_dir():self.timer.stop();p.error('Backup folder unavailable');return
        stage=tempfile.mkdtemp(prefix='ett_backup_')
        try:
            source=layer.source().split('|')[0];shp=source.lower().endswith('.shp')
            opts=QgsVectorFileWriter.SaveVectorOptions();opts.driverName='ESRI Shapefile' if shp else 'GPKG';opts.fileEncoding='UTF-8'
            path=os.path.join(stage,'snapshot.shp' if shp else 'snapshot.gpkg')
            result=QgsVectorFileWriter.writeAsVectorFormatV3(layer,path,QgsProject.instance().transformContext(),opts)
            if result[0]!=QgsVectorFileWriter.WriterError.NoError:raise IOError(str(result))
            if shp and not all(Path(stage,'snapshot'+ext).is_file() for ext in ('.shp','.shx','.dbf')):raise IOError('Incomplete shapefile')
            try:
                if p.db is not None:p.db.backup(os.path.join(stage,'tracking.sqlite'))
            except Exception as exc:p._log_error('Optional backup history',exc)
            prefix='ETT_'+hashlib.sha256(p.key(layer).encode()).hexdigest()[:16]+'_'
            self.future=self.pool.submit(publish,stage,folder,prefix,layer.name());self.poll.start(250);p.toast('Backup in progress…')
        except Exception as exc:shutil.rmtree(stage,ignore_errors=True);p.error('Backup failed: '+str(exc))
    def done(self):
        if not self.future or not self.future.done():return
        self.poll.stop();future=self.future;self.future=None
        try:self.p.toast('Backup successful: '+Path(future.result()).name)
        except Exception as exc:self.p.error('Backup failed: '+str(exc))
    def close(self):
        self.timer.stop();self.warning.stop();self.poll.stop();self.pool.shutdown(wait=False)
