"""Optional one-way, non-destructive Beta 3 -> Beta 4 SQLite importer.

The original pre-v2.0.3 database stays untouched. Migration can be invoked only
when the v2.0.3 database has no datasets yet. Schema detection fails closed.
"""
import os
import sqlite3
import datetime as dt


def _normalize_timestamp(text):
    if not text:return None
    try:
        d=dt.datetime.fromisoformat(text.replace('Z','+00:00'))
        if d.tzinfo is None:return None  # do not invent timezone for old naive timestamps
        return d.astimezone(dt.timezone.utc).isoformat(timespec='microseconds')
    except (ValueError,TypeError):
        return None


def import_beta3(target, legacy_path):
    if not os.path.isfile(legacy_path):raise ValueError('Old tracking database does not exist')
    if os.path.samefile(target.path, legacy_path):raise ValueError('Source and destination databases are the same')
    if target.all_datasets():raise ValueError('Target tracking database already contains datasets')
    source=sqlite3.connect(legacy_path)
    source.row_factory=sqlite3.Row
    try:
        required={
            'datasets':{'id','name','geom_type','crs','created_at'},
            'aliases':{'source_key','dataset_id'},
            'baseline':{'dataset_id','unit_id','geom','attrs','geom_hash','attr_hash'},
            'states':{'dataset_id','feature_key','geom','attrs','geom_hash','attr_hash'},
            'relations':{'dataset_id','feature_key','unit_id'},
            'reviews':{'dataset_id','unit_id'},
            'events':{'event_id','dataset_id','unit_id','feature_key','operation','edit_time','saved_time'},
        }
        for table,fields in required.items():
            cols={r[1] for r in source.execute('PRAGMA table_info('+table+')')}
            if not fields <= cols:raise ValueError('Unrecognized previous database schema: '+table)
        originals=list(source.execute('SELECT * FROM datasets'))
        if not originals:raise ValueError('Old database has no registered tracking history')
        alias=dict(source.execute('SELECT dataset_id,source_key FROM aliases'))
        with target.db:
            for x in originals:
                target.db.execute('INSERT INTO datasets VALUES (?,?,?,?,?,?)',
                    (x['id'],x['name'],alias.get(x['id'],'imported::'+x['id']),x['geom_type'],x['crs'],x['created_at']))
            for x in source.execute('SELECT * FROM baseline'):
                target.db.execute('INSERT INTO baseline VALUES (?,?,?,?,?,?)',
                    (x['dataset_id'],x['unit_id'],x['geom'],x['attrs'],x['geom_hash'],x['attr_hash']))
            for x in source.execute('SELECT * FROM states'):
                target.db.execute('INSERT INTO state VALUES (?,?,?,?,?,?)',
                    (x['dataset_id'],x['feature_key'],x['geom'],x['attrs'],x['geom_hash'],x['attr_hash']))
            for x in source.execute('SELECT * FROM relations'):
                target.db.execute('INSERT INTO lineage VALUES (?,?,?)',
                    (x['dataset_id'],x['feature_key'],x['unit_id']))
            for x in source.execute('SELECT * FROM reviews'):
                target.db.execute('INSERT OR IGNORE INTO reviews VALUES (?,?)',(x['dataset_id'],x['unit_id']))
            legacy_tables={x[0] for x in source.execute('SELECT name FROM sqlite_master WHERE type="table"')}
            if 'status_resets' in legacy_tables:
                for x in source.execute('SELECT * FROM status_resets'):
                    target.db.execute('INSERT OR IGNORE INTO overrides VALUES (?,?)',(x['dataset_id'],x['unit_id']))
            for x in source.execute('SELECT * FROM events ORDER BY event_id'):
                # Keep old event ordering, which makes reset-before/after semantics stable.
                target.db.execute('INSERT INTO events(id,dataset,unit,feature,operation,edit_time,commit_time) VALUES (?,?,?,?,?,?,?)',
                    (x['event_id'],x['dataset_id'],x['unit_id'],x['feature_key'],x['operation'],
                     _normalize_timestamp(x['edit_time']),_normalize_timestamp(x['saved_time'])))
        return len(originals)
    finally:
        source.close()
