"""Review saved physical feature deletions and legacy missing originals."""
import logging
from qgis.PyQt.QtCore import Qt, QSize
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (QDockWidget,QWidget,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,
    QTableWidget,QTableWidgetItem,QAbstractItemView,QMessageBox,QComboBox)
from qgis.core import QgsGeometry,QgsProject,QgsCoordinateTransform,Qgis

class DeletedInspector(QDockWidget):
    def __init__(self,plugin):
        super().__init__("ETT · Deleted Features",plugin.iface.mainWindow())
        self.p=plugin
        self.dataset=plugin.dataset
        self.setObjectName('ETTDeletedInspectorDock')
        self.setAllowedAreas(Qt.DockWidgetArea.AllDockWidgetAreas)
        self.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetMovable|QDockWidget.DockWidgetFeature.DockWidgetFloatable|QDockWidget.DockWidgetFeature.DockWidgetClosable)
        self.setMinimumSize(220,100)
        self.setWindowTitle('ETT · Deleted Features')
        self.resize(720,400)
        body=QWidget();root=QVBoxLayout(body)
        root.setContentsMargins(5,5,5,5)
        legend=QLabel('Saved physical deletions and legacy missing originals. Select a row to locate its last known geometry. Mark verified removals intentional.')
        legend.setWordWrap(True);root.addWidget(legend)
        self.filter=QComboBox();self.filter.addItems(['Unresolved deletions','Intentional deletions','All deletions']);root.addWidget(self.filter)
        self.table=QTableWidget();self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(['Feature ID','Previous status','Last event','Saved event time','Review'])
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.table)
        buttons=QVBoxLayout();first=QHBoxLayout();second=QHBoxLayout()
        for text,method in [('Show Location',self.focus),('Mark Intentional',self.mark_intentional),
                            ('Unmark Intentional',self.unmark_intentional),('Link Selected Replacement',self.link_replacement),('Close',self.close)]:
            btn=QPushButton(text);btn.clicked.connect(method);(first if text in ('Show Location','Close') else second).addWidget(btn)
        buttons.addLayout(first);buttons.addLayout(second);root.addLayout(buttons)
        collapse=QPushButton('Collapse / Expand');collapse.setCheckable(True)
        compact=QWidget();layout=QVBoxLayout(compact);layout.setContentsMargins(2,2,2,2)
        layout.addWidget(collapse);layout.addWidget(body,1)
        collapse.toggled.connect(lambda checked:body.setVisible(not checked))
        self.setWidget(compact)
        plugin.iface.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea,self)
        saved=plugin.config.value("ETT/deleted_size",None)
        if isinstance(saved,QSize) and saved.isValid():self.resize(saved)
        self.rows=[];self.reload();self.filter.currentIndexChanged.connect(self.reload)
        self.table.itemDoubleClicked.connect(lambda _:self.focus())
        self.table.itemSelectionChanged.connect(self.focus)

    def reload(self,*args):
        if not self.p.dataset or self.p.dataset!=self.dataset:return
        self.rows=self.p.store().deleted_features(self.p.dataset,self.filter.currentIndex()!=0)
        self.rows=[r for r in self.rows if r['unit'].startswith('physical:')]
        if self.filter.currentIndex()==1:self.rows=[r for r in self.rows if r['intentional']]
        self.table.blockSignals(True);self.table.setSortingEnabled(False);self.table.clearSelection()
        self.table.setRowCount(len(self.rows))
        for i,row in enumerate(self.rows):
            for c,value in enumerate((row['feature'],row['previous_status'],row['last_operation'] or 'DELETED',row['last_change'] or '—','Intentional' if row['intentional'] else 'Unresolved')):
                item=QTableWidgetItem(str(value))
                if c==0:item.setData(Qt.ItemDataRole.UserRole,i)
                self.table.setItem(i,c,item)
        self.table.setSortingEnabled(True);self.table.blockSignals(False)
        self.setWindowTitle('Deleted Features — {}'.format(len(self.rows)))

    def selected(self):
        selection=self.table.selectionModel().selectedRows()
        if self.p.dataset!=self.dataset or len(selection)!=1:return None
        item=self.table.item(selection[0].row(),0)
        return self.rows[item.data(Qt.ItemDataRole.UserRole)] if item else None

    def focus(self):
        row=self.selected()
        if not row:return
        try:
            g=QgsGeometry();g.fromWkb(row['geom'])
            if g.isNull() or g.isEmpty():
                self.p.toast('No geometry for this feature; ID '+row['feature']);return
            layer=self.p.layer
            if layer is None:return
            bounds=g.boundingBox()
            crs=layer.crs();target=self.p.canvas.mapSettings().destinationCrs()
            if crs!=target:bounds=QgsCoordinateTransform(crs,target,QgsProject.instance()).transformBoundingBox(bounds)
            bounds.scale(1.8)
            self.p.canvas.setExtent(bounds);self.p.canvas.refresh()
            self.p.canvas.flashGeometries([g],crs,QColor('#e11d48'),QColor(255,255,255,0),4,500)
        except Exception as exc:self.p.error('Deleted location unavailable: '+str(exc))

    def mark_intentional(self):
        row=self.selected()
        if not row:return
        answer=QMessageBox.question(self,'Confirm Intentional Removal',
            'Is feature {} intentionally removed (e.g. verified duplicate cleanup)?\n'
            'This only acknowledges the missing feature, it never restores source geometry.\n'
            'The audit history remains.'.format(row['feature']),
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
        if answer!=QMessageBox.StandardButton.Yes:return
        try:
            self.p.store().review_feature_deletion(self.p.dataset,row['unit'])
            self.p.refresh_counts();self.reload()
        except Exception as exc:self.p.error('Could not acknowledge deletion: '+str(exc))

    def unmark_intentional(self):
        row=self.selected()
        if not row:return
        try:
            self.p.store().review_feature_deletion(self.p.dataset,row['unit'],False)
            self.p.refresh_counts();self.reload()
        except Exception as exc:self.p.error('Could not reopen deletion: '+str(exc))

    def link_replacement(self):
        row=self.selected();p=self.p
        if not row or p.layer is None:return
        record=row['unit']
        if record.startswith('physical:'):
            missing={r['unit'] for r in p.store().missing_baselines(p.dataset,True)}
            eligible=set(row.get('baseline_units',())) & missing
            if len(eligible)!=1:
                p.error('Link replacement requires exactly one missing original baseline. Other physical deletions can be acknowledged after review.');return
            row=dict(row,unit=next(iter(eligible)))
        if p.layer.isEditable() and p.layer.isModified():
            p.error('Save/rollback QGIS edits before linking a replacement');return
        selected=p.layer.selectedFeatureIds()
        if len(selected)!=1:
            p.error('Select exactly ONE replacement polygon on the tracked source layer before linking.');return
        fid=str(selected[0]);links=p.store().links(p.dataset)
        if not all(u.startswith('new:') for u in links.get(fid,())):
            p.error('The selected feature already has original lineage; replacement link not needed.');return
        try:
            oldg=QgsGeometry();oldg.fromWkb(row['geom'])
            f=p.layer.getFeature(int(fid));g=f.geometry()
            if not g or g.isNull() or oldg.isNull():raise ValueError('Missing replacement/original geometry')
            if not g.isGeosValid() or not oldg.isGeosValid():raise ValueError('Validate geometry before matching')
            if p.layer.geometryType()!=oldg.type():raise ValueError('Geometry families differ')
            if oldg.type()==Qgis.GeometryType.Polygon:
                intersection=oldg.intersection(g).area();union=oldg.combine(g).area()
                similarity=intersection/union if union>0 else 0
            else:
                similarity=1.0 if oldg.equals(g) else 0
            if similarity<0.85:raise ValueError('Location/geometry similarity below safe threshold (IoU {:.1%}). Review manually.'.format(similarity))
            answer=QMessageBox.question(self,'Link Verified Replacement',
                'Original unit {} → selected feature {}\nGeometry overlap similarity {:.1%}.\n'
                'Re-link this feature to its missing baseline as NOT PROCESSED?\n'
                'Source GIS geometry remains unchanged; SQLite lineage and audit are updated.\n'
                'The other newly-drawn logical unit is retired.'.format(row['unit'],fid,similarity),
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
            if answer!=QMessageBox.StandardButton.Yes:return
            p.store().backup(p.store().path+'.pre_replacement_backup.sqlite')
            p.store().reconcile(p.dataset,p.features(p.layer),maintenance={
                'operation':'RESTORE_REPLACEMENT','forced_matches':{fid:fid},
                'forced_units':{fid:{row['unit']}},'pins':{row['unit']:'not_processed'},
                'affected_current':{fid}})
            from .store import now_utc
            stamp=now_utc()
            with p.store().db:
                p.store().db.execute('INSERT INTO events(dataset,unit,feature,operation,edit_time,commit_time) '
                    'VALUES (?,?,?,?,?,?)',(p.dataset,row['unit'],fid,'RESTORE_REPLACEMENT',stamp,stamp))
            if record.startswith('physical:'):
                with p.store().db:p.store().db.execute("UPDATE feature_deletions SET flag='restored' WHERE dataset=? AND record=?",(p.dataset,record.split(':',1)[1]))
            p.sync_overlay();p.refresh_counts();self.reload()
        except Exception as exc:p.error('Replacement not linked: '+str(exc))

    def closeEvent(self,event):
        try:self.p.config.setValue('ETT/deleted_size',self.size())
        except Exception as exc:
            logging.getLogger(__name__).warning("deletions operation at original line 162 failed: %s", exc)
        if self.p.deleted_dialog is self:self.p.deleted_dialog=None
        try:self.p.iface.removeDockWidget(self)
        except (RuntimeError,ReferenceError):pass
        self.deleteLater()
        super().closeEvent(event)
