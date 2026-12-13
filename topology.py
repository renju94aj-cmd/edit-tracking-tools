"""QGIS live topology workspace. Independent from production tracking registration.

Checks are conservative: candidates (e.g. line dangles and slivers) need review;
no destructive edit is made by a scan or by opening the error inspector.
"""
import collections
import csv
import math
import os
import hashlib
from collections import defaultdict

import logging
from qgis.PyQt.QtCore import Qt, QTimer, QSize
from qgis.PyQt.QtGui import QColor, QIcon
from qgis.PyQt.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
 QComboBox, QPushButton, QToolButton, QLabel, QRadioButton, QButtonGroup,
 QDockWidget, QTableWidget, QTableWidgetItem, QAbstractItemView, QFileDialog,
 QMessageBox, QProgressDialog, QInputDialog, QCheckBox, QFormLayout,
 QDialog, QDialogButtonBox, QDoubleSpinBox, QSpinBox, QSizePolicy)
from qgis.core import (QgsProject, QgsVectorLayer, QgsFeature, QgsGeometry,
 QgsSpatialIndex, QgsFeatureRequest, QgsCoordinateTransform,
 QgsDistanceArea, QgsCoordinateReferenceSystem, QgsGeometryParameters, QgsPointXY, QgsRectangle, QgsField, QgsVectorFileWriter, QgsWkbTypes, QgsVectorLayerUtils, Qgis)
from qgis.gui import QgsRubberBand, QgsMapToolEmitPoint, QgsVertexMarker
from .geometry_safety import validate_for_layer, nonfinite_vertices
from .topology_rules import compatible_rules,kind_name,LABELS,COLORS,display_count, DEFAULT_THRESHOLDS, gap_area_allowed

MAX_OVERLAY=400

class GapPickTool(QgsMapToolEmitPoint):
    """Explicit gap picking only; Escape returns to the previous native tool."""
    def __init__(self, workspace):
        super().__init__(workspace.p.canvas)
        self.workspace=workspace

    def keyPressEvent(self,event):
        if event.key()==Qt.Key.Key_Escape:
            self.workspace.cancel_gap_pick()
            event.accept()
        else:
            super().keyPressEvent(event)


