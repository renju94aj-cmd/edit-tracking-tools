"""Attribute-only production monitoring; no external history database."""
import os, shutil, uuid, datetime as dt, logging
from qgis.PyQt.QtCore import Qt,QTimer,QSettings,QProcess,QVariant
from qgis.PyQt.QtGui import QColor,QIcon,QAction,QKeySequence
from qgis.PyQt.QtWidgets import *
from qgis.core import *
from qgis.gui import QgsMapToolEmitPoint,QgsGui
from .backup import BackupController
from .comparison import Comparison
from .topology import TopologyWorkspace

STATUS='ET_STATUS'; STAMP='ET_STAMP'; RAW='ET_RAW'
class EditTrackingTools:
    def __init__(self,iface):
        self.iface=iface; self.canvas=iface.mapCanvas(); self.config=QSettings(); self.layer=None; self.connections=[]; self.busy=False; self.raw=None; self.earth_tool=None; self.comparison=None; self.active_mode=None; self.stopped_layer_id=None
        self.timer=QTimer(); self.timer.setSingleShot(True); self.timer.timeout.connect(self.refresh)
        self.backup=BackupController(self)
    def _alive(self,l):
        try:return l is not None and l.isValid() and QgsProject.instance().mapLayer(l.id()) is not None
        except RuntimeError:return False
    def chosen_layer(self):return QgsProject.instance().mapLayer(self.layers.currentData()) if self.layers.currentData() else None
    def key(self,l):return l.source()
    def toast(self,s):self.iface.messageBar().pushMessage('Edit Tracking Tools',str(s),duration=5)
    def error(self,s):self.iface.messageBar().pushWarning('Edit Tracking Tools',str(s))
    def _log_error(self,s,e):logging.getLogger(__name__).exception(s);self.error(str(e))
    def button(self,layout,title,fn):
        b=QPushButton(title);b.clicked.connect(fn);layout.addWidget(b);return b
    def initGui(self):
        self.dock=QDockWidget('Edit Tracking Tools 2.3.0 Beta 6',self.iface.mainWindow());w=QWidget();root=QVBoxLayout(w)
        root.setContentsMargins(5,5,5,5);root.setSpacing(3)
        w.setStyleSheet('''
        QWidget {font-family:Segoe UI,Arial;font-size:11px;}
        QComboBox,QDateTimeEdit {min-height:22px;border:1px solid #b8cad9;border-radius:4px;padding:2px;background:white;color:#182e47;}
        QPushButton {padding:3px 7px;border:1px solid #adbfce;border-radius:5px;background:#f0f5fa;color:#213c5b;}
        QPushButton:hover {background:#dcecfb;}
        QToolButton {background:#f2f6fc;border:1px solid #cad8e4;border-radius:5px;}
        QToolButton:hover {background:#d6e8f9;}
        ''')
        self.dock.setMinimumWidth(302)
        heading=QLabel("◈ EDIT TRACKING  v2.3.0 Beta 6");heading.setStyleSheet("color:#135c88;font-size:13px;font-weight:800;");root.addWidget(heading)
        self.layers=QComboBox();self.layers.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon);self.layers.setMinimumContentsLength(8);root.addWidget(self.layers);self.layers.currentIndexChanged.connect(self.layer_changed)
        self.state=QLabel('Stopped • Attribute-only');root.addWidget(self.state)
        grid=QGridLayout();grid.setSpacing(3);root.addLayout(grid);self.cards={}
        for i,k in enumerate(['Original Raw','Current Features','Not Processed','Total Processed','Total Processed (Raw)','Progress']):
            box=QWidget();box.setStyleSheet('QWidget {background:'+['#e7eefe','#e0f3fd','#ffeae7','#d9f6ed','#d9f6ed','#dcf4ef'][i]+';border-radius:5px;}');v=QVBoxLayout(box);v.setContentsMargins(5,3,4,3);v.setSpacing(0);title=QLabel(k);title.setStyleSheet('font-size:10px;font-weight:600;color:#34445a');v.addWidget(title);lab=QLabel('—');lab.setStyleSheet('font-size:17px;font-weight:bold;color:#132946');v.addWidget(lab);box.setFixedHeight(44);grid.addWidget(box,i//2,i%2);self.cards[k]=lab
        self.state.setStyleSheet("color:#a83232;font-weight:900")
        self.last=QLabel('Last worked: —');root.addWidget(self.last)
        row=QHBoxLayout();root.addLayout(row)
        self.start_btn=self.button(row,'Start',lambda:self.start('start'));self.resume_btn=self.button(row,'Resume',lambda:self.start('resume'));self.stop_btn=self.button(row,'Stop',self.stop)
        row=QHBoxLayout();root.addLayout(row);self.mark_processed_btn=self.button(row,'Mark processed',lambda:self.mark(1));self.mark_not_processed_btn=self.button(row,'Not processed',lambda:self.mark(0));self.button(row,'Colours',self.colors)
        row=QHBoxLayout();root.addLayout(row);self.button(row,'Auto backup',self.backup.settings);self.button(row,'Google Earth',self.earth_click);self.button(row,'⚙',self.earth_settings).setToolTip('Google Earth camera settings')
        self.backup_status=QLabel('Backup: configure folder');root.addWidget(self.backup_status)
        label=QLabel('DATE & TIME FILTER');label.setStyleSheet('color:#37678e;font-weight:700');root.addWidget(label)
        self.from_time=QDateTimeEdit();self.to_time=QDateTimeEdit()
        from qgis.PyQt.QtCore import QDateTime
        now=QDateTime.currentDateTime()
        for name,widget,value in [('From',self.from_time,now.addDays(-1)),('To',self.to_time,now)]:
            widget.setCalendarPopup(True);widget.setDisplayFormat('dd-MM-yy HH:mm:ss');widget.setDateTime(value);row=QHBoxLayout();row.addWidget(QLabel(name));row.addWidget(widget,1);root.addLayout(row)
        self.filtered=QLabel('Total Filtered: —');row=QHBoxLayout();root.addLayout(row);self.button(row,'Apply Filter',self.filter_dates);row.addWidget(self.filtered)
        health=QHBoxLayout();root.addLayout(health);self.health={};self.health_ids={};self.touched=set();self.manual_zero=set()
        for key in (RAW,STATUS,STAMP,'Untracked'):
            b=self.button(health,key+': —',lambda checked=False,k=key:self.select_health(k));self.health[key]=b
        root.addStretch(1)
        self.tabs=QTabWidget();self.tabs.setTabPosition(QTabWidget.TabPosition.South);self.tabs.addTab(w,'Dashboard')
        tw=QWidget();tl=QVBoxLayout(tw);tl.setContentsMargins(5,5,5,5);tl.setSpacing(3);tw.setStyleSheet(w.styleSheet());self.topology=TopologyWorkspace(self,tl);self.button(tl,'Feature Comparison…',self.compare);tl.addStretch(1);self.tabs.addTab(tw,'Topology');self.dock.setWidget(self.tabs)
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea,self.dock)
        self.toolbar=self.iface.addToolBar('Edit Tracking Tools');self.actions=[]
        for title,icon,fn in [('Dashboard','plugin_logo',self.dock.show),('Google Earth Pro','google_earth_pro',self.earth_click),('Remove NULL geometry','remove_null_geometry',self.topology.remove_null),('Mark not processed','mark_not_processed',lambda:self.mark(0)),('Mark processed','mark_reviewed',lambda:self.mark(1))]:
            a=QAction(QIcon(os.path.join(os.path.dirname(__file__),'icons',icon+'.png')),title,self.iface.mainWindow());a.triggered.connect(fn);self.toolbar.addAction(a);self.actions.append(a)
        self.shortcut_actions=[]
        manager=QgsGui.shortcutsManager()
        for action, name, default in [(self.actions[-2],'ETT Mark as Not Processed','Ctrl+Alt+N'),(self.actions[-1],'ETT Mark as Processed','Ctrl+Alt+P')]:
            action.setObjectName(name)
            manager.registerAction(action,default)
            self.shortcut_actions.append(action)
        p=QgsProject.instance();p.layersAdded.connect(self.reload_layers);p.layersRemoved.connect(self.reload_layers);self.reload_layers()
    def reload_layers(self,*args):
        if self.layer is not None and not self._alive(self.layer):self.stop()
        old=self.layers.currentData();self.layers.blockSignals(True);self.layers.clear();self.layers.addItem('No Layer',None)
        for l in QgsProject.instance().mapLayers().values():
            if isinstance(l,QgsVectorLayer) and l.isValid() and not l.customProperty('ett_error_overlay',False):self.layers.addItem(l.name(),l.id())
        i=self.layers.findData(old);self.layers.setCurrentIndex(max(0,i));self.layers.blockSignals(False);self.refresh()
    def layer_changed(self,*args):
        if self.layer is not None:self.stop()
        self.stopped_layer_id=None;self.topology.clear_all();self.refresh()
    def start(self,mode):
        l=self.chosen_layer()
        if not self._alive(l):self.error('Select a vector layer');return
        if self.layer is not None:return
        self.touched.clear();self.manual_zero.clear()
        try:
            names=l.fields().names();existing=STATUS in names or STAMP in names or RAW in names
            if (mode=='start' and existing) or (mode=='resume' and not existing):self.refresh();return
            vals={int(f[RAW]) for f in l.getFeatures() if RAW in names and not self.empty(f[RAW])}
            if len(vals)>1:raise ValueError('Conflicting ET_RAW values; resolve before tracking')
            if vals:raw=next(iter(vals))
            elif existing:
                raw,ok=QInputDialog.getInt(self.dock,'Original raw count','Enter verified original count (not current count)',0,0,2147483647)
                if not ok:return
            else:raw=l.featureCount()
            if raw<0:raise ValueError('Invalid original count')
            if not l.isEditable() and not l.startEditing():raise ValueError('Layer is not editable')
            l.beginEditCommand('Initialize tracking attributes')
            try:
                for n,t in [(RAW,QVariant.Int),(STATUS,QVariant.Int),(STAMP,QVariant.String)]:
                    if n not in l.fields().names() and not l.addAttribute(QgsField(n,t,len=32 if n==STAMP else 0)):raise ValueError('Cannot add '+n)
                for f in l.getFeatures():
                    for n,v in [(RAW,raw),(STATUS,0)]:
                        if self.empty(f[n]) and (n==RAW or not existing) and not l.changeAttributeValue(f.id(),l.fields().indexFromName(n),v):raise ValueError('Cannot initialize '+n)
                l.endEditCommand()
            except Exception:l.destroyEditCommand();raise
            self.layer=l;self.raw=raw;self.active_mode=mode;self.stopped_layer_id=None
            for sig,fn in [(l.geometryChanged,self.changed),(l.featureAdded,self.added),(l.attributeValueChanged,self.attr_changed),(l.featureDeleted,self.queue),(l.editingStopped,self.queue),(l.editingStarted,self.queue),(l.undoStack().indexChanged,self.queue)]:sig.connect(fn);self.connections.append((sig,fn))
            self.state.setText('● ACTIVE');self.state.setStyleSheet('color:#087b43;font-weight:900');self.renderer();self.backup.select_layer(l,True);self.refresh()
        except Exception as e:self.error(e)
    def stop(self,*args):
        if self._alive(self.layer):self.stopped_layer_id=self.layer.id()
        self.active_mode=None
        for sig,fn in self.connections:
            try:sig.disconnect(fn)
            except (RuntimeError,TypeError):pass
        self.connections=[];self.layer=None;self.raw=None;self.touched.clear();self.manual_zero.clear();self.backup.select_layer(None,True);self.state.setText('● STOPPED');self.state.setStyleSheet('color:#a83232;font-weight:900');self.refresh()
    def queue(self,*args):self.timer.start(150)
    def write(self,fid,status,added=False):
        l=self.layer
        if self.busy or not self._alive(l) or not l.isEditable():return
        self.busy=True
        try:
            values={STATUS:status,STAMP:dt.datetime.now().isoformat(timespec='seconds') if status else None}
            if added:values[RAW]=self.raw
            for n,v in values.items():
                if not l.changeAttributeValue(fid,l.fields().indexFromName(n),v):raise ValueError('Cannot write '+n)
        except Exception as e:self.error(e)
        finally:self.busy=False;self.queue()
    def changed(self,fid,*args):
        if not self.busy:self.touched.add(fid);self.manual_zero.discard(fid)
        self.write(fid,1)
    def added(self,fid,*args):
        self.touched.add(fid);self.manual_zero.discard(fid);self.write(fid,1,True)
    def attr_changed(self,fid,index,*args):
        if self._alive(self.layer) and self.layer.fields()[index].name() not in (RAW,STATUS,STAMP):self.changed(fid)
        self.queue()
    def mark(self,status):
        l=self.layer
        if not self._alive(l) or not l.isEditable():self.error('Start tracking and editing first');return
        l.beginEditCommand('Set production status')
        for fid in l.selectedFeatureIds():
            if status==0:self.manual_zero.add(fid)
            else:self.manual_zero.discard(fid)
            self.write(fid,status)
        l.endEditCommand();self.refresh()
    @staticmethod
    def empty(v):return QgsVariantUtils.isNull(v) or (isinstance(v,str) and not v.strip())
    @staticmethod
    def valid_stamp(v):
        try:dt.datetime.fromisoformat(str(v));return True
        except (ValueError,TypeError):return False
    def select_health(self,k):
        l=self.chosen_layer()
        if self._alive(l):l.selectByIds(list(self.health_ids.get(k,set())))
    def refresh(self,*args):
        l=self.chosen_layer();values=['—']*6;last='—';issues={k:set() for k in self.health};active=self.layer is not None;names=l.fields().names() if self._alive(l) else [];existing=any(k in names for k in (RAW,STATUS,STAMP));self.start_btn.setEnabled(self._alive(l) and not active and not existing);self.resume_btn.setEnabled(self._alive(l) and not active and existing);self.stop_btn.setEnabled(active)
        self.update_controls(l,active,existing)
        if self._alive(l):
            names=l.fields().names();n=p=un=0;raws=set();stamps=[]
            for f in l.getFeatures():
                n+=1
                if existing:
                    fid=f.id();rv=f[RAW] if RAW in names else None;sv=f[STATUS] if STATUS in names else None;tv=f[STAMP] if STAMP in names else None
                    try:
                        if self.empty(rv) or int(rv)<0 or float(rv)!=int(rv):issues[RAW].add(fid)
                    except (ValueError,TypeError,OverflowError):issues[RAW].add(fid)
                    if self.empty(sv) or sv not in (0,1):issues[STATUS].add(fid)
                    if sv==1 and not self.valid_stamp(tv):issues[STAMP].add(fid)
                    if active and fid in self.touched and fid not in self.manual_zero and (sv!=1 or not self.valid_stamp(tv)):issues['Untracked'].add(fid)
                if STATUS in names:
                    if f[STATUS]==1:p+=1
                    elif f[STATUS]==0:un+=1
                if RAW in names and f.id() not in issues[RAW]:raws.add(int(f[RAW]))
                if STAMP in names and self.valid_stamp(f[STAMP]):stamps.append(str(f[STAMP]))
            if len(raws)>1:issues[RAW].update(f.id() for f in l.getFeatures())
            raw=next(iter(raws)) if len(raws)==1 and not issues[RAW] else None;rp=raw-un if raw is not None and p+un==n else None
            values=[raw if raw is not None else '—',n,un if STATUS in names else '—',p if STATUS in names else '—',rp if rp is not None else '—',f'{100*rp/raw:.2f}%' if raw and rp is not None else '—'];last=max(stamps,default='—')
        for k,v in zip(self.cards,values):self.cards[k].setText(str(v))
        self.last.setText('Last worked: '+last)
        self.health_ids=issues
        for k,b in self.health.items():
            count=len(issues[k]);b.setText(k+': '+(str(count) if existing else '—'));b.setStyleSheet('color:'+('#c62828' if count else '#16803c')+';font-weight:bold');b.setToolTip('Select affected features: '+k)
    def update_controls(self,l,active,existing):
        valid=self._alive(l)
        stopped=valid and not active and existing and self.stopped_layer_id==l.id()
        green='background:#D1FAE5;color:#166534;border:1px solid #86CDA8;font-weight:bold;'
        red='background:#FECACA;color:#B91C1C;border:1px solid #E8A0A0;font-weight:bold;'
        dim='background:#F1F5F9;color:#94A3B8;border:1px solid #D5DEE7;'
        normal='background:#F0F5FA;color:#213C5B;border:1px solid #ADBFCE;'
        self.start_btn.setStyleSheet(green if (active and self.active_mode=='start') or (valid and not active and not existing) else dim)
        self.resume_btn.setStyleSheet(green if (active and self.active_mode=='resume') or (valid and not active and existing) else dim)
        self.stop_btn.setStyleSheet(red if stopped else normal if active else dim)
        text,color=('ACTIVE','#087b43') if active else ('NO LAYER SELECTED','#64748b') if not valid else ('STOPPED','#a83232') if stopped else ('READY TO RESUME','#087b43') if existing else ('READY TO START','#087b43')
        self.state.setText('● '+text);self.state.setStyleSheet('color:'+color+';font-weight:900')
        can_mark=active and valid and l.isEditable()
        for b in (self.mark_processed_btn,self.mark_not_processed_btn):b.setEnabled(can_mark)
        for a in self.shortcut_actions:a.setEnabled(can_mark)
    def earth_range(self):
        try:return max(25,min(10000,int(self.config.value('ETT/earth_range',150))))
        except (ValueError,TypeError):return 150
    def earth_settings(self):
        value,ok=QInputDialog.getInt(self.dock,'Google Earth settings','Camera range (metres; default 150)',self.earth_range(),25,10000,25)
        if ok:self.config.setValue('ETT/earth_range',value)
    def filter_dates(self):
        l=self.chosen_layer()
        if not self._alive(l) or STAMP not in l.fields().names():return
        a=self.from_time.dateTime().toString('yyyy-MM-ddTHH:mm:ss');b=self.to_time.dateTime().toString('yyyy-MM-ddTHH:mm:ss')
        if a>b:self.error('From must precede To');return
        n=sum(1 for f in l.getFeatures() if not QgsVariantUtils.isNull(f[STAMP]) and a<=str(f[STAMP]).replace(' ','T')<=b)
        self.filtered.setText('Total Filtered: '+str(n))
    def renderer(self):
        l=self.layer
        if not self._alive(l):return
        cats=[]
        for value,label,default in [(0,'Not processed','#FF0000'),(1,'Processed','#00FF00')]:
            c=self.config.value('ETT/beta4/color'+str(value),default)
            if l.geometryType()==Qgis.GeometryType.Polygon:s=QgsFillSymbol.createSimple({'style':'no','outline_color':c,'outline_width':str(self.outline_width()),'outline_width_unit':'MM','outline_style':'solid'})
            else:s=QgsSymbol.defaultSymbol(l.geometryType());s.setColor(QColor(c))
            cats.append(QgsRendererCategory(value,s,label))
        l.setRenderer(QgsCategorizedSymbolRenderer(STATUS,cats));l.triggerRepaint()
    def outline_width(self):
        try:return max(0.01,min(10.0,float(self.config.value('ETT/beta4/outline_width',0.6))))
        except (ValueError,TypeError):return 0.6
    def colors(self):
        dlg=QDialog(self.dock);dlg.setWindowTitle('Tracking colours and outline');form=QFormLayout(dlg)
        choices={};buttons={}
        def paint(v):
            buttons[v].setText(choices[v].name().upper());buttons[v].setStyleSheet('background:'+choices[v].name()+';color:'+('#000000' if choices[v].lightness()>127 else '#ffffff'))
        def pick(v):
            c=QColorDialog.getColor(choices[v],dlg,'Not Processed colour' if v==0 else 'Processed colour')
            if c.isValid():choices[v]=c;paint(v)
        for v,label,default in [(0,'Not Processed','#FF0000'),(1,'Processed','#00FF00')]:
            choices[v]=QColor(self.config.value('ETT/beta4/color'+str(v),default));buttons[v]=QPushButton();buttons[v].clicked.connect(lambda checked=False,v=v:pick(v));form.addRow(label,buttons[v]);paint(v)
        width=QDoubleSpinBox();width.setRange(0.01,10.0);width.setDecimals(2);width.setSingleStep(0.1);width.setValue(self.outline_width());width.setSuffix(' mm');form.addRow('Outline thickness',width)
        reset=QPushButton('Reset defaults');form.addRow(reset)
        def restore():
            choices[0]=QColor('#FF0000');choices[1]=QColor('#00FF00');paint(0);paint(1);width.setValue(0.6)
        reset.clicked.connect(restore)
        box=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel);box.accepted.connect(dlg.accept);box.rejected.connect(dlg.reject);form.addRow(box)
        if dlg.exec()==QDialog.DialogCode.Accepted:
            for v,c in choices.items():self.config.setValue('ETT/beta4/color'+str(v),c.name())
            self.config.setValue('ETT/beta4/outline_width',width.value());self.renderer()
    def compare(self):
        if self.comparison is None:self.comparison=Comparison(self)
        self.comparison.refresh_layers();self.comparison.show()
    def earth_click(self):
        if self.earth_tool is None:self.earth_tool=QgsMapToolEmitPoint(self.canvas);self.earth_tool.canvasClicked.connect(self.earth_send)
        self.canvas.setMapTool(self.earth_tool);self.toast('Click a location for Google Earth Pro')
    def earth_send(self,point,*args):
        try:
            exe=self.config.value('ETT/earth_path','') or shutil.which('googleearth') or shutil.which('googleearth-pro')
            if not exe:
                for env in ('PROGRAMFILES','PROGRAMFILES(X86)'):
                    candidate=os.path.join(os.environ.get(env,''),'Google','Google Earth Pro','client','googleearth.exe')
                    if os.path.isfile(candidate):exe=candidate;break
            if not exe:
                exe,_=QFileDialog.getOpenFileName(self.dock,'Google Earth executable');
                if not exe:return
                self.config.setValue('ETT/earth_path',exe)
            p=QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(),QgsCoordinateReferenceSystem('EPSG:4326'),QgsProject.instance()).transform(point)
            folder=os.path.join(QgsApplication.qgisSettingsDirPath(),'ett_earth');os.makedirs(folder,exist_ok=True);path=os.path.join(folder,uuid.uuid4().hex+'.kml')
            with open(path,'w',encoding='utf-8') as f:
                f.write(f'<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>Building Location</name><LookAt><longitude>{p.x()}</longitude><latitude>{p.y()}</latitude><altitude>0</altitude><heading>0</heading><tilt>0</tilt><range>{self.earth_range()}</range><altitudeMode>relativeToGround</altitudeMode></LookAt><Placemark><name>Building Location</name><Style><LabelStyle><scale>0</scale></LabelStyle></Style><Point><coordinates>{p.x()},{p.y()},0</coordinates></Point></Placemark></Document></kml>')
            result=QProcess.startDetached(exe,[path]);
            if not (result[0] if isinstance(result,tuple) else result):raise ValueError('Launch failed')
        except Exception as e:self.error(e)
        finally:QTimer.singleShot(0,self.iface.actionPan().trigger)
    def unload(self):
        for action in self.shortcut_actions:QgsGui.shortcutsManager().unregisterAction(action)
        self.stop();self.timer.stop();self.backup.close();self.topology.cleanup()
        if self.comparison:self.comparison.clear();self.comparison.close()
        if self.earth_tool and self.canvas.mapTool()==self.earth_tool:self.iface.actionPan().trigger()
        p=QgsProject.instance();p.layersAdded.disconnect(self.reload_layers);p.layersRemoved.disconnect(self.reload_layers);self.iface.removeDockWidget(self.dock);self.dock.deleteLater();self.toolbar.deleteLater()
