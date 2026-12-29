"""Manual, non-destructive polygon comparison."""
from qgis.core import (QgsProject,QgsVectorLayer,QgsFeature,QgsGeometry,QgsSpatialIndex,QgsCoordinateTransform,QgsFillSymbol,QgsWkbTypes,Qgis)
from qgis.PyQt.QtWidgets import QDialog,QVBoxLayout,QFormLayout,QComboBox,QCheckBox,QPushButton,QLabel,QMessageBox

class Comparison(QDialog):
    def __init__(self,p):
        super().__init__(p.iface.mainWindow());self.p=p;self.ids=[];self.setWindowTitle('Feature Comparison')
        root=QVBoxLayout(self);form=QFormLayout();root.addLayout(form)
        self.ref=QComboBox();self.ed=QComboBox();self.mode=QComboBox();self.mode.addItems(['Feature Match','Geometry Difference'])
        self.refresh_layers()
        form.addRow('Reference',self.ref);form.addRow('Edited',self.ed);form.addRow('Mode',self.mode)
        self.touch=QCheckBox('Touch counts as match');self.touch.setChecked(True);root.addWidget(self.touch)
        self.result=QLabel('Select two polygon layers');root.addWidget(self.result)
        for label,fn in [('Compare',self.run),('Clear results',self.clear),('Close',self.close)]:
            b=QPushButton(label);b.clicked.connect(fn);root.addWidget(b)
    def refresh_layers(self):
        previous=(self.ref.currentData(),self.ed.currentData())
        self.ref.clear();self.ed.clear()
        for layer in QgsProject.instance().mapLayers().values():
            if isinstance(layer,QgsVectorLayer) and layer.geometryType()==Qgis.GeometryType.Polygon and layer.isValid() and not layer.customProperty('ett_overlay',False) and not layer.customProperty('ett_error_overlay',False):
                for box in (self.ref,self.ed):box.addItem(layer.name(),layer.id())
        if self.ed.count()>1:self.ed.setCurrentIndex(1)
        for box,ident in zip((self.ref,self.ed),previous):
            index=box.findData(ident)
            if index>=0:box.setCurrentIndex(index)

    def clear(self):
        for i in self.ids:QgsProject.instance().removeMapLayer(i)
        self.ids=[];self.result.setText('Results cleared')
    def run(self):
        try:
            project=QgsProject.instance();a=project.mapLayer(self.ref.currentData());b=project.mapLayer(self.ed.currentData())
            if not a or not b or a==b:raise ValueError('Choose two different polygon layers')
            self.clear();crs=a.crs()
            def load(layer):
                ct=QgsCoordinateTransform(layer.crs(),crs,project);idx=QgsSpatialIndex();rows={}
                for f in layer.getFeatures():
                    g=QgsGeometry(f.geometry())
                    if g.isEmpty() or not g.isGeosValid():raise ValueError('Invalid or empty geometry in '+layer.name()+': '+str(f.id()))
                    if layer.crs()!=crs:g.transform(ct)
                    rows[f.id()]=g;t=QgsFeature();t.setId(f.id());t.setGeometry(g);idx.addFeature(t)
                return rows,idx
            ar,ai=load(a);br,bi=load(b)
            def compare(rows,other,index):
                matched=[];missing=[]
                for g in rows.values():
                    near=[other[i] for i in index.intersects(g.boundingBox()) if g.intersects(other[i])]
                    if self.mode.currentIndex()==0:
                        hit=any(self.touch.isChecked() or not g.touches(h) for h in near)
                        (matched if hit else missing).append(g)
                    else:
                        if not near:missing.append(g);continue
                        u=QgsGeometry.unaryUnion(near);d=g.difference(u);m=g.intersection(u)
                        if u.lastError() or d.lastError() or m.lastError():raise ValueError('Geometry operation failed')
                        if not d.isEmpty() and d.area()>0:missing.append(d)
                        if not m.isEmpty() and m.area()>0:matched.append(m)
                return matched,missing
            am,missing=compare(ar,br,bi);bm,extra=compare(br,ar,ai)
            for title,geoms,color in [('Matched reference',am,'#999999'),('Matched edited',bm,'#999999'),('Missing reference',missing,'#e53935'),('Extra edited',extra,'#1976d2')]:
                if not geoms:continue
                out=QgsVectorLayer('MultiPolygon', 'ETT comparison · '+title,'memory');out.setCrs(crs);out.setCustomProperty('ett_error_overlay',True);features=[]
                for g in geoms:
                    for part in (g.asGeometryCollection() if g.isMultipart() else [g]):
                        if part.type()!=Qgis.GeometryType.Polygon:continue
                        part=QgsGeometry(part);part.convertToMultiType();f=QgsFeature();f.setGeometry(part);features.append(f)
                ok,_=out.dataProvider().addFeatures(features)
                if not ok:raise ValueError('Could not create result layer')
                out.updateExtents()
                if title == 'Missing reference':
                    symbol = QgsFillSymbol.createSimple({'color':'255,0,0,64','outline_color':'255,0,0,255','style':'solid','outline_style':'solid','outline_width':'1.2','outline_width_unit':'MM'})
                    out.renderer().setSymbol(symbol)
                    out.setOpacity(1.0)
                else:
                    out.renderer().setSymbol(QgsFillSymbol.createSimple({'color':color,'outline_color':color,'style':'solid'}))
                    out.setOpacity(.45)
                out.setReadOnly(True);project.addMapLayer(out);self.ids.append(out.id())
            self.result.setText(f'Matched reference: {len(am)} | Missing: {len(missing)} | Extra: {len(extra)}')
        except Exception as exc:self.clear();QMessageBox.warning(self,'Comparison',str(exc))
