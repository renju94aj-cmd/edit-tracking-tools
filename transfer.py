"""Offline single-dataset tracking-only handover ZIP (NO shapefile bytes).

This module deliberately has no QGIS imports so that integrity, rename/FID
mapping, transaction and stale-history policies can be unit-tested separately.
"""
import collections
import datetime as dt
import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
from pathlib import Path
from contextlib import closing

from .store import Store, fingerprint, sig

FORMAT='ETT_TRACKING_HANDOVER'
MAX_SQLITE_BYTES=1024 * 1024 * 1024
DATASET_TABLES=('baseline','state','lineage','reviews','overrides','events','pins','deletion_reviews','hole_reviews','feature_deletions')

# Fixed schema statements: incoming SQLite cannot supply SQL identifiers.
TRANSFER_SQL = {
    'baseline': (('dataset', 'unit', 'geom', 'attrs', 'gh', 'ah'),
        'DELETE FROM baseline WHERE dataset<>?',
        'SELECT * FROM baseline WHERE dataset=?',
        'INSERT INTO baseline (dataset,unit,geom,attrs,gh,ah) VALUES (?,?,?,?,?,?)'),
    'state': (('dataset', 'feature', 'geom', 'attrs', 'gh', 'ah'),
        'DELETE FROM state WHERE dataset<>?',
        'SELECT * FROM state WHERE dataset=?',
        'INSERT INTO state (dataset,feature,geom,attrs,gh,ah) VALUES (?,?,?,?,?,?)'),
    'lineage': (('dataset', 'feature', 'unit'),
        'DELETE FROM lineage WHERE dataset<>?',
        'SELECT * FROM lineage WHERE dataset=?',
        'INSERT INTO lineage (dataset,feature,unit) VALUES (?,?,?)'),
    'reviews': (('dataset', 'unit'),
        'DELETE FROM reviews WHERE dataset<>?',
        'SELECT * FROM reviews WHERE dataset=?',
        'INSERT INTO reviews (dataset,unit) VALUES (?,?)'),
    'overrides': (('dataset', 'unit'),
        'DELETE FROM overrides WHERE dataset<>?',
        'SELECT * FROM overrides WHERE dataset=?',
        'INSERT INTO overrides (dataset,unit) VALUES (?,?)'),
    'events': (('dataset', 'unit', 'feature', 'operation', 'edit_time', 'commit_time'),
        'DELETE FROM events WHERE dataset<>?',
        'SELECT * FROM events WHERE dataset=?',
        'INSERT INTO events (dataset,unit,feature,operation,edit_time,commit_time) VALUES (?,?,?,?,?,?)'),
    'pins': (('dataset', 'unit', 'status', 'reason'),
        'DELETE FROM pins WHERE dataset<>?',
        'SELECT * FROM pins WHERE dataset=?',
        'INSERT INTO pins (dataset,unit,status,reason) VALUES (?,?,?,?)'),
    'deletion_reviews': (('dataset', 'unit', 'flag', 'time'),
        'DELETE FROM deletion_reviews WHERE dataset<>?',
        'SELECT * FROM deletion_reviews WHERE dataset=?',
        'INSERT INTO deletion_reviews (dataset,unit,flag,time) VALUES (?,?,?,?)'),
    'hole_reviews': (('dataset', 'parent_hash', 'hole_hash', 'reviewed_at'),
        'DELETE FROM hole_reviews WHERE dataset<>?',
        'SELECT * FROM hole_reviews WHERE dataset=?',
        'INSERT INTO hole_reviews (dataset,parent_hash,hole_hash,reviewed_at) VALUES (?,?,?,?)'),
    'feature_deletions': (('dataset', 'record', 'feature', 'geom', 'attrs', 'units', 'previous_status', 'operation', 'deleted_at', 'flag'),
        'DELETE FROM feature_deletions WHERE dataset<>?',
        'SELECT * FROM feature_deletions WHERE dataset=?',
        'INSERT INTO feature_deletions (dataset,record,feature,geom,attrs,units,previous_status,operation,deleted_at,flag) VALUES (?,?,?,?,?,?,?,?,?,?)'),
}


