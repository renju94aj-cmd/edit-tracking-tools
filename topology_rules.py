"""Topology UI presets and safety rules, independent of QGIS/Qt for testing.

Rule selection is geometry-aware, never inferred from the filename.
A 'gap' is only a candidate within an explicitly configured polygon coverage.
"""
POLY_BUILDINGS = ('null','invalid','duplicate','overlap','sliver','holes')
POLY_COVERAGE = POLY_BUILDINGS + ('gap','multipart')
LINE_NETWORK = ('null','invalid','duplicate','dangle','pseudo','undershoot','overshoot','crossing','short_line')
POINT_QUALITY = ('null','invalid','duplicate')
CROSS_RULES = {
    ('polygon','polygon'):('invalid','duplicate','overlap','outside_reference'),
    ('line','line'):('invalid','duplicate','crossing','undershoot','overshoot'),
    ('point','point'):('invalid','duplicate'),
    ('point','polygon'):('invalid','outside_reference'),
    ('line','polygon'):('invalid','outside_reference'),
    ('polygon','line'):('invalid','crossing'),
    ('point','line'):('invalid','outside_reference'),
    ('line','point'):('invalid','outside_reference'),
}
LABELS = {
    'null':'NULL Geometry','invalid':'Invalid Geometry','duplicate':'Duplicates',
    'overlap':'Overlaps','sliver':'Slivers','holes':'Polygon Holes','gap':'Polygon Gaps',
    'multipart':'Multipart','dangle':'Dangles','pseudo':'Pseudo Nodes','undershoot':'Undershoots',
    'overshoot':'Overshoots','crossing':'Line Crossings','short_line':'Short Lines',
    'outside_reference':'Outside Reference','missing':'Deleted / Missing'
}
COLORS = {
    'null':'#64748b','invalid':'#f05a28','duplicate':'#a855f7',
    'overlap':'#e11d48','sliver':'#f59e0b','holes':'#f97316','gap':'#dc2626',
    'multipart':'#2563eb','dangle':'#ef4444','pseudo':'#06b6d4','undershoot':'#eab308',
    'overshoot':'#f97316','crossing':'#ec4899','short_line':'#3b82f6',
    'outside_reference':'#db2777','missing':'#dc2626'
}

def kind_name(geometry_type):
    """Accept string or integer QGIS Qgis.GeometryType value (0=point, 1=line, 2=polygon)."""
    value = str(geometry_type).lower().split('.')[-1]
    if value in ('0','point','pointgeometry'): return 'point'
    if value in ('1','line','linegeometry'): return 'line'
    if value in ('2','polygon','polygongeometry'): return 'polygon'
    return 'unknown'

def compatible_rules(kind_a, kind_b=None, coverage=False):
    if kind_b is not None:
        return CROSS_RULES.get((kind_a,kind_b),())
    if kind_a=='polygon':return POLY_COVERAGE if coverage else POLY_BUILDINGS + ('multipart',)
    if kind_a=='line':return LINE_NETWORK
    if kind_a=='point':return POINT_QUALITY
    return ()

def display_count(count):
    if count is None:return '—','unknown'
    return str(count), ('green' if count==0 else 'red')

# QGIS-style precision; area thresholds expressed in square metres for ETT.
DEFAULT_THRESHOLDS={'sliver_area':4.0,'sliver_ratio':0.16,'endpoint_tolerance':0.5,
                    'short_length':1.0,'gap_min_area':0.0,'gap_max_area':0.0,'gap_precision':0,'gap_width':0.50}
def gap_area_allowed(area,minimum,maximum):
    return area>0 and area>=minimum and (maximum==0 or area<=maximum)
