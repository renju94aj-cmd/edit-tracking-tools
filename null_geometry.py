"""Independent NULL/empty geometry counter and status palette helpers."""


def is_null_geometry(feature):
    """Match the Remove NULL Geometry action; exclude deleted/invalid records."""
    if feature is None or not feature.isValid():
        return False
    if not feature.hasGeometry():
        return True
    geometry = feature.geometry()
    return geometry is None or geometry.isNull() or geometry.isEmpty()


class NullGeometryIndex:
    """Incremental feature ID cache; does not modify GIS data."""
    def __init__(self):
        self.layer_id = None
        self.ids = set()
        self.ready = False

    def clear(self):
        self.layer_id = None
        self.ids.clear()
        self.ready = False

    def rebuild(self, layer_id, features):
        self.ids = {str(f.id()) for f in features if is_null_geometry(f)}
        self.layer_id = layer_id
        self.ready = True
        return len(self.ids)

    def update(self, fid, feature):
        key = str(fid)
        if is_null_geometry(feature):
            self.ids.add(key)
        else:
            self.ids.discard(key)
        return len(self.ids)

    def delete(self, fid):
        self.ids.discard(str(fid))
        return len(self.ids)

    @property
    def count(self):
        return len(self.ids) if self.ready else None


def status_for_count(count):
    if count is None:
        return '—', 'unknown'
    return '{:,}'.format(count), ('green' if count == 0 else 'red')