def sha256(content):
    return hashlib.sha256(content).hexdigest()


def schema_digest(fields):
    return sha256(json.dumps(list(fields),ensure_ascii=False,separators=(',',':')).encode('utf-8'))


def source_basename(source):
    return Path(str(source).split('|')[0]).stem


def default_zip(source):
    p=Path(str(source).split('|')[0])
    return str(p.with_name(p.stem+'_tracking.zip'))


def _saved_fingerprint(store,dataset):
    old=store.snapshots(dataset)
    return fingerprint([(k,bytes(r['geom'] or b''),r['attrs']) for k,r in old.items()])


def export_package(store,dataset,features,source,geomtype,crs,fields,destination):
    """Export a consistent single-dataset SQLite snapshot and manifest atomically."""
    data=store.db.execute('SELECT * FROM datasets WHERE id=?',(dataset,)).fetchone()
    if data is None:raise ValueError('Layer is not registered in tracking history')
    if data['geomtype']!=str(geomtype) or data['crs']!=str(crs):
        raise ValueError('GIS geometry type/CRS differs from saved tracking dataset')
    current=fingerprint(features)
    if current!=_saved_fingerprint(store,dataset):
        raise ValueError('GIS file differs from saved tracking history. Save / resume / reconcile before export.')
    destination=os.path.abspath(destination)
    folder=os.path.dirname(destination)
    os.makedirs(folder,exist_ok=True)
    fd,temp_sqlite=tempfile.mkstemp(suffix='.sqlite',prefix='.ett_snapshot_',dir=folder)
    os.close(fd)
    fd,temp_zip=tempfile.mkstemp(suffix='.zip',prefix='.ett_pending_',dir=folder)
    os.close(fd)
    try:
        store.backup(temp_sqlite)
        with closing(sqlite3.connect(temp_sqlite)) as db:
            for table in DATASET_TABLES:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                    db.execute(TRANSFER_SQL[table][1],(dataset,))
            db.execute('DELETE FROM datasets WHERE id<>?',(dataset,))
            db.commit()
            checkpoint=db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
            if checkpoint[0]:raise ValueError('Tracking snapshot WAL checkpoint busy')
            if db.execute('PRAGMA journal_mode=DELETE').fetchone()[0].lower()!='delete':
                raise ValueError('Could not finalize portable tracking snapshot')
            if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                raise ValueError('Tracking SQLite snapshot did not pass integrity check')
        with open(temp_sqlite,'rb') as h:payload=h.read()
        summary=store.summary(dataset)
        revision=store.db.execute('SELECT COALESCE(MAX(id),0) FROM events WHERE dataset=?',(dataset,)).fetchone()[0]
        manifest={'format':FORMAT,'format_version':1,'plugin_version':'2.1.2-beta13',
                  'dataset_id':dataset,'source_name':Path(str(source).split('|')[0]).name,
                  'geomtype':str(geomtype),'crs':str(crs),'feature_count':len(features),
                  'fields':list(fields),'schema_sha256':schema_digest(fields),
                  'content_sha256':current,'sqlite_sha256':sha256(payload),
                  'exported_at_utc':dt.datetime.now(dt.timezone.utc).isoformat(),
                  'revision':int(revision),'counts':{k:summary[k] for k in ('original','current','active','edited','reviewed','processed','remaining')}}
        with zipfile.ZipFile(temp_zip,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
            z.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2))
            z.writestr('tracking.sqlite',payload)
        with zipfile.ZipFile(temp_zip) as z:
            if z.testzip():raise ValueError('Tracking ZIP verification failed')
        os.replace(temp_zip,destination)
        return manifest
    finally:
        for path in (temp_sqlite,temp_zip,temp_sqlite+'-wal',temp_sqlite+'-shm'):
            try:os.remove(path)
            except FileNotFoundError:pass


