"""Edit Tracking Tools v2.1.2 integrated topology QGIS 3.40+/QGIS4 test plugin.

Portable production fields are synchronized from verified SQLite history.
The read-only overlay previews unsaved changes without modifying the undo stack.
"""
import json
import csv
import datetime as dt
import os
import shutil
import traceback
import uuid
import glob
import hashlib
from pathlib import Path
from collections import defaultdict

import logging
from qgis.PyQt.QtCore import Qt,QDateTime,QSettings,QTimer,QMetaType,QSize,QCoreApplication,QProcess
from qgis.PyQt.QtGui import QAction,QIcon,QKeySequence,QColor
from qgis.PyQt.QtWidgets import (QDockWidget,QWidget,QVBoxLayout,QHBoxLayout,QGridLayout,
    QLabel,QPushButton,QToolButton,QComboBox,QDateTimeEdit,QFileDialog,
    QMessageBox,QInputDialog,QColorDialog,QDialog,QFormLayout,QCheckBox,QGraphicsDropShadowEffect,QProgressDialog,QTabWidget,QSizePolicy)
from qgis.core import (QgsApplication,QgsCoordinateReferenceSystem,QgsCoordinateTransform,
    QgsProject,QgsVectorLayer,QgsField,QgsFeature,QgsGeometry,QgsDistanceArea,
    QgsWkbTypes,QgsFillSymbol,QgsLineSymbol,QgsMarkerSymbol,QgsFeatureRequest,
    QgsRendererCategory,QgsCategorizedSymbolRenderer,QgsMessageLog,Qgis)
from qgis.gui import QgsMapToolEmitPoint
try:
    from qgis.PyQt import sip
except ImportError:
    sip = None
from .store import Store,sig,now_utc,fingerprint
from .production_fields import STATUS,STAMP,RESERVED,desired_rows
from .live_tracking import project,active_transfers
from .migrate import import_beta3
from .null_geometry import NullGeometryIndex, is_null_geometry, status_for_count
from .topology import TopologyWorkspace
from .geometry_safety import validate_for_layer, nonfinite_vertices
from .deletions import DeletedInspector
from .transfer import export_package, import_package, inspect_package, default_zip, sha256, schema_digest


