"""QGIS loads this existing plugin ID as edit_tracking_tools."""
def classFactory(iface):
    from .plugin import EditTrackingTools
    return EditTrackingTools(iface)