def inspect_package(path):
    """Reject unsafe / oversized / tampered packages before SQLite is opened."""
    with zipfile.ZipFile(path,'r') as z:
        members=z.infolist()
        if len(members)!=2 or set(x.filename for x in members)!={'manifest.json','tracking.sqlite'}:
            raise ValueError('ZIP must contain only manifest.json and tracking.sqlite (no GIS files)')
        if any(x.file_size>MAX_SQLITE_BYTES or x.file_size<1 for x in members):
            raise ValueError('Tracking ZIP member size is invalid or too large')
        if z.testzip():raise ValueError('Tracking ZIP failed CRC verification')
        raw=z.read('manifest.json')
        if len(raw)>256*1024:raise ValueError('Tracking manifest too large')
        info=json.loads(raw.decode('utf-8'))
        if info.get('format')!=FORMAT or info.get('format_version')!=1:
            raise ValueError('Not a supported Edit Tracking Tools handover ZIP')
        payload=z.read('tracking.sqlite')
        if sha256(payload)!=info.get('sqlite_sha256'):
            raise ValueError('Tracking ZIP SHA-256 mismatch — corrupt or modified SQLite')
        if not payload.startswith(b'SQLite format 3\x00'):
            raise ValueError('Tracking ZIP does not contain a SQLite database')
        return info,payload


def _match_fids(saved,current):
    """Require 1:1 mapping by exact signature; permit duplicate keys only with unchanged FID.

    Refusing ambiguous equal-feature groups is safer than assigning another
    employee's reviewed/edited status to the wrong duplicated record.
    """
    a=collections.defaultdict(list);b=collections.defaultdict(list)
    for oldkey,r in saved.items():a[(r['gh'],r['ah'])].append(str(oldkey))
    for newkey,geom,attrs in current:b[sig(geom,attrs)[:2]].append(str(newkey))
    if set(a)!=set(b) or any(len(a[s])!=len(b[s]) for s in a):
        raise ValueError('GIS content does not match the exported tracking snapshot')
    mapping={}
    for signature,old_ids in a.items():
        new_ids=b[signature]
        if len(old_ids)==1:mapping[old_ids[0]]=new_ids[0]
        elif set(old_ids)==set(new_ids):mapping.update({k:k for k in old_ids})
        else:raise ValueError('Duplicate identical features have reassigned FIDs. Cannot safely link individual tracking states; review duplicate data first.')
    return mapping