class EditTrackingTools:
    def __init__(self,iface):
        self.iface=iface;self.canvas=iface.mapCanvas();self.config=QSettings()
        self.db=None;self.layer=None;self.dataset=None;self.overlay=None
        self.layer_id=None;self.overlay_layer_id=None
        self._tearing_down=False;self._shutting_down=False;self._unloaded=False
        self._project_connected=False;self._quit_connected=False;self._removing_overlay=False
        self.pending={};self.added=set();self.deleted=set();self.connections=[]
        self.deletion_cache={};self.transient_deleted={};self.recent_deleted=set();self.undo_index=0
        self.command_changed=set();self.merge_commands={};self.live_projection=None;self.merge_signatures={};self.transient_commands={};self.edit_session_stack=None
        self.overlay_ids={};self.overlay_geometry={};self.overlay_colors={};self.pending_hash={};self.precommit_survivors={}
        self.live_dirty=set();self._import_prompt_shown=False
        self.live_timer=QTimer();self.live_timer.setSingleShot(True)
        self.live_timer.timeout.connect(self.flush_live)
        self.commit_timer=QTimer();self.commit_timer.setSingleShot(True)
        self.commit_timer.timeout.connect(self.confirm_save)
        self.earth_tool=None;self.previous_tool=None;self.actions={};self.last_report=[]
        self._last_summary=None
        self.topology=None;self.deleted_dialog=None
        self.manual_topology_maintenance_layer_id=None
        self._last_saved_deleted_count=None
        self.null_index=NullGeometryIndex()
        self._null_dirty=set()
        self._null_full_scan=True
        self.null_timer=QTimer()
        self.null_timer.setSingleShot(True)
        self.null_timer.timeout.connect(self.refresh_null_count)
        self.quality_counts={'fix':None,'duplicate':None}
        self.quality_layer_id=None
        self._duplicate_groups=None
        self._invalid_fids=None
        self.maintenance_pending=None

    def icon(self,filename):
        return QIcon(os.path.join(os.path.dirname(__file__),'icons',filename+'.png'))

    def initGui(self):
        self.toolbar=self.iface.addToolBar('Edit Tracking Tools v2.2.1')
        self.toolbar.setObjectName('EditTrackingToolsMainToolbar')
        for key,title,icon,handler,shortcut in [
            ('dashboard','Edit Tracking Tools Dashboard','plugin_logo',self.open_dashboard,''),
            ('review','Mark as Reviewed','mark_reviewed',self.mark_review,'Ctrl+Alt+R'),
            ('unreview','Unmark Review','unmark_review',self.unmark_review,'Ctrl+Alt+U'),
            ('reset','Mark as Not Processed','mark_not_processed',self.reset_status,'Ctrl+Alt+N'),
            ('earth','Click to Google Earth Pro','google_earth_pro',self.earth_click,'Ctrl+Alt+E')]:
            action=QAction(self.icon(icon),title,self.iface.mainWindow())
            action.setObjectName('ETT_'+key)
            action.setToolTip(title);action.setStatusTip(title)
            action.triggered.connect(handler)
            if shortcut:
                # QGIS supports user-editable shortcuts via its main-window registry.
                try:
                    accepted=self.iface.registerMainWindowAction(action,shortcut)
                    if accepted is False:action.setShortcut(QKeySequence(shortcut))
                except Exception:action.setShortcut(QKeySequence(shortcut))
            self.actions[key]=action
            self.toolbar.addAction(action)
            self.iface.addPluginToVectorMenu('Edit Tracking Tools',action)
        # Remove view-only remnants previously serialized with a QGIS project.
        # SQLite, not the memory layer, is the source of truth.
        for old in list(QgsProject.instance().mapLayers().values()):
            try:
                if isinstance(old,QgsVectorLayer) and old.isValid() and old.customProperty('ett_overlay',False) and old.name().startswith('ETT'):
                    QgsProject.instance().removeMapLayer(old.id())
            except (RuntimeError,ReferenceError):pass
        self.create_dock()
        project=QgsProject.instance()
        project.layersAdded.connect(self.layers_changed)
        project.layersRemoved.connect(self.layers_changed)
        project.layersWillBeRemoved.connect(self.layers_will_be_removed)
        self._project_connected=True
        app=QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.on_qgis_quit)
            self._quit_connected=True
        self.dock.show()

    def _alive(self,obj):
        """Check the SIP C++ backing before calling Qt/QGIS object methods.

        This avoids RuntimeError: wrapped C/C++ QgsVectorLayer has been deleted.
        """
        if obj is None:return False
        try:
            if sip is not None and sip.isdeleted(obj):return False
            return True
        except (RuntimeError,ReferenceError):return False

    def _log_error(self,context,exc):
        # Logging must itself be safe during QGIS process teardown.
        try:
            if not self._shutting_down:
                QgsMessageLog.logMessage('{}: {}'.format(context,exc),'Edit Tracking Tools',Qgis.MessageLevel.Warning)
        except Exception as exc:
            logging.getLogger(__name__).warning("plugin operation at original line 137 failed: %s", exc)

    def _disconnect_project_signals(self):
        if not self._project_connected:return
        self._project_connected=False
        try:
            project=QgsProject.instance()
            for signal,handler in ((project.layersAdded,self.layers_changed),
                                   (project.layersRemoved,self.layers_changed),
                                   (project.layersWillBeRemoved,self.layers_will_be_removed)):
                try:signal.disconnect(handler)
                except (RuntimeError,TypeError,ReferenceError):pass
        except (RuntimeError,ReferenceError) as exc:self._log_error('Project disconnect',exc)

    def on_qgis_quit(self):
        """App shutdown: never open modal dialogs or use already-deleted layers.

        Saved edits are durable after SQLite commit; unfinished QGIS edit-buffer
        changes are not a saved history and cannot safely be force-committed here.
        """
        if self._shutting_down:return
        self._shutting_down=True
        # A successfully committed QGIS edit may be waiting for the 50ms
        # reconciliation timer. Try to flush while provider layers still exist.
        if self.commit_timer.isActive() and self._alive(self.layer):
            self.commit_timer.stop()
            try:self.confirm_save()
            except (RuntimeError,ReferenceError) as exc:self._log_error('Final saved edit reconciliation',exc)
        self.null_timer.stop()
        if self.topology is not None:
            try:self.topology.cleanup()
            except Exception as exc:self._log_error('Topology shutdown',exc)
        self._stop_core(remove_visual=False,show_status=False)
        self._disconnect_project_signals()
        if self.db is not None:
            try:self.db.db.commit();self.db.close()
            except Exception as exc:self._log_error('SQLite close',exc)
            self.db=None

    def unload(self):
        """Idempotent teardown; also works if QGIS already deleted map layers."""
        if self._unloaded:return
        if getattr(self,"backup_controller",None):self.backup_controller.close()
        self._unloaded=True
        try:
            self.null_timer.stop()
            if getattr(self,"comparison",None):self.comparison.clear();self.comparison.close()
            if self.topology is not None:
                try:self.topology.cleanup()
                except Exception as exc:self._log_error('Topology unload',exc)
            # Never prompt to save/discard QGIS edits during plugin manager unload.
            self._stop_core(remove_visual=not self._shutting_down,show_status=False)
        except Exception as exc:self._log_error('Stop on unload',exc)
        self._disconnect_project_signals()
        if self.deleted_dialog is not None and self._alive(self.deleted_dialog):
            try:self.deleted_dialog.close()
            except (RuntimeError,ReferenceError):pass
        self.deleted_dialog=None
        if self._quit_connected:
            self._quit_connected=False
            try:
                app=QCoreApplication.instance()
                if app is not None:app.aboutToQuit.disconnect(self.on_qgis_quit)
            except (RuntimeError,TypeError,ReferenceError):pass
        if self._alive(self.earth_tool) and self._alive(self.canvas):
            try:
                if self.canvas.mapTool()==self.earth_tool:self.canvas.unsetMapTool(self.earth_tool)
            except (RuntimeError,ReferenceError) as exc:self._log_error('Earth tool cleanup',exc)
        self.earth_tool=None;self.previous_tool=None
        for action in tuple(self.actions.values()):
            if not self._alive(action):continue
            try:self.iface.unregisterMainWindowAction(action)
            except Exception as exc:self._log_error('Shortcut cleanup',exc)
            try:self.iface.removePluginVectorMenu('Edit Tracking Tools',action)
            except Exception as exc:self._log_error('Menu cleanup',exc)
        self.actions.clear()
        if self._alive(getattr(self,'dock',None)):
            try:self.iface.removeDockWidget(self.dock);self.dock.deleteLater()
            except (RuntimeError,ReferenceError) as exc:self._log_error('Dock cleanup',exc)
        self.dock=None;self.topology=None
        if self._alive(getattr(self,'toolbar',None)):
            try:self.toolbar.deleteLater()
            except (RuntimeError,ReferenceError) as exc:self._log_error('Toolbar cleanup',exc)
        self.toolbar=None
        if self.db is not None:
            try:self.db.db.commit();self.db.close()
            except Exception as exc:self._log_error('SQLite close',exc)
            self.db=None

    def store(self):
        if self.db is None:
            default=os.path.join(QgsApplication.qgisSettingsDirPath(),'edit_tracking_v203','tracking.sqlite')
            location=self.config.value('ETT_v203/database',default,type=str)
            self.db=Store(location)
            # Offer one-time import of Beta 3 records. Import uses a different
            # destination and never writes to or deletes the old SQLite file.
            old=os.path.join(QgsApplication.qgisSettingsDirPath(),'edit_tracking_v2','tracking.sqlite')
            if not self._import_prompt_shown and not self.db.all_datasets() and os.path.isfile(old):
                self._import_prompt_shown=True
                choice=QMessageBox.question(self.iface.mainWindow(),'Import previous tracking history?',
                    'An earlier Beta SQLite history was detected. Import its saved datasets, reviews and events into the new database?\n'
                    'Original database is NOT modified.\nYES: import; NO: start with empty Beta v2.0.3 history.',
                    QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
                if choice==QMessageBox.StandardButton.Yes:
                    try:import_beta3(self.db,old)
                    except Exception as exc:self.error('Previous history import unavailable: '+str(exc))
        return self.db

    def toast(self,text):
        if self._shutting_down or not self._alive(getattr(self,'message',None)):return
        try:
            self.message.setText(text)
            self.message.setToolTip(text)
        except (RuntimeError,ReferenceError):pass

    def update_tracking_indicator(self,active):
        """Green glowing LED and bold ACTIVE, or red glowing LED and STOPPED."""
        if self._shutting_down or not self._alive(getattr(self,'state_led',None)):return
        if hasattr(self,'production_panel'):
            self.production_panel.setVisible(active)
            self.production_panel.setEnabled(active)
            self.inactive_hint.setVisible(not active)
            self.start_btn.setEnabled(not active and self.chosen_layer() is not None)
            self.stop_btn.setEnabled(active)
            self.layer_combo.setEnabled(not active)
            for key in ('review','unreview','reset'):
                self.actions[key].setEnabled(active)
        bright='#16b96d' if active else '#ef4444'
        dark='#087943' if active else '#bb2424'
        text='ACTIVE' if active else 'STOPPED'
        try:
            self.state_led.setStyleSheet('background:{};border:1px solid {};border-radius:7px;'.format(bright,dark))
            self.state_glow.setColor(QColor(bright))
            self.state_text.setText(text)
            self.state_text.setStyleSheet('color:{};font-size:13px;font-weight:900;'.format(dark))
            self.state_text.setToolTip('Live tracking is {}'.format(text.lower()))
        except (RuntimeError,ReferenceError):pass

    def error(self,text):
        QMessageBox.warning(self.iface.mainWindow(),'Edit Tracking Tools',text)
        self.toast(text)

    def label_card(self,name,color):
        container=QWidget()
        container.setStyleSheet('QWidget {background:%s;border-radius:5px;}'%color)
        lay=QVBoxLayout(container);lay.setContentsMargins(5,3,4,3);lay.setSpacing(0)
        title=QLabel(name);title.setStyleSheet('font-size:9px;font-weight:600;color:#34445a;')
        count=QLabel('–');count.setStyleSheet('font-size:17px;font-weight:bold;color:#132946;')
        lay.addWidget(title);lay.addWidget(count)
        container.setFixedHeight(44)
        return container,count

    def toolbutton(self,action):
        button=QToolButton();button.setDefaultAction(action)
        button.setIconSize(QSize(25,25));button.setFixedSize(35,34)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        return button

    def create_dock(self):
        self.dock=QDockWidget('Edit Tracking Tools 2.2.1',self.iface.mainWindow())
        self.dock.setObjectName('EditTrackingToolsCompactDock')
        # No QScrollArea: the essential controls fit within a ~550px-high dock.
        self.dock.setMinimumWidth(302)
        body=QWidget();root=QVBoxLayout(body)
        root.setContentsMargins(5,5,5,5);root.setSpacing(3)
        body.setStyleSheet('''
        QWidget {font-family:Segoe UI,Arial;font-size:11px;}
        QComboBox,QDateTimeEdit {min-height:22px;border:1px solid #b8cad9;border-radius:4px;padding:2px;background:white;color:#182e47;}
        QPushButton {padding:3px 7px;border:1px solid #adbfce;border-radius:5px;background:#f0f5fa;color:#213c5b;}
        QPushButton:hover {background:#dcecfb;}
        QToolButton {background:#f2f6fc;border:1px solid #cad8e4;border-radius:5px;}
        QToolButton:hover {background:#d6e8f9;}
        ''')
        heading=QHBoxLayout();title=QLabel('◈ EDIT TRACKING  <small>v2.2.1</small>')
        title.setStyleSheet('color:#135c88;font-size:13px;font-weight:800;')
        heading.addWidget(title);heading.addStretch()
        settings_btn=QToolButton();settings_btn.setText('⚙');settings_btn.setToolTip('Settings / Colors / Backup')
        settings_btn.setFixedSize(28,28);settings_btn.clicked.connect(self.options_dialog)
        heading.addWidget(settings_btn)
        root.addLayout(heading)
        row=QHBoxLayout();self.layer_combo=QComboBox();self.layer_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon);self.layer_combo.setMinimumContentsLength(8);self.layer_combo.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed);self.layer_combo.setToolTip('Select tracked layer / tile')
        self.layer_combo.currentIndexChanged.connect(self.layer_selected)
        row.addWidget(self.layer_combo,1)
        self.start_btn=QPushButton('▶ Start')
        self.start_btn.setToolTip('Start or resume tracking the selected layer')
        self.start_btn.clicked.connect(self.start)
        row.addWidget(self.start_btn)
        self.stop_btn=QToolButton();self.stop_btn.setText('■')
        self.stop_btn.setToolTip('Stop Tracking (QGIS edits are not saved or discarded)')
        self.stop_btn.setFixedSize(29,27);self.stop_btn.clicked.connect(self.stop)
        row.addWidget(self.stop_btn);root.addLayout(row)
        # A single compact status row with two distinct, bold visual states.
        # LED glow stays readable on light/dark QGIS themes, no additional
        # vertical group box and no scroll area.
        status_row=QHBoxLayout();status_row.setSpacing(6)
        self.state_led=QLabel('')
        self.state_led.setFixedSize(14,14)
        glow=QGraphicsDropShadowEffect(self.state_led)
        glow.setBlurRadius(13);glow.setOffset(0,0)
        self.state_led.setGraphicsEffect(glow)
        self.state_glow=glow
        status_row.addWidget(self.state_led)
        self.state_text=QLabel('STOPPED')
        self.state_text.setStyleSheet('font-weight:900;font-size:13px;')
        status_row.addWidget(self.state_text)
        self.message=QLabel('')
        self.message.setFixedHeight(22)
        self.message.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.message.setStyleSheet('font-size:9px;color:#55738a;')
        status_row.addWidget(self.message,1)
        root.addLayout(status_row)
        self.update_tracking_indicator(False)
        self.production_panel=QWidget();production=QVBoxLayout(self.production_panel)
        production.setContentsMargins(0,0,0,0);production.setSpacing(3)
        self.cardgrid=QGridLayout();self.cardgrid.setSpacing(3)
        cards=[('Original Raw','original','#e7eefe'),('Current Features','current','#e0f3fd'),
               ('Not Processed','remaining','#ffeae7'),('Total Processed','processed','#d9f6ed')]
        self.counts={}
        for i,(name,key,color) in enumerate(cards):
            widget,counter=self.label_card(name,color)
            self.cardgrid.addWidget(widget,i//2,i%2)
            self.counts[key]=counter
        production.addLayout(self.cardgrid)
        self.progress=QLabel('0% processed')
        self.progress.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.progress.setFixedHeight(18)
        self.progress.setStyleSheet('background:#dcf4ef;color:#0a725a;font-weight:700;border-radius:4px;')
        production.addWidget(self.progress)
        deleted_row=QHBoxLayout();deleted_row.setSpacing(5)
        deleted_label=QLabel('Deleted Features:');deleted_label.setStyleSheet('font-size:10px;color:#4b5563;font-weight:700;')
        deleted_row.addWidget(deleted_label)
        self.deleted_badge=QLabel('—');self.deleted_badge.setFixedWidth(32)
        self.deleted_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        deleted_row.addWidget(self.deleted_badge)
        self.deleted_show=QPushButton('Show Deleted')
        self.deleted_show.setToolTip('Show unresolved deleted features and last known locations')
        self.deleted_show.clicked.connect(self.show_deleted)
        deleted_row.addStretch();deleted_row.addWidget(self.deleted_show)
        production.addLayout(deleted_row)
        self._paint_deleted(None)
        # Production-only toolbar; all geometry-quality icons are in Topology.
        icon_grid=QGridLayout();icon_grid.setHorizontalSpacing(4);icon_grid.setVerticalSpacing(0)
        self.quality_badges={}
        keys=('review','unreview','reset','earth')
        for col,key in enumerate(keys):
            button=self.toolbutton(self.actions[key])
            icon_grid.addWidget(button,0,col)

        production.addLayout(icon_grid)
        productivity=QHBoxLayout();self.metric=QComboBox();self.metric.setToolTip('Feature count, polygon area or line length')
        self.metric.currentIndexChanged.connect(self.measure)
        productivity.addWidget(QLabel('Measure:'));productivity.addWidget(self.metric,1)
        production.addLayout(productivity)
        self.measure_info=QLabel('Current: —  |  Processed: —  |  Remaining: —')
        self.measure_info.setFixedHeight(26);self.measure_info.setWordWrap(True)
        self.measure_info.setStyleSheet('font-size:10px;color:#244d79;')
        production.addWidget(self.measure_info)
        filter_title=QLabel('DATE & TIME FILTER');filter_title.setStyleSheet('color:#37678e;font-weight:700;font-size:10px;')
        production.addWidget(filter_title)
        self.start_at=QDateTimeEdit(QDateTime.currentDateTime().addDays(-1))
        self.end_at=QDateTimeEdit(QDateTime.currentDateTime())
        for input_ in (self.start_at,self.end_at):
            input_.setDisplayFormat('dd-MM-yy HH:mm:ss')
            input_.setCalendarPopup(True)
        for prefix,input_ in [('From',self.start_at),('To',self.end_at)]:
            r=QHBoxLayout();lbl=QLabel(prefix);lbl.setFixedWidth(28)
            r.addWidget(lbl);r.addWidget(input_,1)
            production.addLayout(r)
        fr=QHBoxLayout();self.filter_btn=QPushButton('⌕ Apply Filter')
        self.filter_btn.clicked.connect(self.apply_filter)
        csvbtn=QPushButton('⇩ CSV');csvbtn.clicked.connect(self.export_csv)
        fr.addWidget(self.filter_btn,1);fr.addWidget(csvbtn)
        production.addLayout(fr)
        self.filtered=QLabel('Total Filtered: —')
        self.filtered.setFixedHeight(24)
        self.filtered.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.filtered.setStyleSheet('color:#0c7060;background:#e3f8ef;font-weight:750;font-size:12px;border-radius:4px;')
        production.addWidget(self.filtered)
        # Footer settings without expanding layout; detail popup keeps dock compact.
        footer=QHBoxLayout();footer.setSpacing(5)
        # Direction and explicit text remain visible, unlike QC icon hover labels.
        export_btn=QPushButton('⇧ Export ZIP')
        export_btn.setToolTip('Export Tracking Data ZIP (history only; no GIS file)')
        export_btn.clicked.connect(self.export_tracking_data)
        import_btn=QPushButton('⇩ Import ZIP')
        import_btn.setToolTip('Import Tracking Data ZIP / previous shift')
        import_btn.clicked.connect(self.import_tracking_data)
        footer.addWidget(export_btn,1);footer.addWidget(import_btn,1)
        production.addLayout(footer)
        root.addWidget(self.production_panel)
        self.inactive_hint=QLabel("Start or Resume tracking to view production statistics.")
        self.inactive_hint.setWordWrap(True);root.addWidget(self.inactive_hint)
        backup_btn=QPushButton("Automatic Backup…");backup_btn.clicked.connect(self.backup_settings);root.addWidget(backup_btn)
        # Restore the original visible footer color picker, with one compact row.
        # Settings still exposes the same dialog. The status overlay is view-only.
        color_row=QHBoxLayout();color_row.setSpacing(5)
        color_caption=QLabel('Outline symbology')
        color_caption.setStyleSheet('font-size:10px;color:#46637b;')
        color_row.addWidget(color_caption,1)
        colors_btn=QPushButton('🎨 Colors…')
        colors_btn.setToolTip('Customize Edited, Not Processed and Reviewed outline colors')
        colors_btn.setFixedHeight(23)
        colors_btn.clicked.connect(self.choose_colors)
        color_row.addWidget(colors_btn)
        production.addLayout(color_row)
        root.addStretch(0)
        # Native QGIS-style bottom tabs (like Browser / Layers).
        self.tabs=QTabWidget()
        self.tabs.setTabPosition(getattr(QTabWidget,'South',None) or QTabWidget.TabPosition.South)
        self.tabs.setDocumentMode(False)
        self.tabs.addTab(body,'Dashboard')
        self.topology=TopologyWorkspace(self)
        self.tabs.addTab(self.topology.widget,'Topology')
        from .comparison import Comparison
        self.comparison=None
        compare_btn=QPushButton('Feature Comparison…')
        def open_comparison():
            if self.comparison is None:self.comparison=Comparison(self)
            self.comparison.refresh_layers()
            self.comparison.show();self.comparison.raise_()
        self.topology.widget.layout().insertWidget(self.topology.widget.layout().count()-1,compare_btn)
        compare_btn.clicked.connect(open_comparison)
        self.dock.setWidget(self.tabs)
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea,self.dock)
        self.update_tracking_indicator(False)
        self.layers_changed()
        from .backup import BackupController
        if not getattr(self,"backup_controller",None):self.backup_controller=BackupController(self)
        self.backup_controller.select_layer(self.chosen_layer())
        # Request a compact initial width, without locking manual resizing.
        QTimer.singleShot(0,self._compact_dock_width)

    def _compact_dock_width(self):
        if self.dock is not None and not self.dock.isFloating():
            self.iface.mainWindow().resizeDocks([self.dock],[340],Qt.Orientation.Horizontal)

    def open_dashboard(self):
        self.dock.show();self.dock.raise_();self.tabs.setCurrentIndex(0)

    def _paint_null_count(self,count):
        """0 = bold GREEN; >0 = bold RED; unknown/no selected layer = gray."""
        if not self._alive(getattr(self,'null_badge',None)):return
        value,state=status_for_count(count)
        palette={'green':('#075a31','#d9fae6','#65c990'),
                 'red':('#ad1f2d','#ffe7e7','#f49aa0'),
                 'unknown':('#5d7087','#e9edf3','#c6d2df')}
        foreground,background,border=palette[state]
        try:
            self.null_badge.setFixedWidth(32)
            self.null_badge.setText(value)
            self.null_badge.setStyleSheet('color:{};background:{};border:1px solid {};'
                'font-size:12px;font-weight:900;border-radius:5px;'.format(foreground,background,border))
            self.null_badge.setToolTip('{} NULL/empty geometries in the selected layer'.format(value))
            if self._alive(getattr(self,'null_action_button',None)):
                self.null_action_button.setToolTip('Remove NULL Geometry — {} null/empty feature(s)'.format(value))
        except (RuntimeError,ReferenceError):pass

    def schedule_null_count(self,full=False,fid=None):
        """Debounce UI updates; use changed FIDs rather than re-reading 50k features.

        Full geometry-only scan happens when layer changes, after commit/rollback,
        or after a bulk NULL removal (FIDs may be reassigned by data providers).
        """
        if self._shutting_down or self._tearing_down or self._unloaded:return
        if full:self._null_full_scan=True
        if fid is not None:self._null_dirty.add(str(fid))
        try:self.null_timer.start(220 if fid is not None else 45)
        except (RuntimeError,ReferenceError):pass

    def refresh_null_count(self):
        """Count missing *and empty* geometries in current selected vector layer.

        Never modify source data. A zero is green; a positive count is red.
        """
        if self._shutting_down or self._tearing_down or self._unloaded:return
        try:
            layer=self.chosen_layer()
            if not self._alive(layer) or not layer.isValid():
                self.null_index.clear();self._null_dirty.clear()
                self._null_full_scan=True
                self._paint_null_count(None);return
            key=layer.id()
            if self._null_full_scan or not self.null_index.ready or self.null_index.layer_id!=key:
                # Geometry is needed; avoid fetching all attribute values.
                request=QgsFeatureRequest().setSubsetOfAttributes([])
                count=self.null_index.rebuild(key,layer.getFeatures(request))
                self._null_full_scan=False
                self._null_dirty.clear()
            else:
                for feature_id in tuple(self._null_dirty):
                    try:
                        feature=layer.getFeature(int(feature_id))
                        self.null_index.update(feature_id,feature)
                    except (TypeError,ValueError):
                        self._null_full_scan=True
                        break
                self._null_dirty.clear()
                if self._null_full_scan:
                    request=QgsFeatureRequest().setSubsetOfAttributes([])
                    self.null_index.rebuild(key,layer.getFeatures(request))
                    self._null_full_scan=False
                count=self.null_index.count
            self._paint_null_count(count)
        except (RuntimeError,ReferenceError) as exc:
            # The selected source layer may have been unloaded in the meantime.
            self.null_index.clear();self._null_full_scan=True
            self._paint_null_count(None)
            self._log_error('NULL counter layer removed',exc)
        except Exception as exc:
            self._paint_null_count(None)
            self._log_error('NULL counter update failed',exc)


    def layers_changed(self,*args):
        if self.topology is not None:
            try:self.topology.refresh_layers()
            except (RuntimeError,ReferenceError) as exc:self._log_error('Topology layer selection refresh',exc)
        if self._shutting_down or self._unloaded or not self._alive(getattr(self,'layer_combo',None)):return
        if self._shutting_down or self._tearing_down or self._unloaded:return
        if self.layer_id and not QgsProject.instance().mapLayer(self.layer_id):
            self._stop_core(remove_visual=False)
        selected=self.layer_combo.currentData()
        self.layer_combo.blockSignals(True);self.layer_combo.clear()
        self.layer_combo.addItem("No Layer Selected",None)
        for layer in QgsProject.instance().mapLayers().values():
            if isinstance(layer,QgsVectorLayer) and layer.isValid() and not layer.customProperty('ett_overlay',False) and not layer.customProperty('ett_error_overlay',False):
                self.layer_combo.addItem(layer.name(),layer.id())
        i=self.layer_combo.findData(selected)
        if i>=0:self.layer_combo.setCurrentIndex(i)
        self.layer_combo.blockSignals(False)
        self.layer_selected()

    def qc_layer(self):
        # Quality checks in Topology are independent of Dashboard tracking.
        if self.topology is not None and getattr(self,'tabs',None) is not None:
            try:
                if self.tabs.currentIndex()==1:return self.topology.target_layer()
            except (RuntimeError,ReferenceError):pass
        return self.chosen_layer()

    def chosen_layer(self):
        ident=self.layer_combo.currentData()
        return QgsProject.instance().mapLayer(ident) if ident else None

    def layer_selected(self,*args):
        current=self.chosen_layer()
        self._reset_quality_counts()
        self.metric.blockSignals(True)
        self.metric.clear()
        self.metric.addItem('Feature count','count')
        if current and current.geometryType()==Qgis.GeometryType.Polygon:
            for label,unit in [('Area (m²)','area_m2'),('Area (ha)','area_ha'),('Area (km²)','area_km2')]:self.metric.addItem(label,unit)
        elif current and current.geometryType()==Qgis.GeometryType.Line:
            self.metric.addItem('Length (m)','length_m');self.metric.addItem('Length (km)','length_km')
        self.metric.blockSignals(False)
        if self.layer is current and self.dataset:
            self.refresh_counts()
        else:
            source=self.key(current) if current else None
            match=self.store().find(source) if source else None
            self.toast('Previously tracked — click Start to resume' if match else 'New layer — click Start to register')
            if match:self.refresh_counts(match)
            else:self.clear_counts()

    def key(self,layer):
        return layer.providerType()+'::'+layer.source()

    def features(self,layer):
        result=[]
        for f in layer.getFeatures():
            geom=f.geometry();data=bytes(geom.asWkb()) if geom and not geom.isNull() else b''
            attrs={}
            for field,value in zip(layer.fields(),f.attributes()):
                if field.name().lower() in ('fid','ogc_fid') or field.name().lower() in RESERVED:continue
                if hasattr(value,'toString'):value=value.toString()
                elif not isinstance(value,(str,int,float,bool,type(None))):value=str(value)
                attrs[field.name()]=value
            result.append((str(f.id()),data,attrs))
        return result

    def start(self):
        chosen=self.chosen_layer()
        if not chosen or not chosen.isValid():self.error('Select a valid vector layer');return
        if chosen.isEditable():
            self.error('Save or roll back unsaved edits before starting tracking');return
        if self.stop() is False:return
        store=self.store();source=self.key(chosen)
        existing=store.find(source)
        current=self.features(chosen)
        if not existing:
            matches=store.exact_matches(current,str(int(chosen.geometryType())),chosen.crs().authid())
            if len(matches)==1:
                a=QMessageBox.question(self.iface.mainWindow(),'Existing tracking data',
                    'This layer exactly matches a previously tracked dataset. Resume its tracking?')
                if a==QMessageBox.StandardButton.Yes:
                    store.relink_exact(matches[0],source,current)
                    existing=matches[0]
            if not existing:
                if any(f.name().lower() in RESERVED for f in chosen.fields()):
                    self.error('Existing production fields without matching SQLite history. Import matching history first; existing values will not be reset.');return
                a=QMessageBox.question(self.iface.mainWindow(),'Create tracking baseline',
                    'Save {} features as the initial raw baseline? Production fields ET_STATUS and ET_STAMP will be added after confirmation.'.format(len(current)))
                if a!=QMessageBox.StandardButton.Yes:return
                existing=store.register(chosen.name(),source,str(int(chosen.geometryType())),chosen.crs().authid(),current)
        else:
            # External changes have no verified edit-buffer mapping. Fail closed.
            saved=store.snapshots(existing)
            if fingerprint([(key,bytes(r['geom'] or b''),r['attrs']) for key,r in saved.items()])!=fingerprint(current):
                self.error('Current GIS content differs from saved tracking history. Automatic reconciliation is blocked; back up and verify the layer before resuming.')
                return
            elif any(k not in saved or sig(g,a)[:2]!=(saved[k]['gh'],saved[k]['ah']) for k,g,a in current):
                try:store.relink_exact(existing,source,current)
                except ValueError as exc:self.error(str(exc));return
        self.layer=chosen;self.layer_id=chosen.id();self.dataset=existing
        self.clear_live_tracking();self.pending.clear();self.added.clear();self.deleted.clear();self.deletion_cache.clear();self.transient_deleted.clear();self.recent_deleted.clear()
        self.maintenance_pending=None
        self.manual_topology_maintenance_layer_id=None
        try:self.sync_production_fields(initialize=True)
        except Exception as exc:
            self._stop_core();self.error('Production fields unavailable: '+str(exc));return
        self.connect_signals(chosen)
        self.build_overlay()
        self.iface.setActiveLayer(chosen)
        self.update_tracking_indicator(True)
        self.toast('Monitoring edits — save changes in QGIS')
        self.refresh_counts()

    def connect_signals(self,layer):
        for name,handler in [ ('geometryChanged',self.modified),('attributeValueChanged',self.attribute_modified),
                              ('featureAdded',self.feature_added),('featureDeleted',self.feature_deleted),
                              ('editingStarted',self.tracking_edit_started),('editingStopped',self.production_edit_stopped),('beforeCommitChanges',self.before_commit),('afterCommitChanges',self.after_commit),('afterRollBack',self.after_rollback)]:
            signal=getattr(layer,name)
            signal.connect(handler);self.connections.append((signal,handler))
        try:
            stack=layer.undoStack();self.undo_index=stack.index();self.edit_session_stack=stack
            signal=stack.indexChanged;signal.connect(self.deletion_undo_index_changed)
            self.connections.append((signal,self.deletion_undo_index_changed))
        except Exception as exc:
            logging.getLogger(__name__).warning("plugin operation at original line 674 failed: %s", exc)

    def production_edit_stopped(self):
        if not self.commit_timer.isActive() and self.dataset:self.sync_production_fields_safe()

    def tracking_edit_started(self):
        stack=self.layer.undoStack()
        if stack is self.edit_session_stack:return
        self.edit_session_stack=stack;self.undo_index=stack.index()
        self.merge_commands.clear();self.transient_commands.clear();self.command_changed.clear()
        signal=stack.indexChanged;signal.connect(self.deletion_undo_index_changed)
        self.connections.append((signal,self.deletion_undo_index_changed))

    def clear_live_tracking(self):
        self.command_changed.clear();self.merge_commands.clear();self.transient_commands.clear()
        self.live_projection=None;self.merge_signatures={}
        try:self.undo_index=self.layer.undoStack().index()
        except Exception:self.undo_index=0

    def _stop_core(self,remove_visual=True,show_status=True):
        """Only disconnect; never save/discard source vector edits automatically."""
        if self._tearing_down:return
        self._tearing_down=True
        try:
            self.live_timer.stop();self.commit_timer.stop()
            for signal,handler in self.connections:
                try:signal.disconnect(handler)
                except (RuntimeError,TypeError,ReferenceError):pass
            self.connections.clear();self.edit_session_stack=None
            # Project may have deleted the overlay before calling us.
            try:self.remove_overlay(remove_from_project=remove_visual)
            except (RuntimeError,ReferenceError) as exc:self._log_error('Overlay cleanup',exc)
            if self.deleted_dialog is not None and self._alive(self.deleted_dialog):
                self.deleted_dialog.close()
            self.deleted_dialog=None
            self.layer=None;self.layer_id=None;self.dataset=None
            self.clear_live_tracking();self.pending.clear();self.added.clear();self.deleted.clear();self.deletion_cache.clear();self.transient_deleted.clear();self.recent_deleted.clear()
            self.pending_hash.clear();self.live_dirty.clear();self.precommit_survivors={}
            self.precommit_features=None;self.precommit_context=None;self.precommit_error=None
            self.maintenance_pending=None
            self.manual_topology_maintenance_layer_id=None
            if show_status:
                self.update_tracking_indicator(False)
                self.toast('Tracking stopped — saved SQLite history retained')
        finally:
            self._tearing_down=False

    def stop(self):
        """Explicit Stop button: warn and refuse to silently lose pending edits."""
        if self._shutting_down:return False
        if self._alive(self.layer):
            try:
                if self.layer.isEditable() and self.layer.isModified():
                    QMessageBox.warning(self.iface.mainWindow(),'Unsaved QGIS edits',
                        'The source layer has unsaved changes.\n\n'
                        'Please Save Layer Edits or Roll Back in QGIS before stopping tracking.\n'
                        'Stopping does not save or discard vector edits.')
                    return False
            except (RuntimeError,ReferenceError):pass
        # A save-confirmation timer may be pending when Stop is clicked.
        # Only reconcile if QGIS has actually ended the editing buffer.
        if self.commit_timer.isActive() and self._alive(self.layer):
            self.commit_timer.stop()
            try:self.confirm_save()
            except Exception as exc:self._log_error('Final commit on stop',exc)
        self._stop_core()
        return True

    def layers_will_be_removed(self,layer_ids):
        """Avoid touching source/overlay C++ objects after QGIS deletes them."""
        if self._shutting_down or self._tearing_down or self._unloaded:return
        try:ids=set(layer_ids)
        except Exception:return
        if self.topology is not None:
            try:self.topology.handle_removal(ids)
            except (RuntimeError,ReferenceError) as exc:self._log_error('Topology layer removal',exc)
        if self.null_index.layer_id in ids:
            self.null_timer.stop()
            self.null_index.clear()
            self._paint_null_count(None)
        if getattr(self,"backup_controller",None) and self.backup_controller.layer_id in ids:
            self.backup_controller.select_layer(None)
        if self.layer_id and self.layer_id in ids:
            # Never recursively remove another layer while QGIS is already
            # executing its layersWillBeRemoved signal. Defer its cleanup.
            overlay_id=self.overlay_layer_id
            self._stop_core(remove_visual=False,show_status=True)
            if overlay_id:
                QTimer.singleShot(0,lambda key=overlay_id:self._remove_orphan_overlay(key))
        elif self.overlay_layer_id and self.overlay_layer_id in ids:
            self.overlay=None;self.overlay_layer_id=None
            self.overlay_ids.clear();self.overlay_colors.clear();self.overlay_geometry.clear()

    def _remove_orphan_overlay(self,layer_id):
        if self._shutting_down or self._unloaded:return
        try:
            project=QgsProject.instance()
            if project.mapLayer(layer_id) is not None:
                project.removeMapLayer(layer_id)
        except (RuntimeError,ReferenceError) as exc:self._log_error('Orphan overlay cleanup',exc)

    def cache_deletion_geometry(self,fid):
        try:
            f=self.layer.getFeature(int(fid))
            if not f or not f.isValid():return
            g=f.geometry();wkb=bytes(g.asWkb()) if g and not g.isNull() else b''
            attrs={}
            for field,value in zip(self.layer.fields(),f.attributes()):
                if field.name().lower() in ('fid','ogc_fid') or field.name().lower() in RESERVED:continue
                if hasattr(value,'toString'):value=value.toString()
                elif not isinstance(value,(str,int,float,bool,type(None))):value=str(value)
                attrs[field.name()]=value
            self.deletion_cache[str(fid)]=(wkb,attrs)
        except Exception as exc:
            logging.getLogger(__name__).warning("plugin operation at original line 787 failed: %s", exc)

    def attribute_modified(self,fid,index,*args):
        if self.layer.fields()[index].name().lower() not in RESERVED:self.modified(fid)

    def sync_production_fields(self,initialize=False):
        layer=self.layer
        if layer.isEditable():raise RuntimeError('Exit editing mode before synchronizing production fields')
        provider=layer.dataProvider()
        names=layer.fields().names()
        missing=[name for name in (STATUS,STAMP) if name not in names]
        if missing:
            if not initialize:raise RuntimeError('Tracking fields missing')
            if layer.isEditable():raise RuntimeError('Exit editing mode before initializing tracking fields')
            fields=[QgsField(name,QMetaType.Type.Int) if name==STATUS else QgsField(name,QMetaType.Type.QString,len=19) for name in missing]
            if not provider.addAttributes(fields):raise RuntimeError('Provider rejected tracking fields')
            layer.updateFields()
        si=layer.fields().indexFromName(STATUS);ti=layer.fields().indexFromName(STAMP)
        if si<0 or ti<0:raise RuntimeError('Tracking field names not available')
        if layer.fields()[si].type()!=QMetaType.Type.Int or layer.fields()[ti].type()!=QMetaType.Type.QString:
            raise RuntimeError('Existing tracking fields have incompatible types')
        rows=desired_rows(self.store(),self.dataset)
        changes={}
        for f in layer.getFeatures():
            key=str(f.id())
            if key not in rows:raise RuntimeError('Unmatched feature; status synchronization refused')
            status,stamp=rows[key]
            if f[si]!=status or (str(f[ti]) if f[ti] is not None else None)!=(stamp if stamp else 'NULL'):
                changes[f.id()]={si:status,ti:stamp}
        if changes and not provider.changeAttributeValues(changes):raise RuntimeError('Provider rejected production status update')
        layer.triggerRepaint()

    def sync_production_fields_safe(self):
        try:self.sync_production_fields()
        except Exception as exc:self.error('SQLite updated, but production fields could not be synchronized: '+str(exc))

    def modified(self,fid,*args):
        self.cache_deletion_geometry(fid)
        self.command_changed.add(str(fid));self.queue_change(fid)

    def feature_added(self,fid,*args):
        self.added.add(str(fid));self.transient_deleted.pop(str(fid),None);self.cache_deletion_geometry(fid);self.command_changed.add(str(fid));self.queue_change(fid)

    def feature_deleted(self,fid,*args):
        self.deleted.add(str(fid));self.recent_deleted.add(str(fid));self.queue_change(fid)

    def deletion_undo_index_changed(self,index):
        try:
            stack=self.layer.undoStack()
            forward=index>self.undo_index
            self.undo_index=index
            if forward and index>0:
                text=stack.command(index-1).text().lower()
                # A new command after Undo replaces the abandoned redo branch.
                for journal in (self.merge_commands,self.transient_commands):
                    for i in list(journal):
                        if i>=index:journal.pop(i,None)
                removed=set(self.recent_deleted)
                if 'merge' in text and removed:
                    self.merge_commands[index]=self.verified_merge(removed,self.command_changed)
                elif 'delet' in text or 'remov' in text:
                    self.transient_commands[index]={k:self.deletion_cache[k] for k in removed if int(k)<0 and k in self.deletion_cache}
            self.transient_deleted={k:v for i,rows in self.transient_commands.items() if i<=index for k,v in rows.items()}
            for key in list(self.transient_deleted):
                f=self.layer.getFeature(int(key))
                if f and f.isValid():self.transient_deleted.pop(key,None)
        except Exception as exc:self._log_error('Undo tracking',exc)
        finally:
            self.recent_deleted.clear();self.command_changed.clear()
            self.live_dirty.update(self.pending);self.live_timer.start(120)

    def verified_merge(self,removed,changed):
        """Only suppress removals in an explicit merge command with geometric coverage."""
        saved=self.store().snapshots(self.dataset);pairs=[]
        for key in removed:
            before=self.deletion_cache.get(key,(saved[key]['geom'],None) if key in saved else (None,None))[0]
            if not before:continue
            old=QgsGeometry();old.fromWkb(bytes(before))
            if old.isNull() or old.isEmpty():continue
            candidates=[]
            for target in changed-removed:
                try:
                    f=self.layer.getFeature(int(target));g=f.geometry()
                    if not f.isValid() or not g or g.isNull() or g.type()!=old.type():continue
                    diff=old.difference(g)
                    if diff.lastError():continue
                    if diff.isEmpty() or (old.area()>0 and diff.area()<=old.area()*1e-8):candidates.append(target)
                except Exception as exc:
                    logging.getLogger(__name__).warning("plugin operation at original line 874 failed: %s", exc)
                    continue
            if len(candidates)==1:pairs.append((key,candidates[0]))
        return pairs

    def current_transfers(self):
        return active_transfers(self.merge_commands,self.undo_index)

    def provisional_status(self):
        store=self.store();saved=store.snapshots(self.dataset);changes={}
        for key in self.pending:
            f=self.layer.getFeature(int(key))
            if not f or not f.isValid():changes[key]=None;continue
            self.cache_deletion_geometry(key)
            if key in self.deletion_cache:changes[key]=sig(*self.deletion_cache[key])[:2]
        return project(saved,store.links(self.dataset),store.baselines(self.dataset),store.status(self.dataset),changes,self.current_transfers())

    def queue_change(self,fid):
        if self._shutting_down or self._tearing_down or self._unloaded:return
        # The Topology tab owns geometry validation, not the production Dashboard.
        key=str(fid);self.pending.setdefault(key,now_utc())
        self.live_dirty.add(key)
        self._reset_quality_counts()
        self.live_timer.start(120)

    def flush_live(self):
        """Derive live colors and counters from actual edit-buffer state, including Undo."""
        if self._shutting_down or not self._alive(self.layer) or not self.dataset or self.commit_timer.isActive():return
        try:
            colors,c=self.provisional_status()
            previous=self.live_projection if self.live_projection is not None else self._tracking_overlay_statuses()
            dirty=set(self.live_dirty)|{k for k in previous.keys()|colors.keys() if previous.get(k)!=colors.get(k)}
            if self._alive(self.overlay):
                for key in dirty:
                    f=self.layer.getFeature(int(key))
                    if not f or not f.isValid():self._remove_overlay_key(key)
                    else:self._upsert_overlay_feature(key,f.geometry(),colors.get(key,'not_processed'))
                self.overlay.triggerRepaint();self.canvas.refresh()
            self.live_projection=colors;self.live_dirty.clear()
            unresolved=self._last_saved_deleted_count or 0
            buffer=self.layer.editBuffer()
            prospective=set(str(fid) for fid in buffer.deletedFeatureIds()) if buffer else set()
            absorbed={k for k,t in self.current_transfers()}
            self._paint_deleted(unresolved+len(prospective-absorbed)+len(set(self.transient_deleted)-absorbed))
            self.deleted_badge.setToolTip('Provisional until QGIS edits are saved; verified merge removals excluded')
            for key,label in self.counts.items():
                label.setText('{:,}{}'.format(c[key],'*' if self.layer.isModified() else ''))
                label.setToolTip('Live provisional status; SQLite history updates on successful Save')
            percent=100*c['processed']/c['active'] if c['active'] else 0
            self.progress.setText('{:.1f}% processed ({} active units)'.format(percent,c['active']))
        except Exception as exc:self._log_error('Live tracking projection',exc)

    def before_commit(self,*args):
        self.precommit_features=None
        self.precommit_error=None
        self.precommit_children={}
        self.precommit_context=None
        # Signals also fire on undo/redo. Use the final edit-buffer state, not
        # a historical set of every featureDeleted/featureAdded signal.
        if self.layer is not None:
            buffer=self.layer.editBuffer()
            if buffer is not None:
                self.deleted={str(fid) for fid in buffer.deletedFeatureIds()}
                self.added={str(fid) for fid in buffer.addedFeatures()}
        # User explicitly entered 'Edit Manually' from the Topology inspector.
        # Capture pre-edit production statuses; topology-only work never earns
        # production edited credit unless the user leaves maintenance mode.
        if (self.manual_topology_maintenance_layer_id==self.layer_id and self.dataset
                and self.pending and self.maintenance_pending is None):
            links=self.store().links(self.dataset); statuses=self.store().status(self.dataset)
            touched=set(self.pending)
            pins={u:statuses[u] for fid in touched for u in links.get(str(fid),()) if u in statuses}
            new_hashes=set()
            for fid in self.added:
                try:
                    f=self.layer.getFeature(int(fid))
                    if f and f.isValid() and f.hasGeometry():
                        new_hashes.add(hashlib.sha256(bytes(f.geometry().asWkb())).hexdigest())
                except (RuntimeError,ValueError,TypeError):pass
            self.maintenance_pending={'operation':'MANUAL_TOPOLOGY_MAINTENANCE',
                'affected_old':touched,'affected_current':touched,'pins':pins,
                'new_geometry_hashes':new_hashes}
        # QGIS assigns provider FIDs to newly added features at save. Capture
        # content signature while negative edit-buffer IDs are still available.
        self.pending_hash=defaultdict(list)
        self.precommit_survivors={}
        self.merge_signatures={}
        self.commit_transfers=self.current_transfers()
        self.commit_transient=dict(self.transient_deleted)
        if not self.layer:return
        merge_target_ids={t for k,t in self.commit_transfers}
        self.precommit_features=self.features(self.layer)
        try:
            from .identity import validate_buffer
            buffer=self.layer.editBuffer()
            touched=set()
            if buffer:
                touched.update(str(k) for k in buffer.changedGeometries())
                touched.update(str(k) for k in buffer.changedAttributeValues())
            validate_buffer(self.store().snapshots(self.dataset),self.precommit_features,self.added,self.deleted,touched)
            self.precommit_children=self.split_children(self.precommit_features)
            self.precommit_context={
                'added':set(self.added),'deleted':set(self.deleted),'pending':dict(self.pending),
                'deletion_cache':dict(self.deletion_cache),'transient':dict(self.commit_transient),
                'transfers':list(self.commit_transfers),'maintenance':self.maintenance_pending,
            }
        except Exception as exc:
            self.precommit_error=str(exc)
        for fid,geom,attrs in self.precommit_features:
            signature=sig(geom,attrs)[:2]
            if fid in merge_target_ids:self.merge_signatures[fid]=signature
            if fid in self.pending:self.pending_hash[signature].append(self.pending[fid])
            if fid not in self.added and fid not in self.deleted:self.precommit_survivors[fid]=signature

    def after_commit(self,*args):
        if self._shutting_down or self._unloaded:return
        # Next event-loop cycle after save; minimizes the window between a
        # successful provider commit and durable SQLite reconciliation.
        self.commit_timer.start(0)

    def after_rollback(self,*args):
        self.clear_live_tracking();self.pending.clear();self.added.clear();self.deleted.clear();self.deletion_cache.clear();self.transient_deleted.clear();self.recent_deleted.clear();self.pending_hash.clear();self.live_dirty.clear();self.precommit_survivors={}
        self.precommit_features=None;self.precommit_context=None;self.precommit_error=None
        self.live_timer.stop()
        if self.layer:self.sync_overlay();self.refresh_counts()
        self._reset_quality_counts()
        self.maintenance_pending=None
        self.manual_topology_maintenance_layer_id=None
        self.toast('Rollback: pending edits discarded')

    def split_children(self,current):
        """Conservative one-to-many split inference using geometry containment.
        Only children of an EDITED/DELETED existing polygon qualify. For large or
        overlapping areas, ambiguity is left unresolved as a new independent unit.
        """
        if not self.layer or self.layer.geometryType()!=Qgis.GeometryType.Polygon:return {}
        old=self.store().snapshots(self.dataset);relations=self.store().links(self.dataset)
        candidates=[]
        for oldkey in self.pending:
            if oldkey in old and old[oldkey]['geom']:
                g=QgsGeometry();g.fromWkb(bytes(old[oldkey]['geom']))
                candidates.append((oldkey,g))
        out={}
        for key,wkb,attrs in current:
            if key in old or not wkb:continue
            child=QgsGeometry();child.fromWkb(wkb)
            if child.isEmpty() or child.area()<=0:continue
            eligible=[]
            for oldkey,parent in candidates:
                if not parent.boundingBox().intersects(child.boundingBox()):continue
                try:
                    intersection=parent.intersection(child)
                    if not intersection.isEmpty() and intersection.area()/child.area()>.995:eligible.append(oldkey)
                except Exception as exc:
                    logging.getLogger(__name__).warning("plugin operation at original line 1026 failed: %s", exc)
            if len(eligible)==1:out[key]=set(relations.get(eligible[0],()))
        return out

    def confirm_save(self):
        if not self._alive(self.layer) or not self.dataset:return
        try:
            snapshot=self.features(self.layer)
            from .identity import verified_mapping
            if getattr(self,'precommit_error',None):raise ValueError(self.precommit_error)
            if getattr(self,'precommit_features',None) is None:
                raise ValueError('Missing pre-save snapshot; tracking history not updated.')
            context=self.precommit_context
            if context is None:raise ValueError('Missing frozen edit-buffer context')
            mapping=verified_mapping(self.precommit_features,snapshot,structural=bool(context['added'] or context['deleted']))
            timestamps={mapping[k]:t for k,t in context['pending'].items() if k in mapping}
            verified={v:k for k,v in mapping.items() if k not in context['added']}
            children={mapping[k]:units for k,units in self.precommit_children.items() if k in mapping}
            maintenance=context['maintenance']
            if maintenance:
                maintenance=dict(maintenance)
                maintenance['affected_current']={mapping[k] for k in maintenance.get('affected_current',()) if k in mapping}
                current_lookup={str(fid):(geom,attrs) for fid,geom,attrs in snapshot}
                if maintenance['operation']=='REPAIR_ONLY':
                    # Ensure saved geometry is still EXACTLY the repair queued.
                    # Later production edits must not be silently labeled repair.
                    forced={}
                    for oldkey,expected in maintenance.get('expected',{}).items():
                        matches=[newkey for newkey,(geom,attrs) in current_lookup.items() if geom==expected]
                        if len(matches)!=1:
                            raise ValueError('Repair geometry changed again or save re-mapped ambiguously; cannot credit this as repair-only.')
                        forced[matches[0]]=oldkey
                    maintenance['forced_matches']=forced
                    maintenance['affected_current']=set(forced)
                elif maintenance['operation']=='DEDUPLICATE_ONLY':
                    forced={};forced_units={}
                    for oldkey,signature in maintenance.get('keeper_sigs',{}).items():
                        matches=[newkey for newkey,(geom,attrs) in current_lookup.items() if sig(geom,attrs)[:2]==signature]
                        if len(matches)!=1:
                            raise ValueError('Cannot uniquely match a saved duplicate keeper after shapefile FID reindex. History is NOT guessed.')
                        newkey=matches[0]
                        forced[newkey]=oldkey
                        if oldkey in maintenance.get('forced_units_old',{}):
                            forced_units[newkey]=maintenance['forced_units_old'][oldkey]
                    maintenance['forced_matches']=forced
                    maintenance['forced_units']=forced_units
                    maintenance['affected_current']=set(forced)
            # All mappings refer to the frozen edit-buffer namespace, never to
            # signals or provider IDs that may change during the commit itself.
            transfers=context['transfers']
            targets={target:mapping[target] for source,target in transfers if target in mapping}
            changed=self.store().reconcile(self.dataset,snapshot,timestamps=timestamps,
                added={mapping[k] for k in context['added'] if k in mapping},deleted=context['deleted'],child_units=children,
                maintenance=maintenance,deletion_snapshots=context['deletion_cache'],
                transient_deletions=context['transient'],merge_transfers=transfers,
                merge_targets=targets,verified_matches=verified,deletion_times=context['pending'],record_physical=False)
            
            self.precommit_survivors={}
            self.precommit_features=None
            self.precommit_context=None
            self.maintenance_pending=None
            self.manual_topology_maintenance_layer_id=None
            self.clear_live_tracking();self.pending.clear();self.added.clear();self.deleted.clear();self.deletion_cache.clear();self.transient_deleted.clear();self.recent_deleted.clear();self.pending_hash.clear();self.live_dirty.clear()
            if not self._shutting_down:
                self.live_timer.stop()
                self.sync_overlay(snapshot)
                self.refresh_counts()
                if self._alive(self.deleted_dialog):self.deleted_dialog.reload()
                self.schedule_null_count(full=True)
                self._reset_quality_counts()
                self.toast('Saved changes verified: {}'.format(changed))
        except Exception as e:
            traceback.print_exc()
            if self._shutting_down:self._log_error('Save reconciliation failed at exit',e)
            else:
                self._history_ok=False
                self.toast('GIS saved; history reconciliation unavailable. Production retained.')
                self._log_error('History reconciliation',e)

    def unit_measurements(self,dataset,layer,kind):
        """Geometry-based value per logical work unit, based on CURRENT features."""
        if kind=='count':return {u:1.0 for u in self.store().status(dataset)}
        area=QgsDistanceArea()
        area.setSourceCrs(layer.crs(),QgsProject.instance().transformContext())
        ellipsoid=QgsProject.instance().ellipsoid()
        area.setEllipsoid(ellipsoid if ellipsoid and ellipsoid.upper()!='NONE' else 'WGS84')
        factor={'area_m2':1.0,'area_ha':10000.0,'area_km2':1000000.0,
                'length_m':1.0,'length_km':1000.0}[kind]
        states=self.store().snapshots(dataset)
        amounts=defaultdict(float)
        for fid,units in self.store().links(dataset).items():
            row=states.get(fid)
            if not row or not row['geom'] or not units:continue
            geometry=QgsGeometry();geometry.fromWkb(bytes(row['geom']))
            try:
                raw=area.measureArea(geometry) if kind.startswith('area_') else area.measureLength(geometry)
                for unit in units:amounts[unit]+=max(0.0,float(raw))/factor/len(units)
            except Exception as exc:
                logging.getLogger(__name__).warning("plugin operation at original line 1123 failed: %s", exc)
        return dict(amounts)

    def metric_values(self,dataset,layer,kind):
        statuses=self.store().status(dataset)
        amounts=self.unit_measurements(dataset,layer,kind)
        return {'Current':sum(amounts.values()),
                'Processed':sum(v for u,v in amounts.items() if statuses.get(u)!='not_processed'),
                'Remaining':sum(v for u,v in amounts.items() if statuses.get(u)=='not_processed')}

    def measure(self,*args):
        dataset=self.dataset if self.layer is self.chosen_layer() else self.store().find(self.key(self.chosen_layer())) if self.chosen_layer() else None
        if not dataset:return
        kind=self.metric.currentData() or 'count'
        try:
            values=self.metric_values(dataset,self.chosen_layer(),kind)
            units={'count':'units','area_m2':'m²','area_ha':'ha','area_km2':'km²','length_m':'m','length_km':'km'}[kind]
            self.measure_info.setText('  |  '.join('{}: {:,.1f} {}'.format(k,v,units) for k,v in values.items()))
        except Exception as e:self.toast('Measurement failed: '+str(e))

    def clear_counts(self):
        for label in self.counts.values():label.setText('–')
        self.progress.setText('—')
        self.measure_info.setText('Current: —  |  Processed: —  |  Remaining: —')
        self._last_saved_deleted_count=None
        self._paint_deleted(None)

    def refresh_counts(self,dataset=None):
        dataset=dataset or self.dataset
        if not dataset:return
        c=self.store().summary(dataset)
        for key,label in self.counts.items():
            label.setText('{:,}'.format(c[key]))
            label.setToolTip('Saved status from SQLite tracking history')
        try:
            self._last_saved_deleted_count=len(self.store().deleted_features(dataset))
            self._paint_deleted(self._last_saved_deleted_count)
        except Exception as exc:self._paint_deleted(None);self._log_error('Deleted counter',exc)
        percent=100*c['processed']/c['active'] if c['active'] else 0
        self.progress.setText('{:.1f}% processed ({} active units)'.format(percent,c['active']))
        self.measure()

    def _paint_deleted(self,count):
        label=getattr(self,'deleted_badge',None)
        if not self._alive(label):return
        value='—' if count is None else str(count)
        if count is None:fg,bg='#64748b','#e9eef4'
        elif count==0:fg,bg='#076943','#dcfae7'
        else:fg,bg='#be123c','#ffe4e6'
        label.setText(value)
        label.setStyleSheet('font-weight:900;font-size:11px;border-radius:4px;color:{};background:{}'.format(fg,bg))

    def show_deleted(self):
        if not self.dataset or not self._alive(self.layer):
            self.error('Start/Resume tracking the selected original layer to inspect deleted locations.');return
        if self.deleted_dialog is not None and self._alive(self.deleted_dialog):
            try:
                if self.deleted_dialog.dataset==self.dataset:
                    self.deleted_dialog.reload();self.deleted_dialog.show();self.deleted_dialog.raise_();return
                self.deleted_dialog.close()
            except (RuntimeError,ReferenceError):pass
        self.deleted_dialog=DeletedInspector(self)
        self.deleted_dialog.show()

    def selected_units(self):
        if not self.dataset or not self.layer:
            self.error('Start tracking the selected layer first');return []
        if self.layer.isEditable():
            self.error('Exit editing mode before marking statuses');return []
        selection=[str(fid) for fid in self.layer.selectedFeatureIds()]
        if not selection:self.error('Select one or more features on the tracked layer');return []
        links=self.store().links(self.dataset)
        units={u for key in selection for u in links.get(key,())}
        if not units:self.error('Selected features need a confirmed QGIS save before status marking')
        return list(units)

    def mark_review(self):
        units=self.selected_units()
        if units:
            self.store().review(self.dataset,units,True)
            self.sync_production_fields_safe();self.sync_overlay_status();self.refresh_counts()
            self.toast('Reviewed {} unique units'.format(len(units)))

    def unmark_review(self):
        units=self.selected_units()
        if units:
            self.store().review(self.dataset,units,False)
            self.sync_production_fields_safe();self.sync_overlay_status();self.refresh_counts()
            self.toast('Unmarked {} reviewed units'.format(len(units)))

    def reset_status(self):
        units=self.selected_units()
        if not units:return
        a=QMessageBox.question(self.iface.mainWindow(),'Mark as Not Processed',
            'Mark {} selected unit(s) as NOT PROCESSED?\nGeometry remains unchanged.\n'
            'Earlier production events are hidden from normal reports; audit history remains.'.format(len(units)),
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
        if a!=QMessageBox.StandardButton.Yes:return
        self.store().reset(self.dataset,units)
        self.sync_production_fields_safe();self.sync_overlay_status();self.refresh_counts();self.toast('{} units reset'.format(len(units)))

    def remove_null(self,target_fids=None):
        layer=self.qc_layer()
        if not layer:self.error('Select a layer first');return
        if isinstance(target_fids,bool):target_fids=None
        null=[f.id() for f in layer.getFeatures(QgsFeatureRequest().setSubsetOfAttributes([])) if is_null_geometry(f) and (target_fids is None or f.id() in target_fids)]
        if not null:self.toast('No NULL / empty geometry features found');return
        a=QMessageBox.question(self.iface.mainWindow(),'Remove NULL Geometry',
            '{} empty/null feature(s) found. Delete in QGIS edit buffer? Undo is available until saved.'.format(len(null)),
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
        if a!=QMessageBox.StandardButton.Yes:return
        if not layer.isEditable() and not layer.startEditing():self.error('Could not enable editing on source layer');return
        layer.beginEditCommand('Remove NULL geometry')
        ok=all(layer.deleteFeature(fid) for fid in null)
        if ok:
            layer.endEditCommand()
            if self.null_index.ready and self.null_index.layer_id==layer.id():
                for fid in null:self.null_index.delete(fid)
                self._paint_null_count(self.null_index.count)
            self.schedule_null_count(full=True)
            self.toast('Queued {} NULL features for deletion; Save in QGIS'.format(len(null)))
        else:
            layer.destroyEditCommand()
            self.schedule_null_count(full=True)
            self.error('Some features failed deletion; edit command cancelled')

    def time_window(self):
        start=self.start_at.dateTime().toPyDateTime().astimezone(dt.timezone.utc).isoformat(timespec='microseconds')
        end=self.end_at.dateTime().toPyDateTime().astimezone(dt.timezone.utc).isoformat(timespec='microseconds')
        return start,end

    def apply_filter(self):
        dataset=self.dataset if self.layer is self.chosen_layer() else (self.store().find(self.key(self.chosen_layer())) if self.chosen_layer() else None)
        if not dataset:self.error('Choose a previously tracked dataset');return
        start,end=self.time_window()
        if end<=start:self.error('End time must be later than start time');return
        report=self.store().report(dataset,start,end)
        self.last_report=self.store().report_rows(dataset,start,end)
        selection=self.chosen_layer()
        kind=self.metric.currentData() or 'count'
        metric_text=''
        if kind!='count' and selection:
            unit_ids={row['unit'] for row in self.last_report}
            measurements=self.unit_measurements(dataset,selection,kind)
            amount=sum(measurements.get(unit,0.0) for unit in unit_ids)
            display_units={'area_m2':'m²','area_ha':'ha','area_km2':'km²',
                           'length_m':'m','length_km':'km'}[kind]
            metric_text=' ({:,.2f} {})'.format(amount,display_units)
        self.filtered.setText('Total Filtered: {:,}{}'.format(report['total'],metric_text))
        self.filtered.setToolTip('Edited: {} | Reviewed: {} | Events: {} | '
            'Only current eligible original units; deleted/reset events excluded.'.format(
                report['edited'],report['reviewed'],report['operations']))
        self.toast('Edited {} · Reviewed {} · {} eligible events'.format(
            report['edited'],report['reviewed'],report['operations']))

    def export_csv(self):
        if not self.last_report:
            self.error('Run a date/time filter first');return
        path,_=QFileDialog.getSaveFileName(self.iface.mainWindow(),'Export filtered edits','edit_tracking_filter.csv','CSV (*.csv)')
        if not path:return
        cols=['unit','feature','operation','edit_time','commit_time']
        with open(path,'w',newline='',encoding='utf-8-sig') as f:
            writer=csv.DictWriter(f,fieldnames=cols);writer.writeheader();writer.writerows(self.last_report)
        self.toast('CSV exported')

    def choose_colors(self):
        """Compact, cancelable picker. Does NOT modify original GIS symbology."""
        settings=[('processed','Edited / Processed','#20bb92','ETT_v203/processed'),
                  ('remaining','Not Processed','#df666d','ETT_v203/remaining')]
        dialog=QDialog(self.iface.mainWindow())
        dialog.setWindowTitle('ETT · Customize Tracking Outline Colors')
        dialog.setMinimumWidth(305)
        layout=QVBoxLayout(dialog)
        heading=QLabel('Transparent fill · colored outline only')
        heading.setStyleSheet('font-size:11px;color:#47657b;')
        layout.addWidget(heading)
        selections={}
        for key,label,default,setting_key in settings:
            c=QColor(self.config.value(setting_key,default,type=str))
            if not c.isValid():c=QColor(default)
            selections[key]=c
            row=QHBoxLayout();row.addWidget(QLabel(label),1)
            btn=QPushButton('Choose…')
            btn.setFixedWidth(104)
            def paint(button,color):
                button.setStyleSheet('QPushButton {background:%s;color:%s;border:1px solid #65778b;border-radius:4px;font-weight:800;}' %
                    (color.name(),'#ffffff' if color.lightness()<150 else '#172b3e'))
            paint(btn,c)
            def pick(checked=False,k=key,b=btn,color_label=label):
                choice=QColorDialog.getColor(selections[k],dialog,'Choose '+color_label)
                if choice.isValid():
                    selections[k]=choice
                    paint(b,choice)
            btn.clicked.connect(pick)
            row.addWidget(btn);layout.addLayout(row)
        actions=QHBoxLayout()
        reset=QPushButton('Reset Defaults')
        # Keep the reset option clear: it applies and saves explicit defaults.
        def reset_defaults():
            for key,label,default,setting_key in settings:
                self.config.setValue(setting_key,default)
            if self._alive(self.layer):
                self.set_overlay_renderer();self.canvas.refresh()
            dialog.accept()
        reset.clicked.connect(reset_defaults)
        cancel=QPushButton('Cancel');cancel.clicked.connect(dialog.reject)
        save=QPushButton('Apply Colors')
        def apply():
            for key,label,default,setting_key in settings:
                self.config.setValue(setting_key,selections[key].name())
            if self._alive(self.layer):
                self.set_overlay_renderer();self.canvas.refresh()
            dialog.accept()
        save.clicked.connect(apply)
        actions.addWidget(reset);actions.addStretch();actions.addWidget(cancel);actions.addWidget(save)
        layout.addLayout(actions)
        dialog.exec()

    def tiles_summary(self):
        text=[]
        for row in self.store().all_datasets():
            counts=self.store().summary(row['id'])
            text.append('{}: {} / {} processed; current {}'.format(row['name'],counts['processed'],counts['active'],counts['current']))
        QMessageBox.information(self.iface.mainWindow(),'Tracked datasets','\n'.join(text) if text else 'No registered datasets')

    # --------------------------------------------------------------
    # Geometry-quality counters — names are TOOLTIP ONLY, counts persist.
    # --------------------------------------------------------------
    def _paint_issue(self,kind,count):
        label=getattr(self,'quality_badges',{}).get(kind)
        if not self._alive(label):return
        text,state=status_for_count(count)
        palette={'green':('#075a31','#daf8e7','#6acc95'),
                 'red':('#b11b30','#ffe6e9','#ed9ba8'),
                 'unknown':('#667587','#eef1f5','#cbd5e1')}
        foreground,background,border=palette[state]
        label.setText(text)
        label.setToolTip('{}: {}'.format('Invalid Geometry' if kind=='fix' else 'Duplicate extras',text))
        label.setStyleSheet('color:{};background:{};border:1px solid {};font-weight:900;'
            'font-size:10px;border-radius:3px;'.format(foreground,background,border))
        action=self.actions.get(kind)
        if action and self._alive(action):
            action.setToolTip('{} — {} ({})'.format(
                'Fixed Geometry' if kind=='fix' else 'Duplicates',
                'Invalid Geometry' if kind=='fix' else 'Duplicates',text))

    def _reset_quality_counts(self):
        self.quality_counts={'fix':None,'duplicate':None}
        self._duplicate_groups=None;self._invalid_fids=None
        for key in ('fix','duplicate'):self._paint_issue(key,None)

    def _geometry_signature(self,geometry):
        """Canonical normalized polygon WKB, not attribute/FID equality.

        Compares exact shapes including ring direction/start order. A topologically
        equal polygon with different vertex densification may still be different;
        we DO NOT delete such candidates automatically.
        """
        clean=QgsGeometry(geometry)
        clean.normalize()
        return hashlib.sha256(bytes(clean.asWkb())).hexdigest()

    def _check_quality(self,kind,notify=True):
        layer=self.qc_layer()
        if not self._alive(layer) or not layer.isValid():
            self.error('Select a valid vector layer');return None
        # A successful FULL scan alone is allowed to turn a badge green.
        self._paint_issue(kind,None)
        total=max(0,int(layer.featureCount()))
        progress=QProgressDialog('Checking {}…'.format('invalid geometries' if kind=='fix' else 'duplicates'),
            'Cancel',0,total,self.iface.mainWindow())
        progress.setWindowTitle('Edit Tracking Tools — Geometry Check')
        progress.setMinimumDuration(350)
        try:
            invalid=[];bins=defaultdict(list);geoms={}
            request=QgsFeatureRequest().setSubsetOfAttributes([])
            for idx,feature in enumerate(layer.getFeatures(request)):
                geometry=feature.geometry();fid=feature.id()
                if geometry and not geometry.isNull() and not geometry.isEmpty():
                    if kind=='fix':
                        if nonfinite_vertices(geometry,QgsWkbTypes.hasZ(layer.wkbType()),QgsWkbTypes.hasM(layer.wkbType())) or not geometry.isGeosValid():invalid.append(fid)
                    else:
                        key=self._geometry_signature(geometry)
                        bins[key].append(fid)
                if idx%250==0:
                    progress.setValue(min(idx,total));QCoreApplication.processEvents()
                    if progress.wasCanceled():
                        self._paint_issue(kind,None)
                        self.toast('Geometry check canceled — count unverified')
                        return None
            progress.setValue(total)
            if kind=='fix':
                self._invalid_fids=invalid
                count=len(invalid)
            else:
                self._duplicate_groups=[value for value in bins.values() if len(value)>1]
                count=sum(len(group)-1 for group in self._duplicate_groups)
            self.quality_counts[kind]=count
            self.quality_layer_id=layer.id()
            self._paint_issue(kind,count)
            if notify:
                QMessageBox.information(self.iface.mainWindow(),'Geometry Quality Check',
                    '{}: {}\n{}\n\nNo GIS features were modified.'.format(
                        'Invalid geometries' if kind=='fix' else 'Redundant duplicate features',count,
                        '' if kind=='fix' else '{} duplicate group(s).'.format(len(self._duplicate_groups))))
            return count
        except Exception as exc:
            self._paint_issue(kind,None)
            self._log_error('Quality scan',exc)
            self.error('Quality check failed; count remains unknown: '+str(exc))
            return None
        finally:
            progress.close()

    def fix_menu(self):
        actions=['Check Invalid Geometry','Fix Invalid Geometry — Tracking Safe','Link Fixed Output Layer to Tracking']
        choice,ok=QInputDialog.getItem(self.iface.mainWindow(),'Fixed Geometry','Action',actions,0,False)
        if not ok:return
        if choice==actions[0]:self._check_quality('fix')
        elif choice==actions[1]:self.fix_invalid_safe()
        else:self.link_maintained_output('REPAIR_ONLY')

    def duplicate_menu(self):
        actions=['Check Duplicates','Review Duplicate Groups','Remove Duplicates — Tracking Safe','Link Cleaned Output Layer to Tracking']
        choice,ok=QInputDialog.getItem(self.iface.mainWindow(),'Duplicates','Action',actions,0,False)
        if not ok:return
        if choice==actions[0]:self._check_quality('duplicate')
        elif choice==actions[1]:
            count=self._check_quality('duplicate',False)
            if count is not None:
                groups=self._duplicate_groups or []
                preview='\n'.join('Group {}: FIDs {}'.format(i+1,', '.join(map(str,g[:15]))) for i,g in enumerate(groups[:30]))
                QMessageBox.information(self.iface.mainWindow(),'Duplicate Geometry Groups',
                    '{} group(s), {} redundant extra features.\n\n{}'.format(len(groups),count,preview or 'None'))
        elif choice==actions[2]:self.remove_duplicates_safe()
        else:self.link_maintained_output('DEDUPLICATE_ONLY')

    def _saved_layer_or_raw(self,layer):
        if layer.isEditable() and layer.isModified():
            self.error('Save or Roll Back QGIS edits BEFORE geometry maintenance. No changes were made.')
            return False
        if self.maintenance_pending:
            self.error('A previous maintenance action is pending Save/Rollback in QGIS.')
            return False
        source=self.key(layer)
        existing=self.store().find(source)
        if existing and (self.layer is not layer or self.dataset!=existing):
            self.error('Start / Resume Tracking on this already-tracked layer BEFORE maintenance.')
            return False
        if existing:
            if fingerprint(self.features(layer))!=fingerprint([(k,bytes(r['geom'] or b''),r['attrs']) for k,r in self.store().snapshots(existing).items()]):
                self.error('GIS layer differs from saved history. Resume and reconcile first.')
                return False
        return True

    def _create_maintenance_backup(self,layer):
        """Create a separate copy of all real shapefile sidecars AND SQLite history.

        Never put a live WAL database on the network or assume .shp is standalone.
        """
        source=Path(str(layer.source()).split('|')[0])
        if not source.exists() or not source.is_file():
            raise ValueError('Maintenance requires an existing, local disk GIS file')
        if source.suffix.lower() not in ('.shp','.gpkg'):
            raise ValueError('For this test build, geometry maintenance supports local .shp or .gpkg files only')
        root=os.path.join(QgsApplication.qgisSettingsDirPath(),'edit_tracking_v203','backups')
        name='{}_{}'.format(source.stem,dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
        folder=os.path.join(root,name)
        os.makedirs(folder,exist_ok=False)
        if source.suffix.lower()=='.shp':
            components=[Path(f) for f in glob.glob(str(source.with_suffix(''))+'.*') if Path(f).is_file()]
            required={'.shp','.shx','.dbf'}
            if not required.issubset({p.suffix.lower() for p in components}):
                raise ValueError('Shapefile .shp, .shx, .dbf components are required for safe backup')
        else:components=[source]
        for file in components:shutil.copy2(file,os.path.join(folder,file.name))
        self.store().backup(os.path.join(folder,'tracking_backup.sqlite'))
        return folder

    def _status_of_feature(self,dataset,fid,links=None,states=None):
        if not dataset:return 'not_processed'
        links=links if links is not None else self.store().links(dataset)
        states=states if states is not None else self.store().status(dataset)
        values={states.get(u,'not_processed') for u in links.get(str(fid),())}
        if 'edited' in values:return 'edited'
        if 'reviewed' in values:return 'reviewed'
        return 'not_processed'

    def fix_invalid_safe(self,fids=None):
        layer=self.qc_layer()
        if not self._alive(layer) or not self._saved_layer_or_raw(layer):return
        count=self._check_quality('fix',False)
        if count is None:return
        if count==0:self.toast('No invalid geometry found');return
        if fids is not None:
            if not set(map(int,fids)).issubset(set(self._invalid_fids or [])):
                self.error('Selected invalid geometry scan is stale. Scan again.');return
        try:
            repairs={}
            for fid in self._invalid_fids:
                if fids is not None and fid not in set(map(int,fids)):continue
                feature=layer.getFeature(fid)
                original=feature.geometry()
                if nonfinite_vertices(original,QgsWkbTypes.hasZ(layer.wkbType()),QgsWkbTypes.hasM(layer.wkbType())):
                    raise ValueError('FID {} has non-finite coordinates; restore a verified geometry or edit manually'.format(fid))
                fixed=original.makeValid()
                if QgsWkbTypes.isMultiType(layer.wkbType()) and not fixed.isMultipart():fixed.convertToMultiType()
                if not fixed or fixed.isNull() or fixed.isEmpty() or not fixed.isGeosValid():
                    raise ValueError('Cannot safely repair FID {}: result still invalid/empty'.format(fid))
                if QgsWkbTypes.geometryType(fixed.wkbType())!=layer.geometryType():
                    raise ValueError('FID {} repair changes geometry family; use QGIS Fix Geometries to output and Link Fixed Layer.'.format(fid))
                validate_for_layer(fixed,layer)
                repairs[fid]=fixed
            prompt=QMessageBox.question(self.iface.mainWindow(),'Fix Invalid Geometry',
                'Fix {} invalid polygon(s) on the CURRENT source layer?\n\n'
                'A backup of all shapefile components and SQLite history is saved first.\n'
                'Geometry status is preserved; this is NOT production editing.\n'
                'Changes stay in the QGIS edit buffer until you explicitly Save.\n'
                'Review the geometry because shape/parts can change.'.format(count),
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
            if prompt!=QMessageBox.StandardButton.Yes:return
            backup=self._create_maintenance_backup(layer)
            dataset=self.dataset if self.layer is layer else None
            saved_status=self.store().status(dataset) if dataset else {}
            affected={str(fid) for fid in repairs}
            pins={u:saved_status[u] for key,units in (self.store().links(dataset) if dataset else {}).items()
                    if key in affected for u in units if u in saved_status}
            if not layer.isEditable() and not layer.startEditing():raise ValueError('Could not start QGIS editing')
            layer.beginEditCommand('ETT Fix Invalid Geometry (maintenance)')
            if not all(layer.changeGeometry(fid,geom) for fid,geom in repairs.items()):
                layer.destroyEditCommand();raise ValueError('QGIS rejected geometry repair; no edit command committed')
            layer.endEditCommand()
            if dataset:
                self.maintenance_pending={'operation':'REPAIR_ONLY','affected_old':affected,'affected_current':affected,
                    'pins':pins,'expected':{str(fid):bytes(geom.asWkb()) for fid,geom in repairs.items()}}
            self._reset_quality_counts()
            self.toast('Fixed {} geometry(s) in QGIS buffer. SAVE edits to finalize. Backup: {}'.format(count,backup))
            QMessageBox.information(self.iface.mainWindow(),'Geometry Repair Queued',
                '{} geometries repaired in QGIS edit buffer.\n\nSAVE LAYER EDITS in QGIS.\n'
                'Previous tracking statuses are restored after the successful save.\n\nBackup: {}'.format(count,backup))
        except Exception as exc:self.error('Geometry fix canceled safely: '+str(exc))

    def remove_duplicates_safe(self,groups_override=None):
        layer=self.qc_layer()
        if not self._alive(layer) or not self._saved_layer_or_raw(layer):return
        count=self._check_quality('duplicate',False)
        if count is None:return
        if count==0:self.toast('No duplicates detected');return
        groups=self._duplicate_groups or []
        if groups_override is not None:
            allowed={frozenset(map(int,g)) for g in groups}
            selected={frozenset(map(int,g)) for g in groups_override}
            if not selected.issubset(allowed):self.error('Duplicate group changed; scan again first.');return
            groups=[list(g) for g in groups_override]
            count=sum(len(group)-1 for group in groups)
        if len(groups)>150:
            self.error('More than 150 duplicate groups. Review/remove smaller selections or run an external cleaned-output workflow; bulk removal is not attempted.')
            return
        dataset=self.dataset if self.layer is layer else None
        links=self.store().links(dataset) if dataset else {}
        statuses=self.store().status(dataset) if dataset else {}
        rank={'edited':2,'reviewed':1,'not_processed':0}
        keepers={};deletions=[];forced_units_old={};pins={}
        try:
            for i,group in enumerate(groups):
                features={str(fid):layer.getFeature(fid) for fid in group}
                if any(not feat.isValid() for feat in features.values()):raise ValueError('Duplicate scan was stale; recheck layer')
                choices=[]
                for key,feat in features.items():
                    state=self._status_of_feature(dataset,key,links,statuses)
                    attrs=[str(x) for x in feat.attributes()]
                    choices.append((key,state,attrs))
                sorted_choices=sorted(choices,key=lambda row:(-rank[row[1]],int(row[0])))
                auto=sorted_choices[0][0]
                attrs_unique={tuple(x[2]) for x in choices}
                statuses_unique={x[1] for x in choices}
                # Even identical geometry can be a legitimate different feature.
                # Conflicting attrs / statuses require explicit per-group keeper.
                if len(attrs_unique)>1 or len(statuses_unique)>1:
                    options=['FID {} — {} — attributes {}'.format(k,s,repr(a)[:160]) for k,s,a in sorted_choices]
                    chosen,ok=QInputDialog.getItem(self.iface.mainWindow(),
                        'Review Duplicate Group {}/{}'.format(i+1,len(groups)),
                        'Different attributes or tracking statuses found. Select the feature to KEEP:',options,0,False)
                    if not ok:return
                    keep=sorted_choices[options.index(chosen)][0]
                else:keep=auto
                keepers[str(keep)]=str(keep)
                others={str(fid) for fid in group if str(fid)!=str(keep)}
                deletions.extend(int(x) for x in others)
                if dataset:
                    best=sorted_choices[0]
                    best_unit=next(iter(links.get(best[0],())),None)
                    if best_unit:
                        forced_units_old[str(keep)]={best_unit}
                        pins[best_unit]=best[1]
            response=QMessageBox.question(self.iface.mainWindow(),'Remove Duplicate Geometries',
                '{} extra duplicate feature(s) in {} group(s) will be removed from the CURRENT layer.\n\n'
                'A separate backup is created first. All edited/reviewed/untouched records '
                'were considered; selected keepers preserve the highest-status logical unit.\n'
                'Deletion is UNDOABLE until you SAVE Layer Edits in QGIS.\n\nProceed?'.format(len(deletions),len(groups)),
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
            if response!=QMessageBox.StandardButton.Yes:return
            backup=self._create_maintenance_backup(layer)
            # Force-map post-save keeper records by their unique saved signature,
            # not Shapefile FIDs: deletion may reindex all subsequent rows.
            keeper_sigs={}
            for keep in keepers:
                f=layer.getFeature(int(keep))
                attrs={}
                for field,val in zip(layer.fields(),f.attributes()):
                    if field.name().lower() in ('fid','ogc_fid') or field.name().lower() in RESERVED:continue
                    if hasattr(val,'toString'):val=val.toString()
                    elif not isinstance(val,(str,int,float,bool,type(None))):val=str(val)
                    attrs[field.name()]=val
                keeper_sigs[keep]=sig(bytes(f.geometry().asWkb()),attrs)[:2]
            if not layer.isEditable() and not layer.startEditing():raise ValueError('Cannot start editing on source layer')
            layer.beginEditCommand('ETT Remove Duplicate Geometry (maintenance)')
            if not all(layer.deleteFeature(fid) for fid in deletions):
                layer.destroyEditCommand();raise ValueError('Failed to delete duplicate(s); QGIS edit command rolled back')
            layer.endEditCommand()
            if dataset:
                self.maintenance_pending={'operation':'DEDUPLICATE_ONLY',
                    'affected_old':set(str(x) for x in deletions),
                    'keeper_sigs':keeper_sigs,'forced_units_old':forced_units_old,'pins':pins}
            self._reset_quality_counts()
            self.schedule_null_count(full=True)
            self.toast('{} duplicate extras queued for deletion — SAVE QGIS edits'.format(len(deletions)))
            QMessageBox.information(self.iface.mainWindow(),'Duplicate Removal Queued',
                '{} extra feature(s) deleted in QGIS edit buffer.\n'
                'SAVE LAYER EDITS in QGIS to finalize and update the Tracking Dashboard.\n'
                'Backup: {}'.format(len(deletions),backup))
        except Exception as exc:self.error('Duplicate cleanup canceled: '+str(exc))

    # --------------------------------------------------------------
    # Saved-history-only ZIP export/import (Employee A -> Employee B)
    # --------------------------------------------------------------
    def _layer_schema(self,layer):
        return [[field.name(),field.typeName()] for field in layer.fields()
                if field.name().lower() not in ('fid','ogc_fid')]

    def _ensure_shapefile_components(self,layer):
        path=Path(str(layer.source()).split('|')[0])
        if path.suffix.lower()=='.shp':
            if any(not path.with_suffix(ext).exists() for ext in ('.shp','.shx','.dbf')):
                raise ValueError('Shapefile sidecars .shp, .shx and .dbf must be present before importing tracking history')

    def export_tracking_data(self):
        layer=self.chosen_layer()
        if not self._alive(layer) or not layer.isValid():self.error('Select a valid tracked GIS layer');return
        if layer.isEditable() and layer.isModified():
            self.error('Please Save QGIS Layer Edits before exporting tracking history');return
        if self.commit_timer.isActive():
            self.commit_timer.stop();self.confirm_save()
        dataset=self.dataset if self.layer is layer else self.store().find(self.key(layer))
        if not dataset:self.error('This layer has no saved tracking history. First Start / Resume Tracking.');return
        proposed=default_zip(layer.source())
        dest,_=QFileDialog.getSaveFileName(self.iface.mainWindow(),'Export Tracking Data (NO Shapefile in ZIP)',proposed,'Tracking ZIP (*.zip)')
        if not dest:return
        if not dest.lower().endswith('.zip'):dest+='.zip'
        if os.path.exists(dest):
            response=QMessageBox.question(self.iface.mainWindow(),'Overwrite existing ZIP?',
                'Replace the previous Tracking ZIP? Keep a backup if it belongs to a previous shift.\n'+dest,
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
            if response!=QMessageBox.StandardButton.Yes:return
        try:
            self._ensure_shapefile_components(layer)
            manifest=export_package(self.store(),dataset,self.features(layer),layer.source(),
                str(int(layer.geometryType())),layer.crs().authid(),self._layer_schema(layer),dest)
            self.toast('Tracking-only ZIP exported: '+os.path.basename(dest))
            QMessageBox.information(self.iface.mainWindow(),'Tracking ZIP Exported',
                'Saved tracking history: {}\n\nEdited: {} · Reviewed: {} · Pending: {}\n\n'
                'IMPORTANT: ZIP does NOT contain GIS data. Copy the edited .shp, .shx, .dbf '
                '(and .prj/.cpg/other sidecars) ALONG WITH this ZIP to the server.'.format(
                    dest,manifest['counts']['edited'],manifest['counts']['reviewed'],manifest['counts']['remaining']))
        except Exception as exc:self.error('Export refused / failed: '+str(exc))

    def import_tracking_data(self):
        layer=self.chosen_layer()
        if not self._alive(layer) or not layer.isValid():self.error('Open and select the receiving GIS shapefile first');return
        if layer.isEditable() and layer.isModified():self.error('Save or Roll Back QGIS edits before import');return
        if self.layer is not None:
            self.error('STOP the current tracking session BEFORE importing handover history.');return
        suggested=default_zip(layer.source())
        initial=suggested if os.path.exists(suggested) else str(Path(suggested).parent)
        path,_=QFileDialog.getOpenFileName(self.iface.mainWindow(),'Import Tracking Data — From Previous Shift',initial,'Tracking ZIP (*.zip)')
        if not path:return
        try:
            self._ensure_shapefile_components(layer)
            manifest,_=inspect_package(path)
            counts=manifest.get('counts',{})
            text=('Import saved history from another computer?\n\n'
                  'ZIP source name: {}\nSelected file: {}\n'
                  'Original: {} · Edited: {} · Reviewed: {} · Pending: {}\n'
                  'Export UTC: {}\n\n'
                  'The plugin will check ALL saved geometry, attributes, CRS and schema.\n'
                  'File NAME is not trusted for matching. No GIS data will be modified.').format(
                    manifest.get('source_name','?'),Path(str(layer.source()).split('|')[0]).name,
                    counts.get('original','?'),counts.get('edited','?'),counts.get('reviewed','?'),
                    counts.get('remaining','?'),manifest.get('exported_at_utc','?'))
            if QMessageBox.question(self.iface.mainWindow(),'Verify Shift Handover',text,
                 QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
            # History is backed up first. Matching/validation is atomic and a failed
            # operation never overwrites another existing dataset.
            folder=os.path.join(QgsApplication.qgisSettingsDirPath(),'edit_tracking_v203','backups')
            os.makedirs(folder,exist_ok=True)
            db_backup=os.path.join(folder,'before_import_'+dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.sqlite')
            self.store().backup(db_backup)
            result=import_package(self.store(),path,self.features(layer),self.key(layer),
                str(int(layer.geometryType())),layer.crs().authid(),self._layer_schema(layer))
            self.layer_selected()
            self.refresh_counts(result['dataset_id'])
            self.toast('Tracking history imported — click START to resume')
            QMessageBox.information(self.iface.mainWindow(),'Tracking Import Complete',
                '{}\n\nNow click START / RESUME.\nExisting GIS layer is not edited by this operation.\n'
                'Backup of local SQLite: {}'.format(result['result'],db_backup))
        except Exception as exc:self.error('Tracking ZIP import refused: '+str(exc))

    def link_maintained_output(self,operation):
        """Strict verified external output linking: one-to-one by unique attributes,
        geometrically plausible; removed rows only when proven duplicate extras.
        Cannot recover history if all geometry, IDs, and identifying attrs changed.
        """
        layer=self.chosen_layer()
        if not self._alive(layer) or not self._saved_layer_or_raw(layer):return
        if self.layer is not layer or not self.dataset:
            self.error('Start / Resume on the ORIGINAL tracked source layer before linking a fixed/cleaned output.')
            return
        choices=[lyr for lyr in QgsProject.instance().mapLayers().values()
                 if isinstance(lyr,QgsVectorLayer) and lyr.isValid() and lyr is not layer
                 and not lyr.customProperty('ett_overlay',False)]
        names=[lyr.name()+'  ['+lyr.id()[:8]+']' for lyr in choices]
        if not names:self.error('Load the externally fixed/cleaned output layer in QGIS first');return
        picked,ok=QInputDialog.getItem(self.iface.mainWindow(),'Link Cleaned/Fixed Output',
            'Choose OUTPUT layer (the selected layer is the tracked original):',names,0,False)
        if not ok:return
        output=choices[names.index(picked)]
        if not self._saved_layer_or_raw(layer):return
        try:
            if output.isEditable() and output.isModified():raise ValueError('Save output layer edits first')
            if layer.crs()!=output.crs() or layer.geometryType()!=output.geometryType():
                raise ValueError('Output CRS or geometry family differs from the tracked source')
            if self._layer_schema(layer)!=self._layer_schema(output):
                raise ValueError('Output fields/types differ. Identifiable attributes are needed for safe linking.')
            prev=self.store().snapshots(self.dataset)
            old_by_attrs=defaultdict(list)
            for fid,r in prev.items():old_by_attrs[r['ah']].append(fid)
            new_records=self.features(output)
            if len(new_records)>len(prev):raise ValueError('Output has additional features; possible split/merge requires manual mapping')
            new_by_attrs=defaultdict(list)
            for fid,wkb,attrs in new_records:new_by_attrs[sig(wkb,attrs)[1]].append(fid)
            # Identifier-quality requirement: attrs must distinguish features.
            if any(len(v)!=1 for v in old_by_attrs.values()) or any(len(v)!=1 for v in new_by_attrs.values()):
                raise ValueError('Attributes are not unique. External output cannot be linked safely without a persistent ID; use plugin-controlled fix/remove instead.')
            if not set(new_by_attrs).issubset(old_by_attrs):
                raise ValueError('Some output attributes cannot be traced to old source features')
            match={new_by_attrs[ah][0]:old_by_attrs[ah][0] for ah in new_by_attrs}
            old_links=self.store().links(self.dataset);old_status=self.store().status(self.dataset)
            new_by_key={key:(wkb,attrs) for key,wkb,attrs in new_records}
            removed=set(prev)-set(match.values())
            if operation=='REPAIR_ONLY' and removed:
                raise ValueError('Fix output drops some features; one-to-many/removed geometry needs manual lineage review')
            forced_units={};pins={}
            for newkey,oldkey in match.items():
                oldgeom=QgsGeometry();oldgeom.fromWkb(bytes(prev[oldkey]['geom'] or b''))
                newgeom=QgsGeometry();newgeom.fromWkb(new_by_key[newkey][0])
                if oldgeom.isNull() or newgeom.isNull() or not oldgeom.boundingBox().intersects(newgeom.boundingBox()):
                    raise ValueError('Output feature moved outside original envelope (FID {}); mapping is not verified'.format(newkey))
                for u in old_links.get(oldkey,()):pins[u]=old_status.get(u,'not_processed')
            if operation=='DEDUPLICATE_ONLY':
                if not removed:raise ValueError('Output removed no features; no duplicate cleanup to link')
                for oldkey in removed:
                    oldg=QgsGeometry();oldg.fromWkb(bytes(prev[oldkey]['geom'] or b''))
                    gh=self._geometry_signature(oldg)
                    valid=[]
                    for newk,oldk in match.items():
                        ng=QgsGeometry();ng.fromWkb(new_by_key[newk][0])
                        if self._geometry_signature(ng)==gh:valid.append((newk,oldk))
                    if len(valid)!=1:raise ValueError('Deleted feature {} is not verified as duplicate of one keeper'.format(oldkey))
                    newk,oldk=valid[0]
                    candidates=[(old_status.get(u,'not_processed'),u) for u in old_links.get(oldkey,())]
                    candidates +=[(old_status.get(u,'not_processed'),u) for u in old_links.get(oldk,())]
                    state,canonical=max(candidates,key=lambda x:('not_processed','reviewed','edited').index(x[0]))
                    forced_units[newk]={canonical};pins[canonical]=state
            answer=QMessageBox.question(self.iface.mainWindow(),'Confirm Verified Output Link',
                'Link output {} to saved tracking history?\nFeatures: {} → {}\n'
                'All surviving features match UNIQUE stored attributes and overlapping locations.\n'
                'Original raw baseline will not change. Saved status will be pinned during maintenance.\n'
                'Confirm only if this output was generated from the tracked source.'.format(
                    output.name(),len(prev),len(new_records)),
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
            if answer!=QMessageBox.StandardButton.Yes:return
            target_key=self.key(output)
            if self.store().find(target_key) not in (None,self.dataset):
                raise ValueError('Output already has unrelated tracking data')
            backup=self._create_maintenance_backup(layer)
            maintenance={'operation':operation,'forced_matches':match,'forced_units':forced_units,
                'pins':pins,'affected_old':set(prev),'affected_current':set(match)}
            self.store().reconcile(self.dataset,new_records,maintenance=maintenance)
            with self.store().db:
                self.store().db.execute('UPDATE datasets SET source=?,name=? WHERE id=?',
                    (target_key,output.name(),self.dataset))
            self.stop()
            idx=self.layer_combo.findData(output.id())
            if idx>=0:self.layer_combo.setCurrentIndex(idx)
            self.layer_selected()
            self.toast('Verified cleaned layer linked — Start / Resume to continue')
            QMessageBox.information(self.iface.mainWindow(),'Linked to Tracking',
                'Output linked. Click START to resume.\nOriginal file preserved.\nBackup: '+backup)
        except Exception as exc:self.error('Cannot automatically link this output safely: '+str(exc))

    def export_recovery_candidate(self):
        """Optional, non-destructive export for a narrowly verified FID-shift case."""
        layer=self.chosen_layer()
        if not self._alive(layer) or not layer.isValid():self.error('Select a valid tracked layer');return
        if self.layer is not None:
            self.error('Save any edits and STOP tracking before exporting a recovery candidate.');return
        if layer.isEditable() and layer.isModified():self.error('Save or roll back unsaved edits first.');return
        dataset=self.store().find(self.key(layer))
        if not dataset:self.error('No local tracking history for the selected layer.');return
        try:
            from .recovery import plan_recovery,export_recovery_candidate
            plan=plan_recovery(self.store(),dataset)
            text=('Recovery candidate only (local history will NOT be changed).\n\n'
                  'Exact baseline matches: {}\nWrong exact-content identities: {}\n'
                  'Estimated processed after recovery: {}\nSuspect commit UTC: {}\n'
                  'Events excluded from shift credit: {}\nDeletion records marked restored in the candidate: {}\n\n'
                  'Unique unchanged attributes are identity evidence, not proof. Earlier split/merge history may need QC review. '
                  'Import only in a clean profile with the matching GIS file. Keep the original tracking ZIP.').format(
                      plan['exact_count'],plan['wrong_exact'],plan['estimated_processed'],plan['commit'],len(plan['event_ids']),len(plan['restored']))
            if QMessageBox.question(self.iface.mainWindow(),'Review Recovery Candidate',text)!=QMessageBox.StandardButton.Yes:return
            proposed=str(Path(default_zip(layer.source())).with_name(Path(default_zip(layer.source())).stem+'_RECOVERY_CANDIDATE.zip'))
            path,_=QFileDialog.getSaveFileName(self.iface.mainWindow(),'Export Recovery Candidate',proposed,'Tracking ZIP (*.zip)')
            if not path:return
            if not path.lower().endswith('.zip'):path+='.zip'
            if os.path.exists(path):raise ValueError('Choose a new filename; recovery never replaces an existing ZIP.')
            export_recovery_candidate(self.store(),dataset,self.features(layer),layer.source(),str(int(layer.geometryType())),layer.crs().authid(),self._layer_schema(layer),path)
            QMessageBox.information(self.iface.mainWindow(),'Recovery Candidate Exported','Original tracking history unchanged. Review the candidate in a clean QGIS profile.\n'+path)
        except Exception as exc:self.error('Recovery candidate refused: '+str(exc))

    def options_dialog(self):
        options=['View tracked tiles','Customize tracking outline colors','Backup SQLite history','Import previous Beta tracking history','Set Google Earth Pro executable','Toggle tracking outline visibility','Show tracking database location','Export Tracking Data ZIP','Import Tracking Data ZIP','Topology Tab — Open Quality Checker','Link External Fixed Output to Tracking','Link External Deduplicated Output to Tracking','Repair Tracking History — Export Candidate ZIP']
        item,ok=QInputDialog.getItem(self.iface.mainWindow(),'Tracking Settings','Action',options,0,False)
        if not ok:return
        if item==options[0]:self.tiles_summary()
        elif item==options[1]:self.choose_colors()
        elif item==options[2]:
            dest,_=QFileDialog.getSaveFileName(self.iface.mainWindow(),'Backup SQLite','edit_tracking_backup.sqlite','SQLite (*.sqlite)')
            if dest:self.store().backup(dest);self.toast('SQLite backed up')
        elif item==options[3]:
            file,_=QFileDialog.getOpenFileName(self.iface.mainWindow(),'Open old beta tracking.sqlite',os.path.expanduser('~'),'SQLite (*.sqlite *.db);;All files (*)')
            if file:
                try:
                    total=import_beta3(self.store(),file)
                    self.toast('{} old tracked datasets imported'.format(total))
                    self.layer_selected()
                except Exception as exc:self.error('Import was not completed: '+str(exc))
        elif item==options[4]:
            f,_=QFileDialog.getOpenFileName(self.iface.mainWindow(),'Google Earth Pro executable',os.path.expanduser('~'),'Executable (*.exe);;All files (*)')
            if f:self.config.setValue('ETT_v203/earth_path',f)
        elif item==options[5]:
            if self.overlay:
                node=QgsProject.instance().layerTreeRoot().findLayer(self.overlay_layer_id) if self.overlay_layer_id else None
                if node:node.setItemVisibilityChecked(not node.itemVisibilityChecked())
        elif item=='Export Tracking Data ZIP':self.export_tracking_data()
        elif item=='Import Tracking Data ZIP':self.import_tracking_data()
        elif item=='Topology Tab — Open Quality Checker':self.open_dashboard();self.tabs.setCurrentIndex(1)
        elif item=='Link External Fixed Output to Tracking':self.link_maintained_output('REPAIR_ONLY')
        elif item=='Link External Deduplicated Output to Tracking':self.link_maintained_output('DEDUPLICATE_ONLY')
        elif item=='Repair Tracking History — Export Candidate ZIP':self.export_recovery_candidate()
        else:QMessageBox.information(self.iface.mainWindow(),'SQLite history',self.store().path)

    def earth_path(self):
        manual=self.config.value('ETT_v203/earth_path','',type=str)
        if os.path.isfile(manual):return manual
        for env in ('PROGRAMFILES','PROGRAMFILES(X86)'):
            path=os.path.join(os.environ.get(env,''),'Google','Google Earth Pro','client','googleearth.exe')
            if os.path.isfile(path):return path
        return shutil.which('googleearth') or shutil.which('googleearth-pro')

    def earth_click(self):
        if not self.earth_tool:
            self.earth_tool=QgsMapToolEmitPoint(self.canvas)
            self.earth_tool.canvasClicked.connect(self.earth_send)
        if self.canvas.mapTool()!=self.earth_tool:self.previous_tool=self.canvas.mapTool()
        self.canvas.setMapTool(self.earth_tool)
        self.toast('🌍 Click a location on the map (vector or raster)')

    def earth_send(self,point,*args):
        try:
            exe=self.earth_path()
            if not exe:self.error('Google Earth Pro not found; set its executable in Settings');return
            transform=QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(),
                QgsCoordinateReferenceSystem('EPSG:4326'),QgsProject.instance())
            lonlat=transform.transform(point)
            folder=os.path.join(QgsApplication.qgisSettingsDirPath(),'edit_tracking_v203','earth')
            os.makedirs(folder,exist_ok=True)
            path=os.path.join(folder,'location_'+uuid.uuid4().hex[:8]+'.kml')
            kml='<?xml version="1.0"?><kml xmlns="http://www.opengis.net/kml/2.2"><Placemark><name>QGIS Location</name><Point><coordinates>{:.8f},{:.8f},0</coordinates></Point></Placemark></kml>'.format(lonlat.x(),lonlat.y())
            with open(path,'w',encoding='utf-8') as f:f.write(kml)
            exe=os.path.abspath(exe)
            if not os.path.isfile(exe):raise ValueError('Google Earth executable is not a file')
            result=QProcess.startDetached(exe,[path])
            if not (result[0] if isinstance(result,tuple) else result):
                raise RuntimeError('Google Earth process could not be started')
            self.toast('Google Earth launch requested (check application window)')
        except Exception as exc:self.error('Google Earth error: '+str(exc))
        finally:
            if self.previous_tool and self.canvas.mapTool()==self.earth_tool:
                self.canvas.setMapTool(self.previous_tool)

    # --------------------------------------------------------------
    # READ-ONLY / transparent / per-feature updated status overlay
    # --------------------------------------------------------------
    def remove_overlay(self,remove_from_project=True):
        """Remove by cached ID; NEVER call id() on a deleted SIP layer wrapper."""
        ident=self.overlay_layer_id
        self.overlay_layer_id=None
        self.overlay=None
        self.overlay_ids.clear();self.overlay_geometry.clear();self.overlay_colors.clear()
        if not remove_from_project or not ident or self._shutting_down:return
        if self._removing_overlay:return
        self._removing_overlay=True
        try:
            project=QgsProject.instance()
            if project.mapLayer(ident) is not None:
                project.removeMapLayer(ident)
        except (RuntimeError,ReferenceError) as exc:self._log_error('Overlay already removed',exc)
        finally:self._removing_overlay=False

    def set_overlay_renderer(self):
        if not self.overlay:return
        t=self.layer.geometryType()
        colors=[('processed',self.config.value('ETT_v203/processed','#20bb92',type=str)),
                ('not_processed',self.config.value('ETT_v203/remaining','#df666d',type=str)),
                ('reviewed',self.config.value('ETT_v203/processed','#20bb92',type=str))]
        cats=[]
        for status,color in colors:
            if t==Qgis.GeometryType.Polygon:
                # polygon interior is completely empty; imagery visible through it.
                symbol=QgsFillSymbol.createSimple({'style':'no','outline_style':'solid',
                    'outline_color':color,'outline_width':'0.45','outline_width_unit':'MM'})
            elif t==Qgis.GeometryType.Line:
                symbol=QgsLineSymbol.createSimple({'line_color':color,'line_width':'0.55'})
            else:symbol=QgsMarkerSymbol.createSimple({'color':color,'outline_color':'#222222','size':'2.2'})
            cats.append(QgsRendererCategory(status,symbol,status.replace('_',' ').title()))
        self.overlay.setRenderer(QgsCategorizedSymbolRenderer('ett_status',cats))
        self.overlay.triggerRepaint()

    def _tracking_overlay_statuses(self):
        """Reviewed is styled separately while total processed remains edited+reviewed."""
        if not self.dataset:return {}
        states=self.store().status(self.dataset)
        result={}
        for key,units in self.store().links(self.dataset).items():
            values={states.get(u) for u in units}
            if 'edited' in values:result[key]='processed'
            elif 'reviewed' in values:result[key]='reviewed'
            else:result[key]='not_processed'
        return result

    def overlay_uri(self):
        if not self.layer:return None
        display=QgsWkbTypes.displayString(self.layer.wkbType())
        if self.layer.geometryType()==Qgis.GeometryType.Polygon:display='MultiPolygon'
        if not display or display=='Unknown':
            display={Qgis.GeometryType.Polygon:'Polygon',Qgis.GeometryType.Line:'LineString',
                     Qgis.GeometryType.Point:'Point'}.get(self.layer.geometryType(),'Polygon')
        return '{}?crs={}'.format(display,self.layer.crs().authid() or 'EPSG:4326')

    def _outline_geometry(self,geometry):
        if not geometry or geometry.isNull() or geometry.isEmpty():return None
        try:
            g=QgsGeometry(geometry)
            if self.layer.geometryType()==Qgis.GeometryType.Polygon:
                def polygon_parts(item):
                    if item.isEmpty():return []
                    if QgsWkbTypes.flatType(item.wkbType())==Qgis.WkbType.GeometryCollection:
                        return [part for member in item.asGeometryCollection() for part in polygon_parts(member)]
                    if item.type()!=Qgis.GeometryType.Polygon:return []
                    return item.asMultiPolygon() if item.isMultipart() else [item.asPolygon()]
                parts=[part for part in polygon_parts(g) if part and part[0]]
                if not parts:return None
                # XY-only visualization, never replace the source geometry.
                g=QgsGeometry.fromMultiPolygonXY(parts)
            if g.isEmpty() or nonfinite_vertices(g):return None
            return g
        except Exception:return None

    def build_overlay(self):
        self.remove_overlay()
        if not self.layer:return
        overlay=QgsVectorLayer(self.overlay_uri(),'ETT — Tracking Outlines [VIEW ONLY]','memory')
        if not overlay.isValid():
            self.error('Could not create a tracking overlay layer');return
        overlay.setCustomProperty('ett_overlay',True)
        overlay.dataProvider().addAttributes([QgsField('ett_status',QMetaType.Type.QString)])
        overlay.updateFields()
        self.overlay=overlay
        self.overlay_layer_id=overlay.id()
        self.set_overlay_renderer()
        status=self._tracking_overlay_statuses()
        batch=[];keys=[]
        def submit():
            if not batch:return
            success,created=overlay.dataProvider().addFeatures(batch)
            if success:
                for key,item in zip(keys,created):
                    self.overlay_ids[key]=item.id()
                    self.overlay_geometry[key]=bytes(item.geometry().asWkb())
                    self.overlay_colors[key]=item.attribute('ett_status')
            batch.clear();keys.clear()
        for f in self.layer.getFeatures():
            geom=self._outline_geometry(f.geometry())
            if geom is None:continue
            feature=QgsFeature(overlay.fields());feature.setGeometry(geom)
            key=str(f.id());feature.setAttributes([status.get(key,'not_processed')])
            batch.append(feature);keys.append(key)
            if len(batch)>=700:submit()
        submit()
        overlay.updateExtents()
        # Fail closed if read-only cannot be enforced; do not expose editable overlay.
        if not overlay.setReadOnly(True):
            self.overlay=None;self.overlay_layer_id=None
            self.error('Cannot mark status overlay read-only; overlay was not added')
            return
        QgsProject.instance().addMapLayer(overlay,False)
        QgsProject.instance().layerTreeRoot().insertLayer(0,overlay)
        self.iface.setActiveLayer(self.layer)
        self.canvas.refresh()

    def _upsert_overlay_feature(self,key,geometry,status):
        if not self.overlay:return False
        geometry=self._outline_geometry(geometry)
        if geometry is None:
            self._remove_overlay_key(key);return True
        provider=self.overlay.dataProvider()
        wkb=bytes(geometry.asWkb())
        fid=self.overlay_ids.get(key)
        if fid is None:
            f=QgsFeature(self.overlay.fields());f.setGeometry(geometry);f.setAttributes([status])
            ok,created=provider.addFeatures([f])
            if ok and created:
                self.overlay_ids[key]=created[0].id();self.overlay_geometry[key]=wkb;self.overlay_colors[key]=status
                return True
            return False
        changed=False
        if self.overlay_geometry.get(key)!=wkb:
            if not provider.changeGeometryValues({fid:geometry}):
                self._remove_overlay_key(key);return False
            changed=True
            self.overlay_geometry[key]=wkb
        if self.overlay_colors.get(key)!=status:
            provider.changeAttributeValues({fid:{0:status}})
            self.overlay_colors[key]=status
            changed=True
        return changed

    def _remove_overlay_key(self,key):
        fid=self.overlay_ids.pop(key,None)
        if fid is not None and self.overlay:
            self.overlay.dataProvider().deleteFeatures([fid])
        self.overlay_geometry.pop(key,None);self.overlay_colors.pop(key,None)

    def sync_overlay_status(self):
        if not self.overlay:return
        statuses=self._tracking_overlay_statuses()
        changes={}
        for key,fid in self.overlay_ids.items():
            status=statuses.get(key,'not_processed')
            if status!=self.overlay_colors.get(key):
                changes[fid]={0:status};self.overlay_colors[key]=status
        if changes:self.overlay.dataProvider().changeAttributeValues(changes);self.overlay.triggerRepaint()

    def sync_overlay(self,current=None):
        if not self.overlay or not self.layer:return
        if current is None:current=self.features(self.layer)
        status=self._tracking_overlay_statuses()
        appeared=set()
        for key,wkb,attrs in current:
            appeared.add(key)
            if not wkb:self._remove_overlay_key(key);continue
            geom=QgsGeometry();geom.fromWkb(wkb)
            self._upsert_overlay_feature(key,geom,status.get(key,'not_processed'))
        for key in set(self.overlay_ids)-appeared:self._remove_overlay_key(key)
        self.overlay.updateExtents();self.overlay.triggerRepaint();self.canvas.refresh()


# Beta 15 production-first implementation. History is supplementary.
class EditTrackingTools(EditTrackingTools):
    def start(self):
        layer=self.chosen_layer()
        if not layer or not layer.isValid():self.error('Select a valid vector layer');return
        names=layer.fields().names()
        existing=STATUS in names and STAMP in names
        if not existing and layer.isEditable():self.error('Finish the current QGIS edit session before first initialization');return
        if self.layer is layer and self.connections:return
        if self.stop() is False:return
        self.layer=layer;self.layer_id=layer.id();self.dataset=None
        self._history_ok=False;self._macro=False;self._writing=False;self._review_previous={};self._deletion_status={};self._physical_pending=[]
        try:
            self.sync_production_fields(not existing)
        except Exception as exc:
            self._stop_core();self.error(str(exc));return
        self._original=layer.featureCount()
        try:
            store=self.store();source=self.key(layer);current=self.features(layer.dataProvider() if layer.isEditable() else layer)
            self.dataset=store.find(source)
            if not self.dataset:self.dataset=store.register(layer.name(),source,str(int(layer.geometryType())),layer.crs().authid(),current)
            saved=store.snapshots(self.dataset)
            self._original=len(store.baselines(self.dataset))
            self._history_ok=fingerprint([(k,bytes(r['geom'] or b''),r['attrs']) for k,r in saved.items()])==fingerprint(current)
            if self._history_ok and any(k not in saved or sig(g,a)[:2]!=(saved[k]['gh'],saved[k]['ah']) for k,g,a in current):store.relink_exact(self.dataset,source,current)
        except Exception as exc:self._log_error('Optional history',exc);self._history_ok=False
        self.connect_signals(layer)
        self.set_overlay_renderer();self.iface.setActiveLayer(layer);self.update_tracking_indicator(True)
        self.start_btn.setText("▶ Resume")
        self.refresh_counts();self.toast('Tracking active' if self._history_ok else 'Tracking active; historical QC unavailable')

    def stop(self):
        if self._shutting_down:return False
        if self.commit_timer.isActive() and self._alive(self.layer):
            self.commit_timer.stop()
            try:self.confirm_save()
            except Exception as exc:self._log_error('Final commit on stop',exc)
        self._stop_core()
        return True

    def layer_selected(self,*args):
        try:super().layer_selected(*args)
        except Exception as exc:self._log_error("Optional history on selection",exc)
        layer=self.chosen_layer()
        self.start_btn.setEnabled(not self.layer_id and layer is not None)
        if getattr(self,"backup_controller",None):self.backup_controller.select_layer(layer)
        if layer is None:self.toast("Select a layer to start tracking or backup")
        if layer and all(n in layer.fields().names() for n in (STATUS,STAMP)):
            self.start_btn.setText('▶ Resume')
            self.refresh_counts()
        else:self.start_btn.setText('▶ Start')

    def sync_production_fields(self,initialize=False):
        layer=self.layer
        provider=layer.dataProvider();names=layer.fields().names()
        missing=[n for n in (STATUS,STAMP) if n not in names]
        if missing and initialize:
            if QMessageBox.question(self.iface.mainWindow(),'Initialize production fields','Add missing production fields to the source layer?')!=QMessageBox.StandardButton.Yes:raise RuntimeError('Initialization cancelled')
            if not provider.addAttributes([QgsField(n,QMetaType.Type.Int) if n==STATUS else QgsField(n,QMetaType.Type.QString,len=19) for n in missing]):raise RuntimeError('Provider rejected fields')
            layer.updateFields()
        si=layer.fields().indexFromName(STATUS);ti=layer.fields().indexFromName(STAMP)
        if si<0 or ti<0 or layer.fields()[si].type()!=QMetaType.Type.Int or layer.fields()[ti].type()!=QMetaType.Type.QString:raise RuntimeError('Incompatible tracking fields')
        if not initialize:return
        changes={f.id():{si:0,ti:None} for f in layer.getFeatures() if f[si] not in (0,1)}
        if changes and not provider.changeAttributeValues(changes):raise RuntimeError('Initialization failed')
        layer.triggerRepaint()

    def connect_signals(self,layer):
        super().connect_signals(layer)
        for name,handler in [('editCommandStarted',self._command_start),('editCommandEnded',self._command_end),('editCommandDestroyed',self._command_end)]:
            signal=getattr(layer,name);signal.connect(handler);self.connections.append((signal,handler))

    def _command_start(self,text):
        self._macro=True;self._command_text=str(text).lower()
    def _command_end(self,*args):
        self._macro=False;self.live_timer.start(0)
    def _write_status(self,fid,status,stamp=None):
        if self._writing:return
        layer=self.layer;f=layer.getFeature(int(fid))
        if not f.isValid():return
        si=layer.fields().indexFromName(STATUS);ti=layer.fields().indexFromName(STAMP)
        self._writing=True
        try:
            if not layer.changeAttributeValue(int(fid),si,status):raise RuntimeError('Status write failed')
            if not layer.changeAttributeValue(int(fid),ti,stamp if status else None):raise RuntimeError('Timestamp write failed')
        finally:self._writing=False
    def modified(self,fid,*args):
        if self._writing:return
        if self._macro and self.manual_topology_maintenance_layer_id!=self.layer_id:
            self._write_status(fid,1,dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
        super().modified(fid,*args)
    def feature_added(self,fid,*args):
        if self._macro:
            raw='paste' in self._command_text
            self._write_status(fid,0 if raw else 1,dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
        super().feature_added(fid,*args)
    def attribute_modified(self,fid,index,*args):
        if self._writing:return
        if self.layer.fields()[index].name().lower() not in RESERVED:self.modified(fid)
        else:self.live_timer.start(120)
    def deletion_undo_index_changed(self,index):
        if self._history_ok:super().deletion_undo_index_changed(index)
        else:self.live_timer.start(120)
    def _legacy_before_commit(self,*args):
        if self._history_ok:
            try:super().before_commit(*args)
            except Exception as exc:self._history_ok=False;self._log_error('Optional history capture',exc)
    def confirm_save(self):
        if self._history_ok:super().confirm_save()
        self.refresh_counts()
    def production_edit_stopped(self):self.refresh_counts()
    def flush_live(self):self.refresh_counts()
    def sync_overlay(self,*args):pass
    def sync_overlay_status(self):pass
    def build_overlay(self):self.set_overlay_renderer()
    def set_overlay_renderer(self):
        if not self._alive(self.layer):return
        cats=[];t=self.layer.geometryType()
        for status,label,key,default in [(0,'Not Processed','remaining','#df666d'),(1,'Processed','processed','#20bb92')]:
            color=self.config.value('ETT_v203/'+key,default,type=str)
            if t==Qgis.GeometryType.Polygon:symbol=QgsFillSymbol.createSimple({'style':'no','outline_color':color,'outline_width':'0.45'})
            elif t==Qgis.GeometryType.Line:symbol=QgsLineSymbol.createSimple({'line_color':color,'line_width':'0.55'})
            else:symbol=QgsMarkerSymbol.createSimple({'color':color})
            cats.append(QgsRendererCategory(status,symbol,label))
        self.layer.setRenderer(QgsCategorizedSymbolRenderer(STATUS,cats));self.layer.triggerRepaint()
        self.iface.layerTreeView().refreshLayerSymbology(self.layer.id())
    def refresh_counts(self,dataset=None):
        if not self.connections or not self._alive(self.layer):return
        layer=self.layer
        if not layer or STATUS not in layer.fields().names():return
        total=processed=0
        for f in layer.getFeatures():
            total+=1;processed+=int(f[STATUS]==1)
        c={'original':getattr(self,'_original',total),'current':total,'remaining':total-processed,'processed':processed}
        for k,label in self.counts.items():label.setText(str(c[k]))
        self.progress.setText('{:.1f}% processed'.format(100*processed/total if total else 0))
        try:self._paint_deleted(sum(r["unit"].startswith("physical:") for r in self.store().deleted_features(self.dataset,True)) if self.dataset else None)
        except Exception:self._paint_deleted(None)
        self.measure()
    def measure(self,*args):
        layer=self.chosen_layer()
        if not layer or STATUS not in layer.fields().names():return
        kind=self.metric.currentData() or 'count';total=processed=0
        for f in layer.getFeatures():
            v=self._amount(layer,f,kind);total+=v;processed+=v if f[STATUS]==1 else 0
        self.measure_info.setText('Current: {:,.1f} | Processed: {:,.1f} | Remaining: {:,.1f}'.format(total,processed,total-processed))
    def _amount(self,layer,f,kind):
        if kind=='count':return 1
        da=QgsDistanceArea();da.setSourceCrs(layer.crs(),QgsProject.instance().transformContext());da.setEllipsoid('WGS84')
        try:return (da.measureArea(f.geometry()) if kind.startswith('area') else da.measureLength(f.geometry()))/{'area_m2':1,'area_ha':10000,'area_km2':1000000,'length_m':1,'length_km':1000}[kind]
        except Exception:return 0
    def apply_filter(self):
        layer=self.chosen_layer()
        if not layer or STAMP not in layer.fields().names():self.error('Choose tracked layer');return
        start=self.start_at.dateTime().toString('yyyy-MM-dd HH:mm:ss');end=self.end_at.dateTime().toString('yyyy-MM-dd HH:mm:ss')
        if end<=start:self.error('End must follow start');return
        self.last_report=[{'unit':str(f.id()),'feature':str(f.id()),'operation':'PROCESSED','edit_time':str(f[STAMP]),'commit_time':''} for f in layer.getFeatures() if f[STATUS]==1 and start<=str(f[STAMP])<end]
        self.filtered.setText('Total Filtered: {:,}'.format(len(self.last_report)))
    def _mark(self,mode):
        layer=self.layer
        if not self._alive(layer):self.error('Start tracking first');return
        ids=layer.selectedFeatureIds()
        if not ids:return
        if not layer.isEditable() and not layer.startEditing():self.error('Cannot enter edit mode');return
        layer.beginEditCommand(mode)
        try:
            for fid in ids:
                f=layer.getFeature(fid)
                if mode=='Review':
                    if f[STATUS]==1:continue
                    self._review_previous[fid]=True;self._write_status(fid,1,dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
                elif mode=='Reset' or self._review_previous.get(fid):
                    self._write_status(fid,0);self._review_previous.pop(fid,None)
            layer.endEditCommand()
        except Exception as exc:layer.destroyEditCommand();self.error(str(exc))
        self.refresh_counts()
    def mark_review(self):self._mark('Review')
    def unmark_review(self):self._mark('Unmark Review')
    def reset_status(self):self._mark('Reset')
    def show_deleted(self):
        super().show_deleted()

    def backup_settings(self):
        from .backup import BackupController
        if not getattr(self,'backup_controller',None):self.backup_controller=BackupController(self)
        self.backup_controller.settings()

    def cache_deletion_geometry(self,fid):
        super().cache_deletion_geometry(fid)
        if not hasattr(self,'_deletion_status'):self._deletion_status={}
        f=self.layer.getFeature(int(fid))
        if f.isValid():self._deletion_status[str(fid)]=int(f[STATUS]==1)

    def before_commit(self,*args):
        self._physical_pending=[]
        if self.dataset and self.layer:
            try:
                buffer=self.layer.editBuffer()
                ids=set(buffer.deletedFeatureIds()) if buffer else set()
                merged={str(k) for k,t in self.current_transfers()}
                for fid in ids:
                    key=str(fid)
                    if key in merged:continue
                    f=self.layer.dataProvider().getFeatures(QgsFeatureRequest().setFilterFid(fid))
                    old=next(f,None)
                    if old is None:continue
                    g=old.geometry();geom=bytes(g.asWkb()) if g and not g.isNull() else b''
                    attrs={field.name():str(v) for field,v in zip(self.layer.fields(),old.attributes())}
                    status=getattr(self,'_deletion_status',{}).get(key,int(old[STATUS]==1))
                    cached=self.deletion_cache.get(key)
                    if cached:
                        geom=cached[0];attrs.update(cached[1])
                    attrs[STATUS]=status
                    self._physical_pending.append((key,geom,attrs,status))
            except Exception as exc:self._log_error('Physical deletion capture',exc)
        self._legacy_before_commit(*args)

    def after_commit(self,*args):
        rows=getattr(self,'_physical_pending',[]);self._physical_pending=[]
        if rows and self.dataset:
            try:
                self.store().record_physical_deletions(self.dataset,rows)
                if self._alive(self.deleted_dialog):self.deleted_dialog.reload()
            except Exception as exc:self._log_error('Physical deletion persistence',exc);self.toast('Deletion history write failed')
        self._deletion_status={}
        super().after_commit(*args)

    def after_rollback(self,*args):
        self._physical_pending=[];self._deletion_status={}
        super().after_rollback(*args)
