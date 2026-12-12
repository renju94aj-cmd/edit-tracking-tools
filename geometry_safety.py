"""Non-destructive checks for geometry queued in a QGIS edit buffer."""
import math


def nonfinite_vertices(geometry, require_z=False, require_m=False):
    bad=[]
    for i, p in enumerate(geometry.vertices()):
        values=[p.x(),p.y()]
        if require_z: values.append(p.z())
        if require_m: values.append(p.m())
        if not all(math.isfinite(v) for v in values): bad.append(i)
    return bad


def validate_for_layer(geometry, layer):
    from qgis.core import QgsWkbTypes
    if geometry is None or geometry.isNull() or geometry.isEmpty():
        raise ValueError('Empty geometry is not a valid repair result')
    target=layer.wkbType()
    actual=geometry.wkbType()
    if QgsWkbTypes.geometryType(actual)!=layer.geometryType():
        raise ValueError('Repair changes geometry family')
    if QgsWkbTypes.hasZ(target)!=QgsWkbTypes.hasZ(actual) or QgsWkbTypes.hasM(target)!=QgsWkbTypes.hasM(actual):
        raise ValueError('Repair changes Z/M dimensionality; use manual editing')
    if not QgsWkbTypes.isMultiType(target) and geometry.isMultipart():
        raise ValueError('Multipart repair cannot safely replace single-part geometry')
    bad=nonfinite_vertices(geometry,QgsWkbTypes.hasZ(target),QgsWkbTypes.hasM(target))
    if bad: raise ValueError('Non-finite coordinates at vertex indices '+str(bad[:20]))
    if not geometry.isGeosValid(): raise ValueError('Geometry is still invalid')
    return geometry