def import_package(store,path,features,source,geomtype,crs,fields,allow_identity_collision=False):
    """Import one dataset after exact verified saved-content match.

    Never silently overwrite existing datasets, including the same UUID with
    diverged history. Caller should display manifest preview/confirmation.
    """
    manifest,payload=inspect_package(path)
    if manifest.get('geomtype')!=str(geomtype) or manifest.get('crs')!=str(crs):
        raise ValueError('Tracking ZIP geometry type/CRS does not match selected layer')
    if manifest.get('schema_sha256')!=schema_digest(fields):
        raise ValueError('Selected GIS field names/types differ from exported dataset')
    if manifest.get('feature_count')!=len(features) or manifest.get('content_sha256')!=fingerprint(features):
        raise ValueError('Selected GIS features differ from exported geometry/attributes — wrong or changed shapefile')
    fd,temp_path=tempfile.mkstemp(suffix='.sqlite',prefix='ett_import_')
    os.close(fd)
    try:
        with open(temp_path,'wb') as f:f.write(payload)
        # Read-only connection first: do not permit SQLite to run any external extension.
        with closing(sqlite3.connect('file:'+temp_path+'?mode=ro',uri=True)) as readonly:
            if readonly.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                raise ValueError('Tracking SQLite failed integrity check')
            n=readonly.execute('SELECT COUNT(*) FROM datasets').fetchone()[0]
            if n!=1:raise ValueError('Tracking ZIP must contain exactly one dataset')
        incoming=Store(temp_path)
        try:
            dataset=manifest['dataset_id']
            row=incoming.db.execute('SELECT * FROM datasets WHERE id=?',(dataset,)).fetchone()
            if row is None:raise ValueError('Manifest dataset ID is not in SQLite')
            if row['geomtype']!=str(geomtype) or row['crs']!=str(crs):
                raise ValueError('Manifest and SQLite metadata mismatch')
            saved=incoming.snapshots(dataset)
            if _saved_fingerprint(incoming,dataset)!=manifest['content_sha256']:
                raise ValueError('Tracking snapshot does not match ZIP manifest')
            if incoming.summary(dataset)['current']!=len(features):
                raise ValueError('Tracking snapshot contains an unexpected feature count')
            mapping=_match_fids(saved,features)
            revision=incoming.db.execute('SELECT COALESCE(MAX(id),0) FROM events WHERE dataset=?',(dataset,)).fetchone()[0]
            if revision!=manifest.get('revision'):
                raise ValueError('Tracking revision in ZIP does not match its SQLite events')
            occupied=store.db.execute('SELECT id FROM datasets WHERE source=?',(source,)).fetchone()
            existing=store.db.execute('SELECT id FROM datasets WHERE id=?',(dataset,)).fetchone()
            if occupied is not None and occupied['id']!=dataset:
                raise ValueError('Selected file already has DIFFERENT local tracking history. No overwrite was performed.')
            if existing is not None:
                previous=[tuple(row) for row in store.db.execute(
                    'SELECT unit,feature,operation,edit_time,commit_time FROM events WHERE dataset=? ORDER BY id',(dataset,))]
                handed=[tuple(row) for row in incoming.db.execute(
                    'SELECT unit,feature,operation,edit_time,commit_time FROM events WHERE dataset=? ORDER BY id',(dataset,))]
                if previous==handed and _saved_fingerprint(store,dataset)==manifest['content_sha256']:
                    local_holes={(r['parent_hash'],r['hole_hash']) for r in store.db.execute(
                        'SELECT parent_hash,hole_hash FROM hole_reviews WHERE dataset=?',(dataset,))}
                    remote_holes={(r['parent_hash'],r['hole_hash']) for r in incoming.db.execute(
                        'SELECT parent_hash,hole_hash FROM hole_reviews WHERE dataset=?',(dataset,))}
                    if local_holes!=remote_holes:
                        raise ValueError('Tracking history has different accepted-hole decisions. Import to a clean profile or review conflicts; no silent overwrite.')
                    # Event AUTOINCREMENT IDs may differ because local SQLite
                    # contains other datasets. Compare actual history, not IDs.
                    if store.find(source)!=dataset:
                        live=store.snapshots(dataset)
                        if all(oldkey==newkey for oldkey,newkey in mapping.items()) and \
                                all(oldkey in live and (live[oldkey]['gh'],live[oldkey]['ah'])==
                                    (saved[oldkey]['gh'],saved[oldkey]['ah']) for oldkey in mapping):
                            with store.db:store.db.execute('UPDATE datasets SET source=? WHERE id=?',(source,dataset))
                        else:store.relink_exact(dataset,source,features)
                    return {'result':'already_present','dataset_id':dataset,'manifest':manifest}
                raise ValueError('Dataset UUID exists with different/newer local history. Import refused to prevent rollback or overwriting work.')
            # Source and UUID are both free; snapshot will enter one atomic transaction.
            with store.db:
                store.db.execute('INSERT INTO datasets(id,name,source,geomtype,crs,created) VALUES(?,?,?,?,?,?)',
                    (dataset,row['name'],source,row['geomtype'],row['crs'],row['created']))
                for table in DATASET_TABLES:
                    if incoming.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone() is None:
                        continue
                    cols, _, select_sql, insert_sql = TRANSFER_SQL[table]
                    for r in incoming.db.execute(select_sql,(dataset,)):
                        values=[r[c] for c in cols]
                        if table in ('state','lineage'):
                            values[cols.index('feature')]=mapping[str(r['feature'])]
                        store.db.execute(insert_sql,values)
            return {'result':'imported','dataset_id':dataset,'manifest':manifest}
        finally:incoming.close()
    finally:
        for p in (temp_path,temp_path+'-wal',temp_path+'-shm'):
            try:os.remove(p)
            except FileNotFoundError:pass