class TopologyWorkspace:
    def __init__(self, plugin):
        self.p=plugin
        self.results=[]
        self.counts={}
        self.badges={}
        self.overlay_bands=[]
        self.vertex_markers=[]
        self.inspector=None
        self.scan_key=None
        self.mode='within'
        self._scan_layer_ids=()
        self._connected=[]
        self.gap_tool=None;self.previous_map_tool=None
        self._rule_labels={}
        self._live_timer=QTimer()
        self._live_timer.setSingleShot(True)
        self._live_timer.timeout.connect(self._live_scan)
        self._build_ui()
        self.refresh_layers()
        self.p.canvas.mapToolSet.connect(self._map_tool_changed)

    def _build_ui(self):
        self.widget=QWidget()
        self.widget.setStyleSheet("""
        QWidget {font-size:11px;}
        QComboBox {padding:2px;min-height:19px;}
        QPushButton {padding:3px 5px;}
        """)
        body=QVBoxLayout(self.widget)
        body.setContentsMargins(5,4,5,4)
        body.setSpacing(3)
        headline=QLabel('◆ TOPOLOGY  <small>Quality control · v2.1.2</small>')
        headline.setStyleSheet('font-size:12px;font-weight:800;color:#135c88;')
        body.addWidget(headline)
        modes=QHBoxLayout();modes.setSpacing(5)
        self.within=QRadioButton('Within Layer');self.between=QRadioButton('Between Layers')
        self.within.setChecked(True)
        group=QButtonGroup(self.widget);group.addButton(self.within);group.addButton(self.between)
        modes.addWidget(self.within);modes.addWidget(self.between);modes.addStretch()
        body.addLayout(modes)
        self.within.toggled.connect(self._mode_changed)
        # Conditional widgets: hide the unused layer UI COMPLETELY.
        self.single_widget=QWidget();srow=QHBoxLayout(self.single_widget)
        srow.setContentsMargins(0,0,0,0)
        srow.addWidget(QLabel('Layer:'))
        self.single_combo=QComboBox();self.single_combo.setToolTip('Any valid vector layer, including raw untracked shapefiles')
        srow.addWidget(self.single_combo,1);body.addWidget(self.single_widget)
        self.double_widget=QWidget();db=QGridLayout(self.double_widget)
        db.setContentsMargins(0,0,0,0);db.setSpacing(3)
        self.target_combo=QComboBox();self.reference_combo=QComboBox()
        db.addWidget(QLabel('A — Target:'),0,0);db.addWidget(self.target_combo,0,1)
        db.addWidget(QLabel('B — Reference:'),1,0);db.addWidget(self.reference_combo,1,1)
        body.addWidget(self.double_widget)
        self.double_widget.hide()
        for cb in (self.single_combo,self.target_combo,self.reference_combo):
            cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(8)
            cb.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
            cb.currentIndexChanged.connect(self._selection_changed)
        self.guidance=QLabel('Select Layer A and Layer B to check cross-layer topology.')
        self.guidance.setWordWrap(True)
        self.guidance.setStyleSheet('color:#56718c;font-size:10px;')
        body.addWidget(self.guidance)
        self.guidance.hide()
        self.actions_widget=QWidget();actions=QVBoxLayout(self.actions_widget)
        actions.setContentsMargins(0,0,0,0);actions.setSpacing(3)
        pr=QHBoxLayout();pr.addWidget(QLabel('Preset:'))
        self.preset=QComboBox();self.preset.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon);self.preset.setMinimumContentsLength(10);self.preset.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed);self.preset.setToolTip('Geometry-aware rule preset; coverage gap detection is opt-in')
        self.preset.currentIndexChanged.connect(self._rules_changed)
        pr.addWidget(self.preset,1);actions.addLayout(pr)
        cr=QHBoxLayout()
        self.live=QCheckBox('Live QC');self.live.setChecked(False);self.live.setEnabled(False);self.live.hide()
        self.live.setToolTip('Live small-layer full rechecks; large layer checks are marked stale until Scan All')
        cr.addWidget(self.live);cr.addStretch()
        self.scan_btn=QPushButton('⟳ Scan All');self.scan_btn.clicked.connect(self.scan_all)
        cr.addWidget(self.scan_btn);actions.addLayout(cr)
        self.rule_grid=QGridLayout();self.rule_grid.setHorizontalSpacing(6);self.rule_grid.setVerticalSpacing(1)
        self.rule_grid.setColumnStretch(0,1);self.rule_grid.setColumnStretch(1,1)
        self.rule_widget=QWidget();self.rule_widget.setLayout(self.rule_grid)
        actions.addWidget(self.rule_widget)
        self.summary=QLabel('Errors: —  ·  Not scanned')
        self.summary.setStyleSheet('font-weight:700;color:#61748b;')
        actions.addWidget(self.summary)
        self.show_btn=QPushButton('☷ Show Errors');self.show_btn.clicked.connect(self.show_errors)
        actions.addWidget(self.show_btn)
        self.pick_gap_btn=QPushButton('Click to Fill Gap');self.pick_gap_btn.setIcon(self.p.icon('gap'))
        self.pick_gap_btn.setToolTip('Polygon Coverage only: click inside an unresolved gap candidate; preview and confirm before creating a polygon')
        self.pick_gap_btn.clicked.connect(self.pick_gap)
        self.pick_gap_btn.hide()
        actions.addWidget(self.pick_gap_btn)
        assist=QHBoxLayout()
        for icon,tip,handler in [('overlap','Show overlap vertices',self.show_selected_vertices),('fix_geometry','Locate invalid geometry',self.show_selected_vertices),('holes','Preview selected hole fill',self.fill_selected_hole)]:
            button=QToolButton();button.setIcon(self.p.icon(icon));button.setToolTip(tip);button.clicked.connect(handler);assist.addWidget(button)
        clear=QPushButton('Clear highlights');clear.setToolTip('Clear topology map overlays and markers; results remain available');clear.clicked.connect(self.clear_highlights);assist.addWidget(clear);assist.addStretch();actions.addLayout(assist)
        row=QHBoxLayout()
        self.fix_btn=QPushButton('Fix / Edit');self.fix_btn.clicked.connect(self.fix_or_edit)
        self.export_btn=QPushButton('⇩ Export');self.export_btn.clicked.connect(self.export_errors)
        self.rule_btn=QPushButton('⚙ Rules');self.rule_btn.clicked.connect(self.configure_rules)
        row.addWidget(self.fix_btn);row.addWidget(self.export_btn);row.addWidget(self.rule_btn)
        actions.addLayout(row)
        self.info=QLabel('Errors are candidates; review before modifying any GIS features.')
        self.info.setWordWrap(True);self.info.setStyleSheet('color:#718096;font-size:9px;')
        actions.addWidget(self.info)
        body.addWidget(self.actions_widget)
        body.addStretch(1)
        for key, default in DEFAULT_THRESHOLDS.items():
            try:
                value=float(self.p.config.value('ETT/topology/'+key,default))
                if not math.isfinite(value) or value<0:raise ValueError()
                setattr(self,key,int(value) if key=='gap_precision' else value)
            except (ValueError,TypeError):setattr(self,key,default)
        self.coverage_id=None
        self.multipart_enabled=self.p.config.value('ETT/topology/multipart_enabled',True,type=bool)
        self._selection_changed()

    def target_layer(self):
        cb=self.single_combo if self.within.isChecked() else self.target_combo
        return QgsProject.instance().mapLayer(cb.currentData()) if cb.currentData() else None

    def reference_layer(self):
        if self.within.isChecked():return None
        return QgsProject.instance().mapLayer(self.reference_combo.currentData()) if self.reference_combo.currentData() else None

    def _valid_layers(self):
        a=self.target_layer();b=self.reference_layer()
        if not isinstance(a,QgsVectorLayer) or not a.isValid():return None,None
        if not self.within.isChecked():
            if not isinstance(b,QgsVectorLayer) or not b.isValid() or b.id()==a.id():return None,None
        return a,b

    def refresh_layers(self):
        project=QgsProject.instance()
        for combo in (self.single_combo,self.target_combo,self.reference_combo):
            old=combo.currentData();combo.blockSignals(True);combo.clear()
            if combo is not self.single_combo:combo.addItem('Select layer…',None)
            for candidate_layer in project.mapLayers().values():
                try:
                    if isinstance(candidate_layer,QgsVectorLayer) and candidate_layer.isValid() and not candidate_layer.customProperty('ett_overlay',False) and not candidate_layer.customProperty('ett_error_overlay',False):
                        combo.addItem(candidate_layer.name(),candidate_layer.id())
                except (RuntimeError,ReferenceError):pass
            n=combo.findData(old)
            if n>=0:combo.setCurrentIndex(n)
            combo.blockSignals(False)
        self._selection_changed()

    def _mode_changed(self,*args):
        self.mode='within' if self.within.isChecked() else 'between'
        self.single_widget.setVisible(self.within.isChecked())
        self.double_widget.setVisible(not self.within.isChecked())
        self._selection_changed()

    def _selection_changed(self,*args):
        self._disconnect_live()
        self._invalidate()
        a,b=self._valid_layers()
        valid=a is not None
        self.actions_widget.setVisible(valid)
        self.guidance.setVisible(not valid)
        if valid:
            if getattr(self,"_coverage_target",None)!=a.id():
                self.coverage_id=None;self._coverage_target=a.id()
            ga=kind_name(a.geometryType());gb=kind_name(b.geometryType()) if b else None
            name='{} → {}'.format(ga,gb) if b else ga
            if not compatible_rules(ga,gb):
                self.guidance.setText('This geometry pair has no supported checks. Select compatible layers.')
                self.guidance.show();self.actions_widget.hide();return
            self.guidance.hide()
            previous=self.preset.currentData();self.preset.blockSignals(True);self.preset.clear()
            if b:self.preset.addItem('Cross-layer: '+name,False)
            elif ga=='polygon':
                self.preset.addItem('Building Footprints (internal gaps)','internal')
                self.preset.addItem('Polygon Coverage (gap checks)',True)
            elif ga=='line':self.preset.addItem('Road Network',False)
            else:self.preset.addItem('Point Quality',False)
            k=self.preset.findData(previous)
            if k>=0:self.preset.setCurrentIndex(k)
            self.preset.blockSignals(False)
            self._update_rule_grid()
            self._update_gap_button()
            self._connect_live(a,b)

    def _rules_changed(self,*args):
        self._invalidate();self._update_rule_grid();self._update_gap_button()

    def _update_gap_button(self):
        self.pick_gap_btn.setVisible(self.within.isChecked() and 'gap' in self._rules())

    def _rules(self):
        a,b=self._valid_layers()
        if not a:return ()
        rules=compatible_rules(kind_name(a.geometryType()),kind_name(b.geometryType()) if b else None,
                                bool(self.preset.currentData()) and b is None)
        return tuple(r for r in rules if r!='multipart' or getattr(self,'multipart_enabled',True))

    def _update_rule_grid(self):
        while self.rule_grid.count():
            item=self.rule_grid.takeAt(0)
            if item.widget():item.widget().deleteLater()
        self.badges={}
        rules=list(self._rules())
        a,b=self._valid_layers()
        if a and not b and kind_name(a.geometryType())=='polygon':
            rules=[r for r in rules if r not in ('gap','multipart')]+['gap','multipart']
        for i,rule in enumerate(rules):
            box=QWidget();h=QHBoxLayout(box);h.setSpacing(3);h.setContentsMargins(1,1,1,1)
            if rule in ('null','invalid','duplicate','overlap','sliver','holes','gap','multipart'):
                icons={'null':'remove_null_geometry','invalid':'fix_geometry','duplicate':'duplicate_geometry',
                       'overlap':'overlap','sliver':'sliver','holes':'holes','gap':'gap','multipart':'multipart'}
                icon=QLabel()
                icon.setPixmap(self.p.icon(icons[rule]).pixmap(QSize(17,17)))
                icon.setToolTip(LABELS[rule]);h.addWidget(icon,0,Qt.AlignmentFlag.AlignVCenter)
            label=QToolButton();label.setText(LABELS.get(rule,rule));label.setAutoRaise(True)
            label.setStyleSheet('font-size:10px;text-align:left;padding:0px;border:0px;')
            label.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Fixed)
            label.setMinimumHeight(19)
            label.setToolTip('Show only '+LABELS.get(rule,rule))
            label.clicked.connect(lambda checked=False,r=rule:self.show_errors(r))
            h.addWidget(label,0,Qt.AlignmentFlag.AlignLeft)
            h.addStretch(1)
            badge=QLabel('—');badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setMinimumWidth(30)
            badge.setSizePolicy(QSizePolicy.Policy.Maximum,QSizePolicy.Policy.Fixed)
            h.addWidget(badge)
            self.badges[rule]=badge
            self.rule_grid.addWidget(box,i//2,i%2)
            self._set_badge(rule,None)

    def _set_badge(self,rule,n):
        badge=self.badges.get(rule)
        if badge is None:return
        label,status=display_count(n)
        if rule not in self._rules():label,status="OFF","unknown"
        colors={'unknown':('#5b7085','#e9eef4'), 'green':('#077846','#d9fae6'), 'red':('#b91c1c','#ffe3e5')}
        ink,bg=colors[status]
        badge.setText(label)
        badge.setStyleSheet('background:{};color:{};font-size:10px;font-weight:900;border-radius:4px;padding:2px;'.format(bg,ink))

    def _invalidate(self):
        self._live_timer.stop()
        self.results=[];self.counts={};self.scan_key=None
        self._clear_overlay()
        if self.inspector is not None:
            try:self.inspector.close()
            except (RuntimeError,ReferenceError):pass
            self.inspector=None
        for rule in self.badges:self._set_badge(rule,None)
        self.summary.setText('Errors: —  ·  Not scanned')

    def _disconnect_live(self):
        for signal,slot in self._connected:
            try:signal.disconnect(slot)
            except (RuntimeError,TypeError,ReferenceError):pass
        self._connected=[]

    def _connect_live(self,a,b):
        layers=[a]+([b] if b is not None else [])
        boundary=QgsProject.instance().mapLayer(self.coverage_id) if self.coverage_id and not b else None
        if boundary and boundary not in layers:layers.append(boundary)
        for layer in layers:
            for event in ('geometryChanged','featureAdded','featureDeleted','afterCommitChanges','afterRollBack'):
                try:
                    s=getattr(layer,event);s.connect(self._layer_edited)
                    self._connected.append((s,self._layer_edited))
                except (RuntimeError,AttributeError):pass
        self._scan_layer_ids=tuple(scan_layer.id() for scan_layer in layers)

    def _layer_edited(self,*args):
        # Never display a stale green zero as a verified clean geometry scan.
        if not self._rules():return
        self._invalidate()
        self.summary.setText('Errors: —  ·  Layer changed; recheck needed')
        self._live_timer.stop()

    def _live_scan(self):
        a,b=self._valid_layers()
        if a is not None and a.featureCount()<=3500 and (b is None or b.featureCount()<=3500):
            self.scan_all(silent=True)
        else:
            self.summary.setText('Errors: —  ·  Large layer; use Scan All to verify')

    def configure_rules(self):
        dlg=QDialog(self.p.iface.mainWindow());dlg.setWindowTitle('Topology Rules & Thresholds')
        root=QVBoxLayout(dlg);form=QFormLayout();root.addLayout(form)
        widgets={}
        labels={'sliver_area':'Sliver maximum area (m²)','sliver_ratio':'Sliver compactness (0–1)',
                'gap_min_area':'Gap minimum area (m²)','gap_max_area':'Gap maximum area (m²; 0 = unlimited)',
                'gap_width':'Maximum adjacent gap width (m)',
                'gap_precision':'Gap precision (0 = full; otherwise layer decimals)',
                'endpoint_tolerance':'Line endpoint tolerance (layer units)','short_length':'Short line length (layer units)'}
        for key,label in labels.items():
            field=QSpinBox() if key=='gap_precision' else QDoubleSpinBox()
            if key=='gap_precision':field.setRange(0,15)
            else:
                field.setDecimals(8);field.setRange(0,1 if key=='sliver_ratio' else 1e12)
            field.setValue(getattr(self,key));widgets[key]=field;form.addRow(label,field)
        enabled=QCheckBox('Enable polygon coverage gaps');enabled.setChecked(self.preset.currentData() is True)
        a,b=self._valid_layers();is_poly=bool(a and not b and kind_name(a.geometryType())=='polygon')
        enabled.setEnabled(is_poly);form.addRow(enabled)
        multipart=QCheckBox('Detect multipart polygons (2 or more parts)');multipart.setChecked(self.multipart_enabled);multipart.setEnabled(is_poly);form.addRow(multipart)
        coverage=QComboBox();coverage.addItem('Automatic gaps (no boundary)',None)
        for layer in QgsProject.instance().mapLayers().values():
            if isinstance(layer,QgsVectorLayer) and layer.isValid() and layer is not a and kind_name(layer.geometryType())=='polygon' and not layer.customProperty('ett_overlay',False) and not layer.customProperty('ett_error_overlay',False):
                coverage.addItem(layer.name(),layer.id())
        coverage.setCurrentIndex(max(0,coverage.findData(self.coverage_id)));coverage.setEnabled(is_poly)
        form.addRow('Coverage boundary (optional)',coverage)
        note=QLabel('Gap precision 0 preserves full coordinate precision (recommended for narrow gaps). No source vertices are moved. Open gaps use original tracked footprints where available, plus narrow adjacent-gap candidates. Review candidates against imagery; a coverage boundary is authoritative.');note.setWordWrap(True);root.addWidget(note)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel|QDialogButtonBox.StandardButton.Reset)
        root.addWidget(buttons)
        def reset():
            for key,field in widgets.items():field.setValue(DEFAULT_THRESHOLDS[key])
            coverage.setCurrentIndex(0);multipart.setChecked(True)
        def accept():
            if widgets['gap_max_area'].value() and widgets['gap_max_area'].value()<widgets['gap_min_area'].value():
                QMessageBox.warning(dlg,'Invalid thresholds','Maximum gap area must be at least the minimum (or zero).');return
            dlg.accept()
        buttons.button(QDialogButtonBox.StandardButton.Reset).clicked.connect(reset)
        buttons.accepted.connect(accept);buttons.rejected.connect(dlg.reject)
        if dlg.exec()!=QDialog.DialogCode.Accepted:return
        for key,field in widgets.items():
            setattr(self,key,field.value());self.p.config.setValue('ETT/topology/'+key,field.value())
        self.coverage_id=coverage.currentData()
        self.multipart_enabled=multipart.isChecked();self.p.config.setValue('ETT/topology/multipart_enabled',self.multipart_enabled)
        self._update_rule_grid()
        if is_poly:self.preset.setCurrentIndex(self.preset.findData(True if enabled.isChecked() else 'internal'))
        self._invalidate();self._update_gap_button()
        self._disconnect_live()
        if a:self._connect_live(a,b)
        self.p.toast('Topology thresholds updated. Run Scan All to verify.')

    @staticmethod
    def _geom(f):
        g=f.geometry()
        return QgsGeometry(g) if g is not None else QgsGeometry()

    @staticmethod
    def _has_geometry(g):
        return g is not None and not g.isNull() and not g.isEmpty()

    @staticmethod
    def _line_points(g):
        """Returns endpoints for single and multi line geoms (supports Z)."""
        parts=g.asMultiPolyline() if g.isMultipart() else [g.asPolyline()]
        out=[]
        for part in parts:
            if len(part)>1:out.extend([QgsPointXY(part[0]),QgsPointXY(part[-1])])
        return out

    def _issue(self,kind,a,ids,geom=None,details='',b=None,crs=None):
        self.results.append({'kind':kind,'ids':[(a.id(),int(fid)) for fid in ids if fid is not None],
            'geometry':QgsGeometry(geom) if geom is not None else None,
            'crs':crs or a.crs(), 'description':details,
            'layers':[a.id()]+([b.id()] if b else [])})

    def _base_scan(self,layer,features,geom_map,kind,progress=None):
        valid=[];hashes=defaultdict(list)
        for idx,f in enumerate(features):
            if progress is not None and idx%200==0:
                progress.setValue(min(progress.maximum(),idx))
                from qgis.PyQt.QtCore import QCoreApplication
                QCoreApplication.processEvents()
                if progress.wasCanceled():raise InterruptedError('Scan cancelled')
            g=geom_map[f.id()]
            if not self._has_geometry(g):
                self._issue('null',layer,[f.id()],None,'Missing or empty feature geometry')
                continue
            try:
                bad=nonfinite_vertices(g,QgsWkbTypes.hasZ(layer.wkbType()),QgsWkbTypes.hasM(layer.wkbType()))
                if bad:
                    self._issue('invalid',layer,[f.id()],None,'Non-finite coordinates at vertex indices '+str(bad[:20]))
                    continue
                if not g.isGeosValid():self._issue('invalid',layer,[f.id()],g,'GEOS geometry validity failed')
            except Exception:self._issue('invalid',layer,[f.id()],g,'Could not validate geometry')
            try:
                normalized=QgsGeometry(g);normalized.normalize()
                key=bytes(normalized.asWkb())
                hashes[key].append(f.id())
            except Exception as exc:
                logging.getLogger(__name__).warning("topology operation at original line 420 failed: %s", exc)
            valid.append(f)
        for ids in hashes.values():
            if len(ids)>1:
                # One issue per redundant feature with all matching FIDs attached.
                for extra in ids[1:]:
                    self._issue('duplicate',layer,ids,geom_map[extra],
                                'Duplicate group: {} features. Confirm keeper before delete.'.format(len(ids)))
                    self.results[-1]['review_extra']=int(extra)
        return valid

    def review_scope(self,layer):
        """Dataset UUID for tracked files; path-based namespace for raw-only QC."""
        source=self.p.key(layer)
        dataset=(self.p.dataset if self.p.layer is layer and self.p.dataset
                 else self.p.store().find(source))
        if dataset:
            self.p.store().migrate_raw_hole_reviews(source,dataset)
            return dataset
        return 'raw-source:'+hashlib.sha256(source.encode('utf-8')).hexdigest()

    def _prepare_reviews(self,a,b,features,other):
        """Bind exceptions to rule, participants and geometry, not display row."""
        scope=self.review_scope(a)
        layers={a.id():(scope,a.crs().authid(),features)}
        if b:layers[b.id()]=(self.review_scope(b),b.crs().authid(),other)
        hashes={}
        def geom_hash(g):
            if not self._has_geometry(g):return 'null'
            return hashlib.sha256(bytes(g.asWkb())).hexdigest()
        needed={pair for issue in self.results if not issue.get('hole_scope') for pair in issue['ids']}
        for lid,(identity,crs,items) in layers.items():
            for f in items:
                if (lid,f.id()) in needed:hashes[(lid,f.id())]=(identity,crs,int(f.id()),geom_hash(f.geometry()))
        accepted=self.p.store().accepted_hole_keys(scope)
        for issue in self.results:
            if not issue.get('hole_scope'):
                participants=sorted(hashes[(lid,fid)] for lid,fid in issue['ids'])
                context=(self.p.key(b) if b else '',a.crs().authid(),participants,issue.get('review_extra'))
                parent='error:v1:'+issue['kind']+':'+hashlib.sha256(repr(context).encode()).hexdigest()
                issue.update(hole_scope=scope,parent_hash=parent,hole_hash=geom_hash(issue['geometry']))
            issue['accepted']=(issue['parent_hash'],issue['hole_hash']) in accepted

    def set_errors_valid(self,issues,valid):
        try:
            keys=[(i['hole_scope'],i['parent_hash'],i['hole_hash']) for i in issues]
            self.p.store().set_topology_reviews(keys,valid)
            changed=set(keys)
            for issue in self.results:
                if (issue['hole_scope'],issue['parent_hash'],issue['hole_hash']) in changed:
                    issue['accepted']=bool(valid)
            self._refresh_issue_counts()
            self._clear_overlay();self._show_overlays()
            if self.inspector is not None and self.p._alive(self.inspector):
                self.inspector._populate()
            self.p.toast('{} topology error(s) {}'.format(len(issues),'marked as valid' if valid else 'reopened for review'))
        except Exception as exc:self.p.error('Cannot update topology review: '+str(exc))

    def _unresolved(self):
        return [issue for issue in self.results if not issue.get('accepted',False)]

    def _refresh_issue_counts(self):
        visible=self._unresolved()
        self.counts=collections.Counter(row['kind'] for row in visible)
        for rule in self._rules():self._set_badge(rule,self.counts[rule])
        self.summary.setText('Errors: {} · Valid errors: {}'.format(
            len(visible),sum(1 for x in self.results if x.get('accepted'))))
        self.summary.setStyleSheet('font-weight:800;color:#b91c1c;' if visible else 'font-weight:800;color:#097a52;')

    def _polygon_scan(self,layer,features,geoms,coverage=False,progress=None):
        # Cache reviewed holes once. Avoid a SQLite transaction/query for every
        # polygon in large datasets (50k building footprints and beyond).
        hole_scope=self.review_scope(layer)
        accepted_holes=self.p.store().accepted_hole_keys(hole_scope)
        da=QgsDistanceArea();da.setSourceCrs(layer.crs(),QgsProject.instance().transformContext())
        ell=QgsProject.instance().ellipsoid()
        da.setEllipsoid(ell if ell and ell.upper()!='NONE' else 'WGS84')
        index=QgsSpatialIndex()
        for f in features:index.addFeature(f)
        seen=set()
        for i,f in enumerate(features):
            g=geoms[f.id()]
            try:
                if g.isMultipart() and len(g.asGeometryCollection())>=2:
                    self._issue('multipart',layer,[f.id()],g,'Multipart polygon: {} parts'.format(len(g.asGeometryCollection())))
                if not g.isGeosValid():continue
                area=abs(float(da.measureArea(g)))
                perimeter=float(da.measurePerimeter(g))
                thin=(4*math.pi*area/(perimeter*perimeter)) if perimeter>0 else 0
                if area<=self.sliver_area and thin<=self.sliver_ratio:
                    self._issue('sliver',layer,[f.id()],g,'Area {:.2f} m², compactness {:.3f}; review before merge'.format(area,thin))
                # Interior holes can be legitimate; mark for REVIEW, not automatic deletion.
                parts=g.asMultiPolygon() if g.isMultipart() else [g.asPolygon()]
                for part in parts:
                    for ring in part[1:]:
                        hole=QgsGeometry.fromPolygonXY([ring])
                        self._issue('holes',layer,[f.id()],hole,'Interior polygon hole (review candidate)')
                        record=self.results[-1]
                        record['hole_scope']=hole_scope
                        record['parent_hash']=hashlib.sha256(bytes(g.asWkb())).hexdigest()
                        record['hole_hash']=hashlib.sha256(bytes(hole.asWkb())).hexdigest()
                        record['accepted']=(record['parent_hash'],record['hole_hash']) in accepted_holes
            except Exception as exc:
                raise ValueError(f"Polygon QC failed for feature {f.id()}: {exc}") from exc
            try:
                for fid in index.intersects(g.boundingBox()):
                    if fid==f.id() or (min(fid,f.id()),max(fid,f.id())) in seen:continue
                    seen.add((min(fid,f.id()),max(fid,f.id())))
                    other=geoms.get(fid)
                    if not self._has_geometry(other) or not other.isGeosValid():continue
                    if g.equals(other):continue  # duplicate already reported
                    if not g.intersects(other):continue
                    overlap=g.intersection(other)
                    if overlap.lastError():raise ValueError(overlap.lastError())
                    if self._has_geometry(overlap) and overlap.area()>0:
                        self._issue('overlap',layer,[f.id(),fid],overlap,'Polygon overlap (area {:.6g} m²)'.format(abs(da.measureArea(overlap))))
            except Exception as exc:
                raise ValueError(f'Overlap check failed for feature {f.id()}: {exc}') from exc
            if progress and i%150==0:
                progress.setValue(min(progress.maximum(),i))
                from qgis.PyQt.QtCore import QCoreApplication
                QCoreApplication.processEvents()
                if progress.wasCanceled():raise InterruptedError('Scan cancelled')
        if coverage:
            self._scan_gaps(layer,features,geoms,da,progress)

    def _scan_gaps(self,layer,features,geoms,da,progress=None):
        # Work on geometry copies; precision applies only to union/difference.
        params=QgsGeometryParameters();params.setGridSize(10.0**(-self.gap_precision) if self.gap_precision else -1.0)
        valid=[geoms[f.id()] for f in features if self._has_geometry(geoms[f.id()]) and geoms[f.id()].isGeosValid()]
        if not valid:return
        def union_all(items):
            parts=[]
            for start in range(0,len(items),1000):
                if progress and progress.wasCanceled():raise InterruptedError('Scan cancelled')
                result=QgsGeometry.unaryUnion(items[start:start+1000],params)
                if result.isNull() or result.lastError():raise ValueError('Coverage union failed: '+result.lastError())
                parts.append(result)
            result=QgsGeometry.unaryUnion(parts,params) if len(parts)>1 else parts[0]
            if result.isNull() or result.lastError():raise ValueError('Coverage union failed: '+result.lastError())
            return result
        internal=self.preset.currentData()=='internal'
        union=union_all(valid) if not internal else None
        boundary=QgsProject.instance().mapLayer(self.coverage_id) if self.coverage_id else None
        if self.coverage_id and boundary is None:raise ValueError('Coverage boundary unavailable; update Rules')
        if internal:
            candidates=self._open_gap_candidates(layer,features,geoms,progress,baseline_only=True)
        elif boundary:
            shapes=[]
            ct=QgsCoordinateTransform(boundary.crs(),layer.crs(),QgsProject.instance())
            for f in boundary.getFeatures(QgsFeatureRequest().setSubsetOfAttributes([])):
                g=QgsGeometry(f.geometry())
                if not self._has_geometry(g) or not g.isGeosValid():raise ValueError('Coverage boundary contains invalid geometry')
                if boundary.crs()!=layer.crs():g.transform(ct)
                shapes.append(g)
            if not shapes:raise ValueError('Coverage boundary is empty')
            missing=union_all(shapes).difference(union,params)
            if missing.lastError():raise ValueError('Coverage difference failed: '+missing.lastError())
            candidates=missing.asGeometryCollection() if missing.isMultipart() else [missing]
        else:
            polys=union.asMultiPolygon() if union.isMultipart() else [union.asPolygon()]
            candidates=[QgsGeometry.fromPolygonXY([ring]) for part in polys for ring in part[1:]]
        # Baseline and narrow adjacent candidates complement enclosed holes.
        # An explicit boundary is authoritative; avoid heuristic results outside it.
        if not boundary and not internal:
            candidates.extend(self._open_gap_candidates(layer,features,geoms,progress))
        scope=self.review_scope(layer)
        accepted=self.p.store().accepted_hole_keys(scope)
        emitted=None
        # Do not report an individual interior hole again as a coverage gap.
        holes=[e['geometry'] for e in self.results if e['kind']=='holes']
        hole_union=union_all(holes) if holes else None
        for candidate in candidates:
            if not self._has_geometry(candidate) or candidate.type()!=Qgis.GeometryType.Polygon:continue
            if hole_union is not None:
                candidate=candidate.difference(hole_union)
                if candidate.lastError():raise ValueError('Hole exclusion failed: '+candidate.lastError())
            if emitted is not None:
                candidate=candidate.difference(emitted)
                if candidate.lastError():raise ValueError('Gap deduplication failed: '+candidate.lastError())
            for gap in candidate.asGeometryCollection() if candidate.isMultipart() else [candidate]:
                if not self._has_geometry(gap) or gap.type()!=Qgis.GeometryType.Polygon:continue
                area=abs(float(da.measureArea(gap)))
                if gap_area_allowed(area,self.gap_min_area,self.gap_max_area):
                    self._issue('gap',layer,[],gap,'Coverage gap candidate {:.6g} m²; verify against imagery or AOI'.format(area))
                    normalized=QgsGeometry(gap);normalized.normalize()
                    record=self.results[-1]
                    record.update(hole_scope=scope,parent_hash='gap:v1',hole_hash=hashlib.sha256(bytes(normalized.asWkb())).hexdigest())
                    record['accepted']=(record['parent_hash'],record['hole_hash']) in accepted
                    emitted=union_all([emitted,gap]) if emitted is not None else gap

    def _open_gap_candidates(self,layer,features,geoms,progress,baseline_only=False):
        """Split-baseline differences and narrow gaps between neighbouring polygons.
        All distance heuristics use a local metric CRS; no source edits are made.
        """
        project=QgsProject.instance()
        center=layer.extent().center()
        ll=QgsCoordinateTransform(layer.crs(),QgsCoordinateReferenceSystem('EPSG:4326'),project).transform(center)
        zone=max(1,min(60,int((ll.x()+180)//6)+1))
        epsg=(32600 if ll.y()>=0 else 32700)+zone if -80<=ll.y()<=84 else (3413 if ll.y()>0 else 3031)
        metric=QgsCoordinateReferenceSystem('EPSG:'+str(epsg))
        forward=QgsCoordinateTransform(layer.crs(),metric,project)
        backward=QgsCoordinateTransform(metric,layer.crs(),project)
        index=QgsSpatialIndex(); shapes={}
        for f in features:
            g=QgsGeometry(geoms[f.id()])
            if not self._has_geometry(g) or not g.isGeosValid():continue
            g.transform(forward);shapes[f.id()]=g
            tmp=QgsFeature();tmp.setId(f.id());tmp.setGeometry(g);index.addFeature(tmp)
        out=[]
        def check_cancel():
            if progress is not None:
                from qgis.PyQt.QtCore import QCoreApplication
                QCoreApplication.processEvents()
                if progress.wasCanceled():raise InterruptedError('Scan cancelled')
        def parts(g):
            if not self._has_geometry(g):return []
            return g.asGeometryCollection() if g.isMultipart() else [g]
        def emit(g):
            if self._has_geometry(g) and g.type()==Qgis.GeometryType.Polygon and g.area()>1e-8:
                copy=QgsGeometry(g);copy.transform(backward);out.append(copy)
        dataset=(self.p.dataset if self.p.layer is layer and self.p.dataset else self.p.store().find(self.p.key(layer)))
        if baseline_only and not dataset:raise ValueError('Internal gap scan needs original tracking baseline; initialize tracking before splitting, or use Feature Comparison with a reference layer.')
        if dataset:
            for n,row in enumerate(self.p.store().baselines(dataset).values()):
                if n%200==0:check_cancel()
                if not row['geom']:continue
                original=QgsGeometry();original.fromWkb(bytes(row['geom']))
                if not self._has_geometry(original) or not original.isGeosValid():continue
                original.transform(forward)
                nearby=[shapes[i] for i in index.intersects(original.boundingBox()) if shapes[i].intersects(original)]
                owners=[g for g in nearby if g.intersection(original).area()>1e-8]
                if len(owners)<2:continue
                missing=original.difference(QgsGeometry.unaryUnion(nearby))
                if missing.lastError():raise ValueError('Baseline difference failed: '+missing.lastError())
                for gap in parts(missing):
                    if sum(gap.distance(g)<1e-5 for g in owners)>=2:emit(gap)
        if baseline_only:return out
        width=self.gap_width
        if width<=0:return out
        # Morphological closing bridges narrow openings between two polygons.
        # Require contact with both neighbours, and remove any other coverage.
        for n,(fid,a) in enumerate(shapes.items()):
            if n%200==0:check_cancel()
            box=QgsRectangle(a.boundingBox());box.grow(width)
            for other_id in index.intersects(box):
                if other_id<=fid:continue
                b=shapes[other_id]
                if a.distance(b)>width:continue
                intersection=a.intersection(b)
                if intersection.lastError():raise ValueError(intersection.lastError())
                if intersection.area()>0:continue
                pair=QgsGeometry.unaryUnion([a,b])
                radius=width*0.55
                closed=pair.buffer(radius,16).buffer(-radius,16)
                if not self._has_geometry(closed):continue
                missing=closed.difference(pair)
                for gap in parts(missing):
                    if gap.area()<=1e-8:continue
                    # Ignore isolated rounded-corner buffer artifacts.
                    touch=gap.buffer(max(width*0.001,1e-6),4)
                    if min(touch.intersection(a).area(),touch.intersection(b).area())<=0:continue
                    occupied=[shapes[i] for i in index.intersects(gap.boundingBox())]
                    clean=gap.difference(QgsGeometry.unaryUnion(occupied)) if occupied else gap
                    for piece in parts(clean):emit(piece)
        return out

    def _line_scan(self,layer,features,geoms,progress=None):
        tolerance=self.endpoint_tolerance
        if tolerance<=0:return
        index=QgsSpatialIndex()
        for f in features:index.addFeature(f)
        graph=defaultdict(list)
        endpoint_events=[]
        for f in features:
            g=geoms[f.id()]
            if not g.isGeosValid():continue
            try:
                if g.length()<self.short_length:
                    self._issue('short_line',layer,[f.id()],g,'Short line (< {:.3g} CRS units)'.format(self.short_length))
                for point in self._line_points(g):
                    eps=max(1e-9,tolerance*1e-6)
                    key=(round(point.x()/eps),round(point.y()/eps))
                    graph[key].append((f.id(),point))
                    endpoint_events.append((f.id(),point,key))
            except Exception as exc:
                logging.getLogger(__name__).warning("topology operation at original line 705 failed: %s", exc)
                continue
        for key,members in graph.items():
            if len(members)==2:
                fid,point=members[0]
                if members[0][0]!=members[1][0]:
                    self._issue('pseudo',layer,[members[0][0],members[1][0]],
                                QgsGeometry.fromPointXY(point),'Degree-2 endpoint candidate; may be intentional segmentation')
            elif len(members)==1:
                fid,point=members[0]
                self._issue('dangle',layer,[fid],QgsGeometry.fromPointXY(point),
                            'Unconnected endpoint candidate; genuine road dead-ends are allowed')
        # Index-based nearby line and crossing checks. Do not blindly connect bridges.
        examined=set()
        for i,f in enumerate(features):
            g=geoms[f.id()]
            if not g.isGeosValid():continue
            for endpoint in self._line_points(g):
                r=QgsRectangle(endpoint.x()-tolerance,endpoint.y()-tolerance,
                               endpoint.x()+tolerance,endpoint.y()+tolerance)
                for near_id in index.intersects(r):
                    if near_id==f.id():continue
                    other=geoms.get(near_id)
                    try:
                        d=QgsGeometry.fromPointXY(endpoint).distance(other)
                        if 1e-12<d<tolerance:
                            self._issue('undershoot',layer,[f.id(),near_id],QgsGeometry.fromPointXY(endpoint),
                                        'Endpoint {:.4g} CRS units from nearby line; candidate only'.format(d))
                    except Exception as exc:
                        logging.getLogger(__name__).warning("topology operation at original line 732 failed: %s", exc)
                        continue
            for other_id in index.intersects(g.boundingBox()):
                pair=(min(f.id(),other_id),max(f.id(),other_id))
                if other_id==f.id() or pair in examined:continue
                examined.add(pair)
                other=geoms.get(other_id)
                if not self._has_geometry(other):continue
                try:
                    if not g.intersects(other) or not g.isGeosValid() or not other.isGeosValid():continue
                    crossing=g.intersection(other)
                    if not self._has_geometry(crossing):continue
                    family=kind_name(crossing.type())
                    if family=='point':
                        self._issue('crossing',layer,[f.id(),other_id],crossing,
                                    'Lines intersect; verify junction/bridge elevation before connecting')
                        # Very near a line endpoint: possible overshoot candidate.
                        for ep in self._line_points(g)+self._line_points(other):
                            try:
                                d=QgsGeometry.fromPointXY(ep).distance(crossing)
                                if 1e-9<d<tolerance:
                                    self._issue('overshoot',layer,[f.id(),other_id],crossing,
                                                'Crossing within endpoint tolerance (possible overshoot)');break
                            except Exception as exc:
                                logging.getLogger(__name__).warning("topology operation at original line 754 failed: %s", exc)
                except Exception as exc:raise ValueError(f'Cross-layer QC failed for feature {f.id()}: {exc}') from exc
            if progress and i%150==0:
                progress.setValue(min(progress.maximum(),i))
                from qgis.PyQt.QtCore import QCoreApplication
                QCoreApplication.processEvents()
                if progress.wasCanceled():raise InterruptedError('Scan cancelled')

    def _cross_scan(self,a,b,items_a,items_b,ga,gb,progress=None):
        """Read-only relation checks; all computed error geometry in A CRS."""
        transform=QgsCoordinateTransform(b.crs(),a.crs(),QgsProject.instance()) if b.crs()!=a.crs() else None
        g_a={f.id():self._geom(f) for f in items_a}
        g_b={}
        index=QgsSpatialIndex()
        for f in items_b:
            g=self._geom(f)
            if not self._has_geometry(g):continue
            if transform:g.transform(transform)
            g_b[f.id()]=g
            q=QgsFeature();q.setId(f.id());q.setGeometry(g);index.addFeature(q)
        for i,f in enumerate(items_a):
            g=g_a[f.id()]
            if not self._has_geometry(g):
                self._issue('invalid',a,[f.id()],None,'Missing geometry in target A')
                continue
            try:
                if not g.isGeosValid():
                    self._issue('invalid',a,[f.id()],g,'Invalid target A geometry')
                    continue
                candidates=index.intersects(g.boundingBox())
                hit=False
                for fidb in candidates:
                    h=g_b.get(fidb)
                    if not self._has_geometry(h) or not h.isGeosValid():continue
                    if ga=='polygon' and gb=='polygon':
                        if g.equals(h):
                            self.results.append({'kind':'duplicate','ids':[(a.id(),f.id()),(b.id(),fidb)],
                                'geometry':g,'crs':a.crs(),'description':'Identical geometry between A and B'})
                            hit=True
                        elif g.intersects(h):
                            fragment=g.intersection(h)
                            if fragment.lastError():raise ValueError(fragment.lastError())
                            if self._has_geometry(fragment) and fragment.area()>0:
                                self.results.append({'kind':'overlap','ids':[(a.id(),f.id()),(b.id(),fidb)],
                                    'geometry':fragment,'crs':a.crs(),'description':'Cross-layer polygon overlap'})
                                hit=True
                    elif ga=='line' and gb=='line':
                        # Near-miss endpoints are UNSHOOTS: not actual connected junctions.
                        for pt in self._line_points(g):
                            p_geom=QgsGeometry.fromPointXY(pt)
                            distance=p_geom.distance(h)
                            if 1e-9<distance<self.endpoint_tolerance:
                                self.results.append({'kind':'undershoot','ids':[(a.id(),f.id()),(b.id(),fidb)],
                                    'geometry':p_geom,'crs':a.crs(),'description':
                                    'Target endpoint {:.3g} CRS units from reference line'.format(distance)})
                        if g.equals(h):
                            self.results.append({'kind':'duplicate','ids':[(a.id(),f.id()),(b.id(),fidb)],
                                'geometry':g,'crs':a.crs(),'description':'Duplicate line across layers'});hit=True
                        elif g.intersects(h):
                            overlap=g.intersection(h)
                            if self._has_geometry(overlap):
                                self.results.append({'kind':'crossing','ids':[(a.id(),f.id()),(b.id(),fidb)],
                                    'geometry':overlap,'crs':a.crs(),'description':'Line-line intersection; verify intended connection'});hit=True
                                for ep in self._line_points(g):
                                    d=QgsGeometry.fromPointXY(ep).distance(overlap)
                                    if 1e-9<d<self.endpoint_tolerance:
                                        self.results.append({'kind':'overshoot','ids':[(a.id(),f.id()),(b.id(),fidb)],
                                            'geometry':overlap,'crs':a.crs(),'description':'Crossing near endpoint; overshoot candidate'})
                                        break
                    elif ga=='polygon' and gb=='line':
                        if g.intersects(h):
                            crossing=g.intersection(h)
                            if self._has_geometry(crossing):
                                self.results.append({'kind':'crossing','ids':[(a.id(),f.id()),(b.id(),fidb)],
                                    'geometry':crossing,'crs':a.crs(),'description':'Reference line intersects target polygon'})
                                hit=True
                    elif ga=='point' and gb=='point':
                        if g.equals(h):
                            self.results.append({'kind':'duplicate','ids':[(a.id(),f.id()),(b.id(),fidb)],
                                'geometry':g,'crs':a.crs(),'description':'Duplicate point across layers'})
                            hit=True
                    else:
                        if g.intersects(h):hit=True
                if ('outside_reference' in self._rules()) and not hit:
                    self._issue('outside_reference',a,[f.id()],g,'No corresponding reference geometry found')
            except Exception as exc:raise ValueError(f'Cross-layer QC failed for feature {f.id()}: {exc}') from exc
            if progress and i%150==0:
                progress.setValue(min(progress.maximum(),i))
                from qgis.PyQt.QtCore import QCoreApplication
                QCoreApplication.processEvents()
                if progress.wasCanceled():raise InterruptedError('Scan cancelled')

    def scan_all(self,silent=False):
        a,b=self._valid_layers()
        if not a:return
        self._clear_overlay()
        self.results=[]
        size=max(0,int(a.featureCount()))
        progress=None
        if not silent:
            progress=QProgressDialog('Checking topology…','Cancel',0,size,self.p.iface.mainWindow())
            progress.setWindowTitle('ETT — Topology Scan')
            progress.setMinimumDuration(200)
        try:
            request=QgsFeatureRequest().setSubsetOfAttributes([])
            features=list(a.getFeatures(request))
            ga=kind_name(a.geometryType())
            if b:
                other=list(b.getFeatures(request))
                self._cross_scan(a,b,features,other,ga,kind_name(b.geometryType()),progress)
            else:
                geoms={f.id():self._geom(f) for f in features}
                valid=self._base_scan(a,features,geoms,ga,progress)
                if ga=='polygon':self._polygon_scan(a,valid,geoms,self.preset.currentData(),progress)
                elif ga=='line':self._line_scan(a,valid,geoms,progress)
            # Only now may counters be green. Errors excluded from active preset are hidden.
            used=set(self._rules())
            self.results=[row for row in self.results if row['kind'] in used]
            self._prepare_reviews(a,b,features,other if b else [])
            self._refresh_issue_counts()
            self.scan_key=(a.id(),b.id() if b else None,tuple(sorted(used)))
            self._show_overlays()
            if self.inspector is not None:
                try:self.inspector.close()
                except Exception as exc:
                    logging.getLogger(__name__).warning("topology operation at original line 878 failed: %s", exc)
                self.inspector=None
            if not silent:self.p.toast('{} unresolved topology issue(s) found'.format(len(self._unresolved())))
        except InterruptedError:
            self._invalidate();self.summary.setText('Errors: — · Canceled / not verified')
        except Exception as exc:
            self._invalidate()
            self.p._log_error('Topology scan',exc)
            if not silent:self.p.error('Topology scan incomplete: '+str(exc))
            else:self.summary.setText('Errors: — · Live scan failed; use Scan All')
        finally:
            if progress is not None:progress.close()

    def _clear_overlay(self):
        self.clear_vertex_markers()
        for band in self.overlay_bands:
            try:
                if self.p._alive(band):band.hide();band.deleteLater()
            except (RuntimeError,ReferenceError,AttributeError):pass
        self.overlay_bands=[]

    def _show_overlays(self):
        # One overlay PER category/geometry type, not thousands of Qt items.
        maps={}
        for issue in self._unresolved()[:MAX_OVERLAY]:
            g=issue['geometry']
            if not self._has_geometry(g):continue
            t=g.type();key=(issue['kind'],int(t))
            if key not in maps:
                band=QgsRubberBand(self.p.canvas,t)
                band.setColor(QColor(COLORS.get(issue['kind'],'#dc2626')))
                band.setFillColor(QColor(239,68,68,55) if issue['kind'] in ('gap','overlap','missing') else QColor(0,0,0,0))
                band.setWidth(2)
                band.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                maps[key]=band;self.overlay_bands.append(band)
            try:maps[key].addGeometry(g,issue['crs'])
            except Exception as exc:
                logging.getLogger(__name__).warning("topology operation at original line 914 failed: %s", exc)
                continue
        self.p.canvas.refresh()

    def focus_issue(self,issue):
        if not issue:return
        self.clear_vertex_markers()
        # Inspection must never select source features or enter a map tool.
        # Native vertex editing can begin immediately on the active source layer.
        a=self.target_layer()
        if a is not None and self.p.iface.activeLayer()!=a:
            self.p.iface.setActiveLayer(a)
        geom=issue['geometry']
        if self._has_geometry(geom):
            try:
                bounds=geom.boundingBox()
                if issue['crs']!=self.p.canvas.mapSettings().destinationCrs():
                    ct=QgsCoordinateTransform(issue['crs'],self.p.canvas.mapSettings().destinationCrs(),QgsProject.instance())
                    bounds=ct.transformBoundingBox(bounds)
                bounds.scale(1.6)
                self.p.canvas.setExtent(bounds);self.p.canvas.refresh()
                self.p.canvas.flashGeometries([geom],issue['crs'],QColor(COLORS.get(issue['kind'],'#e11d48')),
                    QColor(255,255,255,0),3,450)
            except Exception as exc:self.p._log_error('Show topology error',exc)
        else:
            self.p.toast('No safe error geometry to flash; feature ID is listed in the inspector.')
        if issue['kind'] in ('overlap','invalid'):self.show_vertices(issue)

    def show_errors(self,rule=None):
        if isinstance(rule,bool):rule=None
        if rule and rule not in self._rules():
            self.p.toast("Enable gap detection in Rules or select Polygon Coverage.");return
        if self.scan_key is None:
            self.p.toast('Run Scan All first to verify topology issues')
            return
        if self.inspector is not None:
            try:
                self.inspector.set_filter(rule);self.inspector.show();self.inspector.raise_();self.inspector.activateWindow();return
            except (RuntimeError,ReferenceError):self.inspector=None
        dlg=ErrorInspector(self)
        self.inspector=dlg
        dlg.set_filter(rule);dlg.show()

    def _selected_issue(self):
        if self.inspector is None or not self.p._alive(self.inspector):return None
        return self.inspector.selected_issue()

    def fix_or_edit(self):
        issue=self._selected_issue()
        if issue is None:
            self.show_errors()
            return
        self.repair_issue(issue)

    def repair_issue(self,issue):
        if issue.get('accepted'):
            self.p.toast('Unmark Valid Error before editing an accepted error')
            return
        a=self.target_layer()
        if a is None:return
        if self.reference_layer() is not None:
            self.p.toast('Cross-layer rules are review-only in this test build; edit target A manually.')
            self.manual_edit(issue);return
        kind=issue['kind']
        choices=['Edit Manually']
        if kind in ('duplicate','null'):choices.insert(0,'Preview & Fix (QGIS undoable)')
        if kind=='invalid':choices.extend(['Preview validated geometry repair','Restore selected feature geometry from saved provider'])
        if kind=='gap':choices.append('Preview gap as new feature')
        if kind=='holes':choices.append('Preview selected hole fill')
        if kind=='multipart':choices.append('Convert to singlepart features')
        item,ok=QInputDialog.getItem(self.p.iface.mainWindow(),'Topology Correction',
            '{} · {}'.format(LABELS.get(kind,kind),issue['description']),choices,0,False)
        if not ok:return
        if item=='Edit Manually':self.manual_edit(issue);return
        ids=[fid for lid,fid in issue['ids'] if lid==a.id()]
        if kind=='invalid':
            if item.startswith('Restore'):self.restore_saved_geometry(issue)
            else:self.preview_invalid(issue)
            return
        elif kind=='holes':self.fill_hole(issue);return
        elif kind=='multipart':self.convert_multipart([issue]);return
        elif kind=='duplicate':
            if any(x.get('accepted') and x['kind']=='duplicate' and set(x['ids']).intersection(issue['ids']) for x in self.results):
                self.p.toast('Reopen accepted duplicates in this group before automatic repair');return
            self.p.remove_duplicates_safe(groups_override=[ids])
        elif kind=='null':self.p.remove_null(target_fids=ids)
        elif kind=='gap':self._fill_gap(issue)
        self._invalidate();self.summary.setText('Error results need recheck after fix / undo / save')
        self._live_timer.stop()

    def convert_multipart(self,issues):
        a=self.target_layer()
        if not a or self.reference_layer() or not self.p._saved_layer_or_raw(a):return
        try:
            ids={fid for issue in issues if issue['kind']=='multipart' and not issue.get('accepted') for lid,fid in issue['ids'] if lid==a.id()}
            plans=[]
            for fid in sorted(ids):
                f=a.getFeature(fid);g=f.geometry()
                if not f.isValid() or not g.isMultipart():continue
                parts=g.asGeometryCollection()
                if len(parts)<2:continue
                for part in parts:
                    if QgsWkbTypes.isMultiType(a.wkbType()):part.convertToMultiType()
                    validate_for_layer(part,a)
                plans.append((f,parts))
            if not plans:return
            if QMessageBox.question(self.p.iface.mainWindow(),'Convert Multipart',
                'Split {} selected features into {} individual features? Original attributes are copied where safe; generated IDs use layer defaults. Review constraints before saving. QGIS Undo available.'.format(len(plans),sum(len(parts) for f,parts in plans)),QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
            backup=self.p._create_maintenance_backup(a)
            if not a.isEditable() and not a.startEditing():raise ValueError('Cannot start editing')
            a.beginEditCommand('ETT Multipart to Singlepart')
            try:
                for f,parts in plans:
                    if not a.changeGeometry(f.id(),parts[0]):raise ValueError('Cannot replace first part')
                    for part in parts[1:]:
                        attrs={i:v for i,v in enumerate(f.attributes()) if i not in a.dataProvider().pkAttributeIndexes() and a.fields()[i].name().lower() not in ('fid','ogc_fid')}
                        extra=QgsVectorLayerUtils.createFeature(a,part,attrs)
                        if not a.addFeature(extra):raise ValueError('Cannot add polygon part')
                a.endEditCommand()
            except Exception:
                a.destroyEditCommand();raise
            self._invalidate()
            self._live_timer.stop()
            self.p.toast('Multipart conversion queued; review attributes and Save in QGIS. Backup: '+backup)
        except Exception as exc:self.p.error('Multipart conversion failed: '+str(exc))

    def manual_edit(self,issue):
        self.focus_issue(issue)
        a=self.target_layer()
        if not a:return
        pending_edits=a.isEditable() and a.isModified()
        # Allow manual recovery after a failed provider commit; never discard existing edits.
        self.p.iface.setActiveLayer(a)
        # Explicit manual action retains feature selection for delete/merge workflows.
        if issue['kind'] not in ('overlap','invalid','gap','holes'):
            a.selectByIds([fid for lid,fid in issue['ids'] if lid==a.id()])
        if not a.isEditable():
            if not a.startEditing():self.p.error('Source layer is not editable');return
        try:
            action=self.p.iface.actionVertexToolActiveLayer()
            if action:action.trigger()
        except (AttributeError,RuntimeError):pass
        self.p.toast('Manual Topology Editing — normal tracking; QGIS Save/Undo; re-scan after editing.')

    def _map_tool_changed(self,*args):
        # Native tools always own input; inspection markers are only visual aids.
        self.clear_vertex_markers()

    def clear_highlights(self,*args):
        self.cancel_gap_pick()
        self._clear_overlay()
        self.p.canvas.refresh()

    def clear_vertex_markers(self,*args):
        for marker in self.vertex_markers:
            try:self.p.canvas.scene().removeItem(marker)
            except (RuntimeError,ReferenceError):pass
        self.vertex_markers=[]

    def _marker(self,point,crs,color):
        if not math.isfinite(point.x()) or not math.isfinite(point.y()):return
        dest=self.p.canvas.mapSettings().destinationCrs()
        if crs!=dest:point=QgsCoordinateTransform(crs,dest,QgsProject.instance()).transform(point)
        if not math.isfinite(point.x()) or not math.isfinite(point.y()):return
        marker=QgsVertexMarker(self.p.canvas);marker.setCenter(point)
        marker.setColor(QColor(color));marker.setIconType(QgsVertexMarker.IconType.ICON_CIRCLE)
        marker.setIconSize(8);marker.setPenWidth(2)
        marker.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.vertex_markers.append(marker)

    def show_selected_vertices(self,*args):
        issue=self._selected_issue()
        if not issue or issue['kind'] not in ('overlap','invalid'):
            self.p.toast('Select one overlap or invalid geometry error in Show Errors.');return
        self.focus_issue(issue)

    def show_vertices(self,issue):
        geom=issue.get('geometry');kind=issue['kind']
        try:
            for lid,fid in issue['ids']:
                layer=QgsProject.instance().mapLayer(lid)
                if layer is None:continue
                g=layer.getFeature(fid).geometry()
                if not self._has_geometry(g):continue
                if kind=='invalid':
                    bad=nonfinite_vertices(g,QgsWkbTypes.hasZ(layer.wkbType()),QgsWkbTypes.hasM(layer.wkbType()))
                    if bad:
                        self.p.toast('FID {}: non-finite vertex indices {}. Use Vertex Editor or Undo.'.format(fid,bad[:20]))
                        continue
                    errors=g.validateGeometry()
                    reasons=[]
                    for error in errors:
                        reasons.append(error.what())
                        if error.hasWhere():self._marker(error.where(),layer.crs(),'#ef4444')
                    if reasons:self.p.toast('FID {}: {}'.format(fid,'; '.join(reasons[:3])))
                elif self._has_geometry(geom):
                    region=QgsGeometry(geom)
                    if issue['crs']!=layer.crs():region.transform(QgsCoordinateTransform(issue['crs'],layer.crs(),QgsProject.instance()))
                    for v in g.vertices():
                        pt=QgsPointXY(v)
                        if region.intersects(QgsGeometry.fromPointXY(pt)):self._marker(pt,layer.crs(),'#ef4444')
            if kind=='overlap' and self._has_geometry(geom):
                for v in geom.vertices():self._marker(QgsPointXY(v),issue['crs'],'#f59e0b')
        except Exception as exc:self.p._log_error('Topology vertex markers',exc)

    def restore_saved_geometry(self,issue):
        """Recover only one corrupt edit-buffer geometry, not the entire layer."""
        a=self.target_layer()
        ids=[fid for lid,fid in issue['ids'] if a and lid==a.id()]
        if len(ids)!=1 or issue.get('accepted') or not a.isEditable():return
        fid=ids[0]
        try:
            saved=next(a.dataProvider().getFeatures(QgsFeatureRequest().setFilterFid(fid)),None)
            if saved is None or not saved.isValid():raise ValueError('No saved provider feature with this ID')
            fixed=QgsGeometry(saved.geometry());validate_for_layer(fixed,a)
            original=a.getFeature(fid).geometry();old_wkb=bytes(original.asWkb())
            band=QgsRubberBand(self.p.canvas,fixed.type());band.setColor(QColor('#16a34a'));band.addGeometry(fixed,a.crs())
            try:
                choice=QMessageBox.question(self.p.iface.mainWindow(),'Restore saved feature geometry',
                    'Restore FID {} to its current saved provider geometry?\nOnly this feature geometry will be replaced; its unsaved geometry changes will be lost unless you Undo. Other edits and attributes are left intact. No automatic save.'.format(fid),
                    QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
            finally:band.hide();band.deleteLater()
            if choice!=QMessageBox.StandardButton.Yes:return
            if bytes(a.getFeature(fid).geometry().asWkb())!=old_wkb:raise ValueError('Feature changed during preview; retry')
            a.beginEditCommand('ETT Restore saved geometry')
            try:
                if not a.changeGeometry(fid,fixed):raise ValueError('QGIS rejected restored geometry')
                a.endEditCommand()
            except Exception:a.destroyEditCommand();raise
            self.p.toast('Restored only FID {} in edit buffer. Review and Save in QGIS.'.format(fid))
        except Exception as exc:self.p.error('Restore refused: '+str(exc))

    def preview_invalid(self,issue):
        a=self.target_layer()
        ids=[fid for lid,fid in issue['ids'] if a and lid==a.id()]
        if len(ids)!=1 or issue.get('accepted'):return
        fid=ids[0];original=a.getFeature(fid).geometry()
        try:
            # GEOS operations on non-finite input are not a safe recovery route.
            if nonfinite_vertices(original,QgsWkbTypes.hasZ(a.wkbType()),QgsWkbTypes.hasM(a.wkbType())):
                raise ValueError('Original has non-finite coordinates. Undo the failed repair or restore a verified geometry manually.')
            fixed=original.makeValid()
            if QgsWkbTypes.isMultiType(a.wkbType()) and not fixed.isMultipart():fixed.convertToMultiType()
            validate_for_layer(fixed,a)
            self._preview_replace(a,fid,original,fixed,'Geometry repair')
        except Exception as exc:self.p.error('Repair refused: '+str(exc))

    def fill_selected_hole(self,*args):
        issue=self._selected_issue()
        if issue and issue['kind']=='holes':self.fill_hole(issue)
        else:self.p.toast('Select one unresolved polygon hole in Show Errors.')

    def fill_hole(self,issue):
        a=self.target_layer()
        ids=[fid for lid,fid in issue['ids'] if a and lid==a.id()]
        if len(ids)!=1 or issue.get('accepted') or self.reference_layer() is not None:return
        fid=ids[0];original=a.getFeature(fid).geometry()
        try:
            validate_for_layer(original,a)
            fixed=original.combine(issue['geometry'])
            if QgsWkbTypes.isMultiType(a.wkbType()) and not fixed.isMultipart():fixed.convertToMultiType()
            validate_for_layer(fixed,a)
            self._preview_replace(a,fid,original,fixed,'Selected hole fill')
        except Exception as exc:self.p.error('Hole fill refused: '+str(exc))

    def _preview_replace(self,a,fid,original,fixed,label):
        # Reuse the saved-layer guard and maintenance accounting. Manual recovery
        # remains available when a failed commit has left an existing edit buffer.
        if not self.p._saved_layer_or_raw(a):return
        band=QgsRubberBand(self.p.canvas,fixed.type());band.setColor(QColor('#16a34a'))
        band.setFillColor(QColor(22,163,74,45));band.addGeometry(fixed,a.crs());band.show()
        try:
            confirm=QMessageBox.question(self.p.iface.mainWindow(),label,
                'Preview highlighted in green. Apply this change to FID {}?\nReview shape and parts. QGIS Undo is available; no automatic save.'.format(fid),
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
        finally:
            band.hide();band.deleteLater()
        if confirm!=QMessageBox.StandardButton.Yes:return
        if bytes(a.getFeature(fid).geometry().asWkb())!=bytes(original.asWkb()):raise ValueError('Feature changed during preview; scan again')
        validate_for_layer(fixed,a)
        backup=self.p._create_maintenance_backup(a)
        dataset=self.p.dataset if self.p.layer is a else None
        affected={str(fid)};pins={}
        if dataset:
            states=self.p.store().status(dataset)
            pins={u:states[u] for u in self.p.store().links(dataset).get(str(fid),()) if u in states}
        if not a.isEditable() and not a.startEditing():raise ValueError('Cannot start editing')
        a.beginEditCommand('ETT '+label)
        try:
            if not a.changeGeometry(fid,fixed):raise ValueError('QGIS rejected geometry')
            a.endEditCommand()
        except Exception:
            a.destroyEditCommand();raise
        if dataset:self.p.maintenance_pending={'operation':'REPAIR_ONLY','affected_old':affected,'affected_current':affected,'pins':pins,'expected':{str(fid):bytes(fixed.asWkb())}}
        self.p.toast(label+' queued; inspect and Save in QGIS. Backup: '+backup)

    def pick_gap(self):
        if self.scan_key is None:
            self.p.error('Run Scan All in Polygon Coverage preset before clicking to fill a gap.');return
        if not any(x['kind']=='gap' and not x.get('accepted') for x in self.results):
            self.p.toast('No unresolved gaps to click.');return
        if self.gap_tool is None:
            self.gap_tool=GapPickTool(self)
            self.gap_tool.canvasClicked.connect(self._gap_clicked)
        if self.p.canvas.mapTool()==self.gap_tool:
            self.cancel_gap_pick();return
        self.previous_map_tool=self.p.canvas.mapTool()
        self.p.canvas.setMapTool(self.gap_tool)
        self.p.toast('Click INSIDE a highlighted gap. Escape cancels; the edit requires confirmation.')

    def _gap_clicked(self,point,*args):
        try:
            a=self.target_layer()
            if a is None:return
            pt=QgsGeometry.fromPointXY(point)
            canvas_crs=self.p.canvas.mapSettings().destinationCrs()
            if canvas_crs!=a.crs():
                pt.transform(QgsCoordinateTransform(canvas_crs,a.crs(),QgsProject.instance()))
            found=[issue for issue in self.results if issue['kind']=='gap' and not issue.get('accepted') and
                    self._has_geometry(issue['geometry']) and issue['geometry'].contains(pt)]
            if len(found)==1:
                self.focus_issue(found[0]);self._fill_gap(found[0])
            elif not found:self.p.toast('Click was outside all detected gap areas.')
            else:self.p.error('Multiple gaps match this click. Select one from Show Errors instead.')
        except Exception as exc:self.p.error('Could not inspect clicked gap: '+str(exc))
        finally:
            self.cancel_gap_pick()

    def cancel_gap_pick(self):
        try:
            if self.gap_tool is not None and self.p.canvas.mapTool()==self.gap_tool:
                if self.previous_map_tool and self.previous_map_tool is not self.gap_tool and self.p._alive(self.previous_map_tool):
                    self.p.canvas.setMapTool(self.previous_map_tool)
                else:
                    self.p.canvas.unsetMapTool(self.gap_tool)
        except (RuntimeError,ReferenceError):pass
        finally:self.previous_map_tool=None

    def _fill_gap(self,issue):
        a=self.target_layer()
        g=QgsGeometry(issue['geometry']) if issue.get('geometry') is not None else None
        if a is None or not self._has_geometry(g):return
        try:
            if QgsWkbTypes.isMultiType(a.wkbType()) and not g.isMultipart():g.convertToMultiType()
            validate_for_layer(g,a)
        except Exception as exc:self.p.error('Gap rejected: '+str(exc));return
        if issue.get('accepted'):self.p.toast('Unmark Valid Gap before filling');return
        if self.p.layer is not None and self.p.layer is not a:
            self.p.error('Stop tracking another layer before modifying gaps on this layer');return
        if a.isEditable() and a.isModified():
            self.p.error('Save or rollback existing edits before tracking-safe gap fill');return
        if not self.p._saved_layer_or_raw(a):return
        if kind_name(a.geometryType())!='polygon' or not bool(self.preset.currentData()):
            self.p.error('Gap fill is available only in Polygon Coverage mode');return
        confirm=QMessageBox.question(self.p.iface.mainWindow(),'Preview & Fill Coverage Gap',
            'Fill the highlighted gap candidate with one new polygon?\n'
            'Review imagery/AOI first: legitimate holes must not be filled.\n'
            'Attributes may be unset; validate after edit.\n'
            'A backup will be made first. This is Topology Maintenance, NOT production credit.',
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
        if confirm!=QMessageBox.StandardButton.Yes:return
        try:
            if self.scan_key is None or not self.p._saved_layer_or_raw(a):raise ValueError('Layer changed during preview; scan again')
            backup=self.p._create_maintenance_backup(a)
            if not a.isEditable() and not a.startEditing():raise ValueError('Cannot start layer editing')
            feature=QgsVectorLayerUtils.createFeature(a,g)
            validate_for_layer(feature.geometry(),a)
            a.beginEditCommand('ETT Fill Coverage Gap (maintenance)')
            try:
                if not a.addFeature(feature):raise ValueError('Provider rejected gap feature; no change')
                a.endEditCommand()
            except Exception:
                a.destroyEditCommand();raise
            a.selectByIds([feature.id()])
            if self.p.layer is a and self.p.dataset:
                # Signatures are resolved after save to provider (FIDs can change).
                self.p.maintenance_pending={'operation':'GAP_FILL_MAINTENANCE',
                    'new_geometry_hashes':{__import__('hashlib').sha256(bytes(g.asWkb())).hexdigest()},'new_units_not_processed':True}
            self.p.toast('Gap created as separate feature; set required attributes and merge manually, then Save. Backup: '+backup)
        except Exception as exc:self.p.error('Gap fill canceled: '+str(exc))

    def _make_error_memory(self,issues,kind,crs,label='Errors'):
        provider_type={'point':'MultiPoint','line':'MultiLineString','polygon':'MultiPolygon'}[kind]
        layer=QgsVectorLayer('{}?crs={}'.format(provider_type,crs.authid() or 'EPSG:4326'),
            'ETT '+label+' — '+kind,'memory')
        if not layer.isValid():raise ValueError('Could not create temporary error layer')
        layer.setCustomProperty('ett_error_overlay',True)
        from qgis.PyQt.QtCore import QMetaType
        layer.dataProvider().addAttributes([QgsField('rule',QMetaType.Type.QString),
             QgsField('fids',QMetaType.Type.QString),QgsField('details',QMetaType.Type.QString),
             QgsField('status',QMetaType.Type.QString),QgsField('review_utc',QMetaType.Type.QString)])
        layer.updateFields()
        features=[]
        for issue in issues:
            g=issue['geometry']
            if not self._has_geometry(g):continue
            if kind_name(g.type())!=kind:continue
            geom=QgsGeometry(g)
            if issue['crs']!=crs:
                geom.transform(QgsCoordinateTransform(issue['crs'],crs,QgsProject.instance()))
            # Memory layer provider may otherwise reject single/multi family mixes.
            if not geom.isMultipart():geom.convertToMultiType()
            f=QgsFeature(layer.fields());f.setGeometry(geom)
            f.setAttributes([LABELS.get(issue['kind'],issue['kind']),
                             ','.join('{}:{}'.format(lid[:6],fid) for lid,fid in issue['ids']),
                             issue['description'][:250],
                             'VALID' if issue.get('accepted') else 'UNRESOLVED',
                             issue.get('reviewed_at','')])
            features.append(f)
        if features:
            result=layer.dataProvider().addFeatures(features)
            if not result[0]:raise ValueError('Error geometry memory layer rejected features')
        layer.updateExtents()
        layer.setReadOnly(True)
        return layer

    def export_errors(self):
        if self.scan_key is None:
            self.p.toast('Scan topology before exporting errors');return
        selection,ok=QInputDialog.getItem(self.p.iface.mainWindow(),'Export Topology Errors','Records (current scan):',
            ['Unresolved errors','Valid errors (QC review)','All errors'],0,False)
        if not ok:return
        mode={'Unresolved errors':'unresolved','Valid errors (QC review)':'valid','All errors':'all'}[selection]
        self.export_review_records(mode)

    def export_review_records(self,mode):
        if self.scan_key is None:
            self.p.toast('Scan topology before exporting errors');return
        issues=[i for i in self.results if mode=='all' or bool(i.get('accepted'))==(mode=='valid')]
        if not issues:
            self.p.toast('No matching errors in current scan');return
        action,ok=QInputDialog.getItem(self.p.iface.mainWindow(),'Export Topology Errors','Output:',
            ['Export Shapefiles + CSV to Folder','Create Temporary QGIS Error Layers'],0,False)
        if not ok:return
        a=self.target_layer()
        try:
            dates={scope:self.p.store().topology_review_dates(scope) for scope in {i['hole_scope'] for i in issues}}
            issues=[dict(i,reviewed_at=dates[i['hole_scope']].get((i['parent_hash'],i['hole_hash']),'') if i.get('accepted') else '') for i in issues]
            types={kind_name(i['geometry'].type()) for i in issues if self._has_geometry(i['geometry'])}
            generated=[]
            for kind in ('polygon','line','point'):
                if kind not in types:continue
                generated.append(self._make_error_memory(issues,kind,a.crs(),mode.title()+' Errors'))
            if action.startswith('Create Temporary'):
                for generated_layer in generated:QgsProject.instance().addMapLayer(generated_layer)
                self.p.toast('{} temporary layer(s); geometryless records require CSV export'.format(len(generated)))
                return
            folder=QFileDialog.getExistingDirectory(self.p.iface.mainWindow(),'Export Topology Errors',os.path.expanduser('~'))
            if not folder:return
            # Unique run directory prevents stale shapefiles and accidental overwrites.
            import tempfile
            folder=tempfile.mkdtemp(prefix='ETT_'+mode+'_',dir=folder)
            for generated_layer in generated:
                kind=kind_name(generated_layer.geometryType())
                filename=os.path.join(folder,'ETT_'+mode+'_errors_'+kind+'.shp')
                opts=QgsVectorFileWriter.SaveVectorOptions();opts.driverName='ESRI Shapefile';opts.fileEncoding='UTF-8'
                result=QgsVectorFileWriter.writeAsVectorFormatV3(generated_layer,filename,QgsProject.instance().transformContext(),opts)
                if result[0]!=QgsVectorFileWriter.WriterError.NoError:raise ValueError('Cannot export {}: {}'.format(kind,result))
            with open(os.path.join(folder,'ETT_'+mode+'_errors.csv'),'w',newline='',encoding='utf-8-sig') as out:
                writer=csv.writer(out);writer.writerow(['type','feature_ids','layers','details','status','reviewed_at_utc','has_geometry','review_scope','parent_hash','geometry_hash'])
                for issue in issues:
                    layer_names=[]
                    for lid in issue['layers']:
                        layer=QgsProject.instance().mapLayer(lid)
                        layer_names.append(layer.name() if layer else lid)
                    writer.writerow([LABELS.get(issue['kind'],issue['kind']),
                        '; '.join('{}:{}'.format(i,fid) for i,fid in issue['ids']),'; '.join(layer_names),issue['description'],
                        'VALID' if issue.get('accepted') else 'UNRESOLVED',issue['reviewed_at'],
                        self._has_geometry(issue['geometry']),issue['hole_scope'],issue['parent_hash'],issue['hole_hash']])
            self.p.toast('Saved {} error record(s), shapefiles and CSV to {}'.format(len(issues),folder))
        except Exception as exc:self.p.error('Error export unsuccessful: '+str(exc))

    def handle_removal(self,ids):
        # Disconnect before QgsProject destroys its C++ layer instances.
        if set(self._scan_layer_ids).intersection(ids):
            self._disconnect_live()
            self._invalidate()
            self._scan_layer_ids=()

    def cleanup(self):
        try:self.p.canvas.mapToolSet.disconnect(self._map_tool_changed)
        except (RuntimeError,ReferenceError,TypeError):pass
        self.cancel_gap_pick()
        if self.gap_tool is not None:
            try:
                if self.p._alive(self.p.canvas) and self.p.canvas.mapTool()==self.gap_tool:
                    self.p.canvas.unsetMapTool(self.gap_tool)
                if self.p._alive(self.gap_tool):self.gap_tool.canvasClicked.disconnect(self._gap_clicked)
            except (RuntimeError,ReferenceError,TypeError):pass
            self.gap_tool=None
        self._live_timer.stop()
        self._disconnect_live()
        self._clear_overlay()
        if self.inspector is not None:
            try:self.inspector.close()
            except Exception as exc:
                logging.getLogger(__name__).warning("topology operation at original line 1408 failed: %s", exc)
            self.inspector=None


class ErrorInspector(QDockWidget):
    """Resizable/floatable QGIS dock, not a fixed-size or modal popup."""
    def __init__(self,workspace):
        super().__init__('ETT · Topology Errors',workspace.p.iface.mainWindow())
        self.w=workspace
        self.setObjectName('ETTTopologyErrorInspectorDock')
        self.setAllowedAreas(Qt.DockWidgetArea.AllDockWidgetAreas)
        self.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetMovable |
                         QDockWidget.DockWidgetFeature.DockWidgetFloatable |
                         QDockWidget.DockWidgetFeature.DockWidgetClosable)
        self.setMinimumSize(220,100)
        self.resize(750,340)
        body=QWidget()
        root=QVBoxLayout(body);root.setContentsMargins(6,5,6,5);root.setSpacing(5)
        legend=QLabel('Select a row to locate the error. Edit directly with native QGIS tools; Fix / Edit is optional.')
        legend.setWordWrap(True);root.addWidget(legend)
        row=QHBoxLayout();row.addWidget(QLabel('Filter:'))
        self.filter=QComboBox();self.filter.addItem('All errors',None)
        for kind in workspace._rules():
            self.filter.addItem(LABELS.get(kind,kind),kind)
        self.filter.currentIndexChanged.connect(self._populate)
        row.addWidget(self.filter,1)
        self.review_filter=QComboBox()
        self.review_filter.addItem('Unresolved errors','unresolved')
        self.review_filter.addItem('Valid errors','valid')
        self.review_filter.addItem('All errors','all')
        self.review_filter.setToolTip('Valid errors remain available for QC and can be reopened')
        self.review_filter.currentIndexChanged.connect(self._populate)
        row.addWidget(self.review_filter)
        root.addLayout(row)
        self.table=QTableWidget();self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(['Type','Layer/FIDs','Description / Review Status','Location'])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.table,1)
        buttons=QHBoxLayout();second=QHBoxLayout()
        self.hole_button=QPushButton('Mark as Valid Error')
        self.hole_button.setToolTip('Accept one or multiple selected topology exceptions with the same button')
        self.hole_button.clicked.connect(self._toggle_hole)
        buttons.addWidget(self.hole_button)
        self.reopen_button=QPushButton('Unmark Valid Error')
        self.reopen_button.clicked.connect(lambda: self._toggle_hole(valid=False))
        buttons.addWidget(self.reopen_button)
        select_all=QPushButton('Select All');select_all.clicked.connect(self.table.selectAll)
        buttons.addWidget(select_all)
        for title,action in [('Zoom / Flash',self._selection_changed),('Fix / Edit',self._fix),
                             ('Export Errors',workspace.export_errors),('Close',self.close)]:
            button=QPushButton(title);button.clicked.connect(action);(buttons if title=="Zoom / Flash" else second).addWidget(button)
        export_valid=QPushButton('Export Valid Errors')
        export_valid.clicked.connect(lambda:workspace.export_review_records('valid'))
        second.addWidget(export_valid)
        root.addLayout(buttons);root.addLayout(second)
        collapse=QPushButton('Collapse / Expand');collapse.setCheckable(True)
        compact=QWidget();layout=QVBoxLayout(compact);layout.setContentsMargins(2,2,2,2)
        layout.addWidget(collapse);layout.addWidget(body,1)
        collapse.toggled.connect(lambda checked:body.setVisible(not checked))
        self.setWidget(compact)
        self.w.p.iface.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea,self)
        saved=self.w.p.config.value('ETT_v211/error_inspector_size',None)
        if saved is not None:
            try:
                if isinstance(saved,QSize) and saved.isValid():self.resize(saved)
            except (RuntimeError,TypeError):pass
        self._populate()

    def set_filter(self,rule=None):
        self.filter.setCurrentIndex(max(0,self.filter.findData(rule)))

    def _populate(self,*args):
        selected=self.filter.currentData()
        status=self.review_filter.currentData()
        self.rows=[e for e in self.w.results if (selected is None or e['kind']==selected)
                   and (status=='all' or bool(e.get('accepted'))==(status=='valid'))]
        self.table.blockSignals(True)
        self.table.setSortingEnabled(False)
        self.table.clearSelection()
        self.table.setRowCount(len(self.rows))
        for i,e in enumerate(self.rows):
            desc=('✓ ACCEPTED VALID · ' if e.get('accepted') else '')+e['description']
            values=[LABELS.get(e['kind'],e['kind']),
                    ','.join('{}:{}'.format(k[:6],fid) for k,fid in e['ids']) or '—',
                    desc,'Map' if e['geometry'] is not None else 'No geometry']
            for j,value in enumerate(values):
                cell=QTableWidgetItem(str(value));cell.setToolTip(str(value))
                if j==0:cell.setData(Qt.ItemDataRole.UserRole,i);cell.setForeground(QColor(COLORS.get(e['kind'],'#dc2626')))
                self.table.setItem(i,j,cell)
        self.table.setSortingEnabled(True)
        self.table.blockSignals(False)
        self._update_hole_button()

    def selected_issues(self):
        result=[]
        for row in self.table.selectionModel().selectedRows():
            item=self.table.item(row.row(),0)
            if item is not None:result.append(self.rows[item.data(Qt.ItemDataRole.UserRole)])
        return result

    def selected_issue(self):
        issues=self.selected_issues()
        return issues[0] if len(issues)==1 else None

    def _update_hole_button(self):
        issues=self.selected_issues()
        self.hole_button.setEnabled(any(not i.get('accepted') for i in issues))
        self.reopen_button.setEnabled(any(i.get('accepted') for i in issues))

    def _selection_changed(self,*args):
        self._update_hole_button()
        issue=self.selected_issue()
        if issue:self.w.focus_issue(issue)

    def _toggle_hole(self,*args,valid=True):
        issues=[i for i in self.selected_issues() if bool(i.get('accepted'))!=valid]
        if not issues:return
        if valid:
            choice=QMessageBox.question(self,'Mark as Valid Error',
                'Accept {} selected topology error(s) as intentional exceptions?\nNo source geometry will be changed.'.format(len(issues)),
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
            if choice!=QMessageBox.StandardButton.Yes:return
        self.w.set_errors_valid(issues,valid)

    def _fix(self,*args):
        issues=self.selected_issues()
        if len(issues)>1 and all(i['kind']=='multipart' and not i.get('accepted') for i in issues):
            self.w.convert_multipart(issues);return
        issue=self.selected_issue()
        if issue and issue.get('accepted'):
            self.w.p.toast('Unmark Valid Error before repairing this accepted error')
        elif issue:self.w.repair_issue(issue)

    def closeEvent(self,event):
        try:self.w.p.config.setValue('ETT_v211/error_inspector_size',self.size())
        except Exception as exc:
            logging.getLogger(__name__).warning("topology operation at original line 1548 failed: %s", exc)
        self.w.clear_vertex_markers()
        if self.w.inspector is self:self.w.inspector=None
        try:self.w.p.iface.removeDockWidget(self)
        except (RuntimeError,ReferenceError):pass
        self.deleteLater()
        super().closeEvent(event)
