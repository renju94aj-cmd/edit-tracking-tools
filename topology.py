"""Independent, in-memory polygon QC."""
from qgis.PyQt.QtCore import Qt,QVariant
from qgis.PyQt.QtWidgets import *
from qgis.core import *
RULES=['Overlap','Gap','Holes','Duplicate','NULL Geometry','Invalid Geometry','Sliver','Multipart']
class TopologyWorkspace:
    def __init__(self,p,root):
        self.p=p;self.results={};self.badges={};self.rule=None;self.layer_id=None;self.minimum=0.0;self.gap_min=0.0;self.hole_min=0.0;self.sliver=1.0;self.gap_width=0.0
        box=QGroupBox('Topology QC');root.addWidget(box);grid=QGridLayout(box);grid.setContentsMargins(4,4,4,4);grid.setSpacing(3)
        for i,r in enumerate(RULES):
            grid.addWidget(QLabel(r),i,0);lab=QLabel('—');self.badges[r]=lab;grid.addWidget(lab,i,1)
            for j,(title,fn) in enumerate([('Run',self.scan),('View',self.view),('Export',self.export),('Clear',self.clear)],2):
                b=QToolButton();b.setText({'Run':'▶','View':'▤','Export':'↓','Clear':'×'}[title]);b.setToolTip(title+' '+r);b.setFixedSize(29,25);b.clicked.connect(lambda checked=False,r=r,fn=fn:fn(r));grid.addWidget(b,i,j)
            if r in ('Overlap','Gap','Holes','Sliver'):
                b=QToolButton();b.setText('⚙');b.setToolTip(r+' settings');b.clicked.connect(lambda checked=False,r=r:self.settings(r));grid.addWidget(b,i,6)
        row=QHBoxLayout();root.addLayout(row)
        for t,f in [('Run all',self.run_all),('Clear all',self.clear_all),('Export all',self.export_all)]:p.button(row,t,f)
        row=QHBoxLayout();root.addLayout(row);p.button(row,'Remove all NULL',self.remove_null)
        self.dock=QDockWidget('Topology Error Inspector',p.iface.mainWindow());w=QWidget();self.dock.setWidget(w);v=QVBoxLayout(w);self.title=QLabel();v.addWidget(self.title);self.table=QTableWidget(0,5);self.table.setHorizontalHeaderLabels(['Error','Source FID','Related FID','Area m²','Parts']);self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows);self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers);v.addWidget(self.table);self.table.cellDoubleClicked.connect(lambda *a:self.zoom())
        row=QHBoxLayout();v.addLayout(row)
        for t,f in [('Select source',self.select),('Select all',self.select_all),('Zoom',self.zoom)]:p.button(row,t,f)
        row.addStretch(1)
        p.iface.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea,self.dock);self.dock.hide()
    def settings(self,r):
        dlg=QDialog(self.p.dock);dlg.setWindowTitle(r+' settings');form=QFormLayout(dlg);controls={}
        specs={'Overlap':[('minimum','Minimum area (m²)',0.0)],'Holes':[('hole_min','Minimum area (m²)',0.0)],'Sliver':[('sliver','Maximum area (m²)',1.0)],'Gap':[('gap_min','Minimum enclosed area (m²)',0.0),('gap_width','Open gap width (m; 0 = off)',0.0)]}
        for key,label,default in specs[r]:
            spin=QDoubleSpinBox();spin.setDecimals(8);spin.setRange(0,100 if key=='gap_width' else 1e12);spin.setValue(getattr(self,key));form.addRow(label,spin);controls[key]=spin
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel|QDialogButtonBox.StandardButton.Reset);form.addRow(buttons);buttons.accepted.connect(dlg.accept);buttons.rejected.connect(dlg.reject)
        buttons.button(QDialogButtonBox.StandardButton.Reset).clicked.connect(lambda:[controls[k].setValue(d) for k,_,d in specs[r]])
        if dlg.exec():
            for k,spin in controls.items():setattr(self,k,spin.value())
    def area(self,g,l):
        d=QgsDistanceArea();d.setSourceCrs(l.crs(),QgsProject.instance().transformContext());d.setEllipsoid('WGS84');return abs(d.measureArea(g))
    def scan(self,r,show=True):
        l=self.p.chosen_layer()
        if not self.p._alive(l):self.p.error('Select a layer');return
        if self.layer_id!=l.id():self.clear_all();self.layer_id=l.id()
        rows=[];geoms={};idx=QgsSpatialIndex();seen={}
        def add(fid,g,related=None):rows.append((fid,related,QgsGeometry(g) if g is not None else QgsGeometry()))
        try:
            if r not in ('NULL Geometry','Invalid Geometry','Duplicate','Multipart') and l.geometryType()!=Qgis.GeometryType.Polygon:raise ValueError('Polygon layer required')
            for f in l.getFeatures():
                g=f.geometry();fid=f.id()
                if g.isNull() or g.isEmpty():
                    if r=='NULL Geometry':add(fid,g)
                    continue
                valid=g.isGeosValid()
                if r=='Invalid Geometry' and not valid:add(fid,g)
                if r=='Multipart' and g.isMultipart() and len(g.asGeometryCollection())>1:add(fid,g)
                if r=='Duplicate':
                    h=QgsGeometry(g);h.normalize();key=bytes(h.asWkb())
                    if key in seen:add(fid,g,seen[key])
                    else:seen[key]=fid
                if not valid:
                    if r!='Gap':continue
                    g=g.makeValid()
                    if g.isEmpty():continue
                    parts=[x for x in g.asGeometryCollection() if x.type()==Qgis.GeometryType.Polygon] if g.type()!=Qgis.GeometryType.Polygon else [g]
                    if not parts:continue
                    g=QgsGeometry.unaryUnion(parts)
                    if g.isEmpty() or not g.isGeosValid():continue
                if r=='Sliver' and self.area(g,l)<=self.sliver:add(fid,g)
                if r=='Holes':
                    for poly in (g.asMultiPolygon() if g.isMultipart() else [g.asPolygon()]):
                        for ring in poly[1:]:
                            h=QgsGeometry.fromPolygonXY([ring]);
                            if self.area(h,l)>=self.hole_min:add(fid,h)
                if r in ('Overlap','Gap'):geoms[fid]=g;idx.addFeature(f)
            if r=='Overlap':
                for fid,g in geoms.items():
                    for other in idx.intersects(g.boundingBox()):
                        if other<=fid:continue
                        h=g.intersection(geoms[other]);
                        if h.lastError():raise ValueError(h.lastError())
                        if not h.isEmpty() and self.area(h,l)>self.minimum:add(fid,h,other)
            if r=='Gap' and geoms:
                u=QgsGeometry.unaryUnion(list(geoms.values()))
                if u.lastError():raise ValueError(u.lastError())
                # Extract all enclosed voids from the dissolved coverage, including
                # holes bounded by two split features. Subtract islands inside rings.
                for part in u.asGeometryCollection() if u.isMultipart() else [u]:
                    if part.type()!=Qgis.GeometryType.Polygon:continue
                    for ring in part.asPolygon()[1:]:
                        void=QgsGeometry.fromPolygonXY([ring]).difference(u)
                        for h in void.asGeometryCollection() if void.isMultipart() else [void]:
                            if h.isEmpty() or h.type()!=Qgis.GeometryType.Polygon or h.area()<=0:continue
                            if self.gap_min and self.area(h,l)<self.gap_min:continue
                            neighbours=[fid for fid in idx.intersects(h.boundingBox()) if geoms[fid].intersects(h)]
                            add(neighbours[0] if neighbours else None,h,neighbours[1] if len(neighbours)>1 else None)
                if self.gap_width>0:
                    if l.crs().isGeographic() or l.crs().mapUnits()!=Qgis.DistanceUnit.Meters:raise ValueError('Open gap candidates require a projected metre CRS')
                    # Morphological closing: candidate narrow spaces, not proof of an error.
                    closed=u.buffer(self.gap_width/2,8).buffer(-self.gap_width/2,8)
                    diff=closed.difference(u)
                    for h in diff.asGeometryCollection() if diff.isMultipart() else [diff]:
                        if h.isEmpty() or self.area(h,l)<=self.gap_min:continue
                        if any(g.intersects(h) and g.intersection(h).area()>h.area()*0.5 for _,__,g in rows):continue
                        neighbours=[fid for fid in idx.intersects(h.boundingBox()) if geoms[fid].distance(h)<1e-7]
                        if len(neighbours)>=2:add(neighbours[0],h,neighbours[1])
            self.results[r]=rows;self.badges[r].setText(str(len(rows)))
            if show:self.view(r)
        except Exception as e:self.clear(r);self.p.error(r+': '+str(e))
    def run_all(self):
        for r in RULES:self.scan(r,False)
    def clear(self,r):
        if r not in RULES:return
        self.results.pop(r,None);self.badges[r].setText('—')
        if self.rule==r:self.table.setRowCount(0)
    def clear_all(self):
        for r in RULES:self.clear(r)
    def view(self,r):
        self.rule=r;self.title.setText(r+' • double-click to zoom');rows=self.results.get(r,[]);self.table.setRowCount(len(rows));l=self.p.chosen_layer()
        for i,(fid,other,g) in enumerate(rows):
            for j,x in enumerate([i+1,fid,other,round(self.area(g,l),4) if not g.isEmpty() else '—',len(g.asGeometryCollection()) if r=='Multipart' else '—']):self.table.setItem(i,j,QTableWidgetItem('—' if x is None else str(x)))
        self.dock.show()
    def selected(self):return sorted({i.row() for i in self.table.selectedIndexes()})
    def select(self):
        l=self.p.chosen_layer();rows=self.results.get(self.rule,[])
        if self.p._alive(l):l.selectByIds(list({f for i in self.selected() for f in rows[i][:2] if f is not None}))
    def select_all(self):
        self.table.selectAll();self.select()
    def zoom(self):
        l=self.p.chosen_layer();rows=self.results.get(self.rule,[]);sel=self.selected()
        if not sel or not self.p._alive(l):return
        g=rows[sel[0]][2]
        if g.isEmpty():return
        rect=QgsCoordinateTransform(l.crs(),self.p.canvas.mapSettings().destinationCrs(),QgsProject.instance()).transformBoundingBox(g.boundingBox());rect.scale(1.5);self.p.canvas.setExtent(rect);self.p.canvas.refresh();self.select()
    def remove(self):
        rows=self.results.get(self.rule,[])
        for i in reversed(self.selected()):rows.pop(i)
        self.badges[self.rule].setText(str(len(rows)));self.view(self.rule)
    def edit(self,label,fn):
        l=self.p.chosen_layer()
        if not self.p._alive(l) or not l.isEditable():self.p.error('Enable QGIS editing first');return False
        l.beginEditCommand(label)
        try:fn(l);l.endEditCommand();return True
        except Exception as e:l.destroyEditCommand();self.p.error(e);return False
    def delete_ids(self,ids):
        if not ids:return
        if QMessageBox.question(self.dock,'Confirm deletion',f'Delete {len(ids)} source features? Undo is available before saving.')!=QMessageBox.StandardButton.Yes:return
        def op(l):
            for fid in ids:
                if not l.getFeature(fid).isValid() or not l.deleteFeature(fid):raise ValueError('Deletion failed; rescan')
        if self.edit('Delete topology features',op):self.clear_all()
    def delete(self):
        rows=self.results.get(self.rule,[]);self.delete_ids({rows[i][0] for i in self.selected() if rows[i][0] is not None})
    def remove_null(self):
        l=self.p.chosen_layer()
        if self.p._alive(l):self.delete_ids({f.id() for f in l.getFeatures() if f.geometry().isEmpty() or f.geometry().isNull()})
    def export(self,r,selected=False,path=None):
        rows=self.results.get(r,[]);l=self.p.chosen_layer()
        if selected:rows=[rows[i] for i in self.selected()]
        if not rows or not self.p._alive(l):return
        if not path:path,_=QFileDialog.getSaveFileName(self.dock,'Export '+r,r+'.gpkg','GeoPackage (*.gpkg);;Shapefile (*.shp);;GeoJSON (*.geojson)')
        if not path:return
        try:
            source=r not in ('Gap','Overlap','Holes');typ=QgsWkbTypes.displayString(l.wkbType()) if source else 'MultiPolygon';out=QgsVectorLayer(typ,r,'memory');out.setCrs(l.crs());provider=out.dataProvider();provider.addAttributes(list(l.fields()) if source else [QgsField('SRC_FID',QVariant.String),QgsField('REL_FID',QVariant.String)]);out.updateFields()
            for fid,other,g in rows:
                f=QgsFeature(out.fields());f.setAttributes(l.getFeature(fid).attributes() if source else [str(fid),str(other)]);h=QgsGeometry(g)
                if not source:h.convertToMultiType()
                f.setGeometry(h);ok,_=provider.addFeatures([f]);
                if not ok:raise ValueError('Cannot create export feature')
            opts=QgsVectorFileWriter.SaveVectorOptions();opts.driverName={'shp':'ESRI Shapefile','geojson':'GeoJSON'}.get(path.rsplit('.',1)[-1].lower(),'GPKG');res=QgsVectorFileWriter.writeAsVectorFormatV3(out,path,QgsProject.instance().transformContext(),opts)
            if res[0]!=QgsVectorFileWriter.WriterError.NoError:raise ValueError(str(res))
            self.p.toast('Exported '+r)
        except Exception as e:self.p.error(e)
    def export_all(self):
        import os
        folder=QFileDialog.getExistingDirectory(self.dock,'Export folder')
        if folder:
            for r in RULES:self.export(r,path=os.path.join(folder,r+'.gpkg'))
    def cleanup(self):
        self.p.iface.removeDockWidget(self.dock);self.dock.deleteLater()
