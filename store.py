"""Offline SQLite persisted edit tracking. No edits to GIS source fields.

Current status is ACTIVE logical units only; an original split into children
retains a single logical unit. A genuinely independent added feature is a new
processed unit. A deleted unit is removed from current totals. All changes,
including reset and deleted items, stay in audit; production report excludes
superseded, reset, and currently deleted units.
"""
import collections
from contextlib import closing
import datetime as dt
import hashlib
import json
import os
import sqlite3
import uuid


def now_utc():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='microseconds')


def digest(value):
    return hashlib.sha256(value).hexdigest()


def encode_attrs(attrs):
    return json.dumps(attrs,sort_keys=True,ensure_ascii=False,default=str,separators=(',',':'))


def sig(geom,attrs):
    encoded = attrs if isinstance(attrs,str) else encode_attrs(attrs)
    return digest(geom or b''),digest(encoded.encode('utf-8')),encoded


def fingerprint(features):
    counts=collections.Counter(sig(geom,attrs)[:2] for key,geom,attrs in features)
    return digest('\n'.join('%s:%s:%s'%(a,b,n) for (a,b),n in sorted(counts.items())).encode())


class Store:
    def __init__(self,path):
        self.path=os.path.abspath(path)
        os.makedirs(os.path.dirname(self.path),exist_ok=True)
        self.db=sqlite3.connect(self.path,timeout=30)
        self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS datasets (id TEXT PRIMARY KEY,name TEXT,source TEXT UNIQUE,geomtype TEXT,crs TEXT,created TEXT);
        CREATE TABLE IF NOT EXISTS baseline (dataset TEXT,unit TEXT,geom BLOB,attrs TEXT,gh TEXT,ah TEXT,PRIMARY KEY(dataset,unit));
        CREATE TABLE IF NOT EXISTS state (dataset TEXT,feature TEXT,geom BLOB,attrs TEXT,gh TEXT,ah TEXT,PRIMARY KEY(dataset,feature));
        CREATE TABLE IF NOT EXISTS lineage (dataset TEXT,feature TEXT,unit TEXT,PRIMARY KEY(dataset,feature,unit));
        CREATE TABLE IF NOT EXISTS reviews (dataset TEXT,unit TEXT,PRIMARY KEY(dataset,unit));
        CREATE TABLE IF NOT EXISTS overrides (dataset TEXT,unit TEXT,PRIMARY KEY(dataset,unit));
        CREATE TABLE IF NOT EXISTS pins (dataset TEXT,unit TEXT,status TEXT,reason TEXT,PRIMARY KEY(dataset,unit));
        CREATE TABLE IF NOT EXISTS deletion_reviews (dataset TEXT,unit TEXT,flag TEXT,time TEXT,PRIMARY KEY(dataset,unit));
        CREATE TABLE IF NOT EXISTS feature_deletions (dataset TEXT,record TEXT,feature TEXT,geom BLOB,attrs TEXT,units TEXT,previous_status TEXT,operation TEXT,deleted_at TEXT,flag TEXT,PRIMARY KEY(dataset,record));
        CREATE TABLE IF NOT EXISTS hole_reviews (dataset TEXT,parent_hash TEXT,hole_hash TEXT,reviewed_at TEXT,PRIMARY KEY(dataset,parent_hash,hole_hash));
        CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT,dataset TEXT,unit TEXT,feature TEXT,operation TEXT,edit_time TEXT,commit_time TEXT);
        CREATE INDEX IF NOT EXISTS events_time ON events(dataset,edit_time,unit);
        CREATE INDEX IF NOT EXISTS events_unit ON events(dataset,unit,id);
        CREATE INDEX IF NOT EXISTS lineage_by_unit ON lineage(dataset,unit);
        ''')
        self.db.commit()

    def close(self):self.db.close()

    def backup(self, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)),exist_ok=True)
        with closing(sqlite3.connect(path)) as target:
            self.db.backup(target)

    def accepted_hole_keys(self,scope):
        """Read reviewed polygon-hole signatures once per full layer scan."""
        return {(row['parent_hash'],row['hole_hash']) for row in self.db.execute(
            'SELECT parent_hash,hole_hash FROM hole_reviews WHERE dataset=?',(scope,))}

    def topology_review_dates(self,scope):
        return {(row['parent_hash'],row['hole_hash']):row['reviewed_at'] for row in self.db.execute(
            'SELECT parent_hash,hole_hash,reviewed_at FROM hole_reviews WHERE dataset=?',(scope,))}

    def is_hole_accepted(self,scope,parent_hash,hole_hash):
        """A reviewed hole is valid only while BOTH parent and hole WKB hashes match.

        The scope is a stable tracking dataset UUID (survives handover and FID
        renumbering), or a source-identity namespace for raw untracked layers.
        """
        return self.db.execute(
            'SELECT 1 FROM hole_reviews WHERE dataset=? AND parent_hash=? AND hole_hash=?',
            (scope,parent_hash,hole_hash)).fetchone() is not None

    def set_hole_accepted(self,scope,parent_hash,hole_hash,accepted=True):
        self.set_topology_reviews([(scope,parent_hash,hole_hash)],accepted)

    def set_topology_reviews(self,keys,accepted=True):
        """Atomic batch; retain existing hole/gap storage and handover compatibility."""
        keys=list(dict.fromkeys(keys))
        if any(not all(key) for key in keys):
            raise ValueError('Missing topology review identity')
        with self.db:
            if accepted:
                self.db.executemany('INSERT OR REPLACE INTO hole_reviews(dataset,parent_hash,hole_hash,reviewed_at) VALUES(?,?,?,?)',
                    [(*key,now_utc()) for key in keys])
            else:
                self.db.executemany('DELETE FROM hole_reviews WHERE dataset=? AND parent_hash=? AND hole_hash=?',keys)

    def migrate_raw_hole_reviews(self,source,dataset):
        """Retain raw-layer hole decisions when tracking starts on that layer."""
        raw='raw-source:'+digest(source.encode('utf-8'))
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO hole_reviews(dataset,parent_hash,hole_hash,reviewed_at) '
                            'SELECT ?,parent_hash,hole_hash,reviewed_at FROM hole_reviews WHERE dataset=?',
                            (dataset,raw))
            self.db.execute('DELETE FROM hole_reviews WHERE dataset=?',(raw,))

    def find(self,source):
        row=self.db.execute('SELECT id FROM datasets WHERE source=?',(source,)).fetchone()
        return row[0] if row else None

    def register(self,name,source,geomtype,crs,features):
        id_=str(uuid.uuid4())
        with self.db:
            self.db.execute('INSERT INTO datasets VALUES(?,?,?,?,?,?)',(id_,name,source,geomtype,crs,now_utc()))
            for key,geom,attrs in features:
                key=str(key); gh,ah,aj=sig(geom,attrs)
                self.db.execute('INSERT INTO baseline VALUES(?,?,?,?,?,?)',(id_,key,geom,aj,gh,ah))
                self.db.execute('INSERT INTO state VALUES(?,?,?,?,?,?)',(id_,key,geom,aj,gh,ah))
                self.db.execute('INSERT INTO lineage VALUES(?,?,?)',(id_,key,key))
        self.migrate_raw_hole_reviews(source,id_)
        return id_

    def snapshots(self,dataset):
        return {x['feature']:x for x in self.db.execute('SELECT * FROM state WHERE dataset=?',(dataset,))}

    def baselines(self,dataset):
        return {x['unit']:x for x in self.db.execute('SELECT * FROM baseline WHERE dataset=?',(dataset,))}

    def links(self,dataset):
        d=collections.defaultdict(set)
        for row in self.db.execute('SELECT feature,unit FROM lineage WHERE dataset=?',(dataset,)):
            d[row['feature']].add(row['unit'])
        return dict(d)

    def exact_matches(self, features,geomtype,crs):
        wanted=fingerprint(features)
        matches=[]
        for d in self.db.execute('SELECT id FROM datasets WHERE geomtype=? AND crs=?',(geomtype,crs)):
            saved=self.snapshots(d['id'])
            test=fingerprint([(key,bytes(r['geom'] or b''),r['attrs']) for key,r in saved.items()])
            if test==wanted:matches.append(d['id'])
        return matches

    def relink_exact(self,dataset,source,features):
        old=self.snapshots(dataset)
        if fingerprint([(k,bytes(r['geom'] or b''),r['attrs']) for k,r in old.items()])!=fingerprint(features):
            raise ValueError('Not an identical saved layer; unsafe automatic relink')
        oldlinks=self.links(dataset)
        index=collections.defaultdict(list)
        for key,r in old.items():index[(r['gh'],r['ah'])].append(key)
        if any(len(v)!=1 for v in index.values()):raise ValueError('Ambiguous identical geometries: relink needs manual review')
        with self.db:
            self.db.execute('DELETE FROM state WHERE dataset=?',(dataset,))
            self.db.execute('DELETE FROM lineage WHERE dataset=?',(dataset,))
            for key,geom,attrs in features:
                key=str(key);gh,ah,aj=sig(geom,attrs); previous=index[(gh,ah)][0]
                self.db.execute('INSERT INTO state VALUES(?,?,?,?,?,?)',(dataset,key,geom,aj,gh,ah))
                for u in oldlinks.get(previous,()):self.db.execute('INSERT INTO lineage VALUES(?,?,?)',(dataset,key,u))
            self.db.execute('UPDATE datasets SET source=? WHERE id=?',(source,dataset))

    def reconcile(self,dataset,features,when=None,timestamps=None, added=None, deleted=None, child_units=None, maintenance=None, survivor_signatures=None, deletion_snapshots=None, transient_deletions=None, merge_transfers=None, merge_targets=None, verified_matches=None, deletion_times=None, record_physical=True):
        """Call ONLY after a confirmed commit (or with time None for external reconciliation).

        Match uniquely by content first, then by stable FID except confirmed newly-added FIDs.
        child_units supplies conservative split lineage verified against geometry.
        """
        timestamps=timestamps or {}; added=set(map(str,added or []));deleted=set(map(str,deleted or []))
        child_units=child_units or {}
        old=self.snapshots(dataset); oldlinks=self.links(dataset); base=self.baselines(dataset)
        new={str(k):(geom,attrs) for k,geom,attrs in features}
        keybyhash=collections.defaultdict(list)
        for oldkey,r in old.items():keybyhash[(r['gh'],r['ah'])].append(oldkey)
        matched={}; used=set()
        maintenance=maintenance or {}
        # A maintenance operation may delete exact same-hash duplicate rows.
        # Explicit verified keepers override ambiguous FID and content matching.
        for newkey,oldkey in maintenance.get('forced_matches',{}).items():
            newkey=str(newkey);oldkey=str(oldkey)
            if newkey not in new or oldkey not in old or oldkey in used:
                raise ValueError('Maintenance feature mapping is no longer valid')
            matched[newkey]=oldkey;used.add(oldkey)
        if verified_matches is not None:
            # Complete, independently verified edit-buffer mapping. Never fall back
            # to provider FIDs or match an explicitly new feature to an old one.
            for newkey,oldkey in verified_matches.items():
                if newkey not in new or oldkey not in old or oldkey in deleted:
                    raise ValueError('Invalid verified survivor identity')
                if newkey in matched and matched[newkey]!=oldkey:
                    raise ValueError('Maintenance mapping disagrees with verified commit')
                if oldkey in used and matched.get(newkey)!=oldkey:
                    raise ValueError('Duplicate verified survivor identity')
                matched[newkey]=oldkey;used.add(oldkey)
            if set(used)!=set(old)-deleted:
                raise ValueError('Incomplete verified survivor mapping')
        else:
            # Match verified surviving edit-buffer features by their final content before old signatures.
            final_index=collections.defaultdict(list)
            for key,(geom,attrs) in new.items():final_index[sig(geom,attrs)[:2]].append(key)
            survivor_index=collections.Counter((survivor_signatures or {}).values())
            for oldkey,signature in (survivor_signatures or {}).items():
                hits=final_index[signature]
                if oldkey in old and oldkey not in used and oldkey not in deleted and survivor_index[signature]==1 and len(hits)==1 and hits[0] not in matched:
                    matched[hits[0]]=oldkey;used.add(oldkey)
            for key,(geom,attrs) in new.items():
                if key in matched:continue
                gh,ah,_=sig(geom,attrs)
                hits=[k for k in keybyhash[(gh,ah)] if k not in used and k not in deleted]
                if len(hits)==1:matched[key]=hits[0];used.add(hits[0])
            for key in new:
                if key not in matched and key in old and key not in used and key not in added and key not in deleted:
                    matched[key]=key; used.add(key)
        base_byhash=collections.defaultdict(list)
        for unit,r in base.items():base_byhash[(r['gh'],r['ah'])].append(unit)
        used_lineage={u for k in used for u in oldlinks.get(k,())}
        absorbed={}; merge_units=collections.defaultdict(set)
        edges=dict(merge_transfers or ())
        for source in edges:
            target=source;seen=set()
            while target in edges and target not in seen:
                seen.add(target);target=edges[target]
            mapped=(merge_targets or {}).get(target)
            if target not in seen and mapped in new and source not in used:
                absorbed[source]=mapped
                merge_units[mapped].update(oldlinks.get(source,()))
        tosave={};changes=[];new_maintenance_pins={}
        for key,(geom,attrs) in new.items():
            gh,ah,aj=sig(geom,attrs)
            prev_key=matched.get(key);prev=old.get(prev_key)
            relation=set(oldlinks.get(prev_key,())) if prev_key else set()
            if key in maintenance.get('forced_units',{}):
                relation=set(maintenance['forced_units'][key])
            if not relation:relation=set(child_units.get(key,()))
            relation.update(merge_units.get(key,()))
            if not relation:
                possible=base_byhash.get((gh,ah),[])
                if len(possible)==1 and possible[0] not in used_lineage:relation.add(possible[0])
            if not relation:relation={f'new:{uuid.uuid4()}'}
            used_lineage.update(relation)
            changed=not prev or gh!=prev['gh'] or ah!=prev['ah']
            if changed:
                operation='ADDED' if prev is None else ('GEOMETRY' if gh!=prev['gh'] else 'ATTRIBUTE')
                # If an untouched original was verified as restored, don't credit its paste as production.
                if prev is None and len(relation)==1:
                    only=next(iter(relation))
                    if only in base and (gh,ah)==(base[only]['gh'],base[only]['ah']):operation='RESTORE_ORIGINAL'
                if (key in maintenance.get('affected_current',()) or prev_key in maintenance.get('affected_old',())):
                    operation=maintenance['operation']
                if prev is None and gh in maintenance.get('new_geometry_hashes',()):
                    operation=maintenance.get('operation','GAP_FILL_MAINTENANCE')
                    for unit in relation:new_maintenance_pins[unit]='not_processed'
                changes.append((key,relation,operation,timestamps.get(key) if verified_matches is not None else (timestamps.get(key) or timestamps.get(prev_key))))
            tosave[key]=(geom,aj,gh,ah,relation)
        for key in old:
            if key not in used:
                operation=maintenance.get('operation','DELETED') if key in maintenance.get('affected_old',()) else 'DELETED'
                if key in absorbed:operation='MERGED'
                changes.append((key,set(oldlinks.get(key,())),operation,(deletion_times or {}).get(key) if verified_matches is not None else timestamps.get(key)))
        saved_at=now_utc()
        production_ops={'GEOMETRY','ATTRIBUTE','ADDED'}
        touched={u for k,us,op,t in changes if op in production_ops for u in us}
        # Capture physical feature loss independently of surviving logical units.
        old_status=self.status(dataset)
        deletion_snapshots=deletion_snapshots or {}
        transient_deletions=transient_deletions or {}
        lost=[]
        for key in old:
            if key in used or key in absorbed:continue
            row=old[key]; units=oldlinks.get(key,set())
            geom,attrs=deletion_snapshots.get(key,(row['geom'],row['attrs']))
            status='reviewed' if any(old_status.get(u)=='reviewed' for u in units) else ('processed' if any(old_status.get(u)=='edited' for u in units) else 'not_processed')
            if units and all(u.startswith('new:') for u in units):status='new / '+status
            op=maintenance.get('operation','DELETED') if key in maintenance.get('affected_old',()) else 'DELETED'
            flag='intentional' if op=='DEDUPLICATE_ONLY' else 'unresolved'
            lost.append((key,geom,attrs,units,status,op,flag))
        for key,(geom,attrs) in transient_deletions.items():
            if key in absorbed:continue
            lost.append((key,geom,attrs,set(),'new / unsaved','DELETED','unresolved'))
        with self.db:
            for key,geom,attrs,units,status,op,flag in (lost if record_physical else []):
                record=str(uuid.uuid4())
                self.db.execute('INSERT INTO feature_deletions VALUES(?,?,?,?,?,?,?,?,?,?)',
                    (dataset,record,key,geom,sig(geom,attrs)[2],json.dumps(sorted(units)),status,op,saved_at,flag))
                if key in transient_deletions:
                    self.db.execute('INSERT INTO events(dataset,unit,feature,operation,edit_time,commit_time) VALUES(?,?,?,?,?,?)',
                        (dataset,'physical:'+record,key,'TRANSIENT_FEATURE_DELETED',(deletion_times or {}).get(key) if verified_matches is not None else timestamps.get(key),saved_at))
            self.db.execute('DELETE FROM state WHERE dataset=?',(dataset,))
            self.db.execute('DELETE FROM lineage WHERE dataset=?',(dataset,))
            for key,(geom,aj,gh,ah,relations) in tosave.items():
                self.db.execute('INSERT INTO state VALUES(?,?,?,?,?,?)',(dataset,key,geom,aj,gh,ah))
                for u in relations:self.db.execute('INSERT INTO lineage VALUES(?,?,?)',(dataset,key,u))
            for u in touched:
                self.db.execute('DELETE FROM overrides WHERE dataset=? AND unit=?',(dataset,u))
                self.db.execute('DELETE FROM reviews WHERE dataset=? AND unit=?',(dataset,u))
                self.db.execute('DELETE FROM pins WHERE dataset=? AND unit=?',(dataset,u))
            for unit,status in {**maintenance.get('pins',{}),**new_maintenance_pins}.items():
                if status not in ('edited','reviewed','not_processed'):
                    raise ValueError('Invalid maintenance status pin')
                self.db.execute('INSERT OR REPLACE INTO pins(dataset,unit,status,reason) VALUES(?,?,?,?)',
                                (dataset,unit,status,maintenance.get('operation','MAINTENANCE')))
            for key,relations,op,ts in changes:
                for u in relations:
                    self.db.execute('INSERT INTO events(dataset,unit,feature,operation,edit_time,commit_time) VALUES(?,?,?,?,?,?)',
                                    (dataset,u,key,op,ts,saved_at))
        return len(changes)

    def status(self,dataset):
        base=self.baselines(dataset);states=self.snapshots(dataset);linked=self.links(dataset)
        reviews={r[0] for r in self.db.execute('SELECT unit FROM reviews WHERE dataset=?',(dataset,))}
        resets={r[0] for r in self.db.execute('SELECT unit FROM overrides WHERE dataset=?',(dataset,))}
        pins={r['unit']:r['status'] for r in self.db.execute('SELECT unit,status FROM pins WHERE dataset=?',(dataset,))}
        byunit=collections.defaultdict(list)
        for key,us in linked.items():
            for u in us:
                if key in states:byunit[u].append(states[key])
        result={}
        for u,entries in byunit.items():
            if u in resets:
                result[u]='reviewed' if u in reviews else 'not_processed'
            elif u in pins:
                result[u]='reviewed' if pins[u]=='not_processed' and u in reviews else pins[u]
            elif u.startswith('new:') or u not in base:result[u]='edited'
            else:
                b=base[u]
                differs=len(entries)!=1 or entries[0]['gh']!=b['gh'] or entries[0]['ah']!=b['ah']
                result[u]='edited' if differs else ('reviewed' if u in reviews else 'not_processed')
        return result

    def feature_status(self,dataset, statuses=None):
        statuses=statuses or self.status(dataset)
        return {key:'processed' if any(statuses.get(u) in ('edited','reviewed') for u in us) else 'not_processed'
                for key,us in self.links(dataset).items()}

    def summary(self,dataset):
        st=self.status(dataset); physical=self.feature_status(dataset,st)
        counts=collections.Counter(st.values())
        return {'original':len(self.baselines(dataset)), 'current':len(physical), 'active':len(st),
                'edited':counts['edited'],'reviewed':counts['reviewed'],'remaining':counts['not_processed'],
                'processed':counts['edited']+counts['reviewed']}

    def missing_baselines(self,dataset,include_intentional=False):
        """Original baseline work units absent from the *current* feature lineage.

        Retains baseline geometry for red ghost visualization. Maintenance duplicate
        removal and acknowledged intentional deletion are not unresolved missing.
        """
        active={u for group in self.links(dataset).values() for u in group}
        flags={row['unit']:row['flag'] for row in self.db.execute(
            'SELECT unit,flag FROM deletion_reviews WHERE dataset=?',(dataset,))}
        missing=[]
        for unit,row in self.baselines(dataset).items():
            if unit in active:continue
            ev=self.db.execute('SELECT operation,commit_time FROM events WHERE dataset=? AND unit=? ORDER BY id DESC LIMIT 1',
                               (dataset,unit)).fetchone()
            operation=ev['operation'] if ev else None
            intentional=flags.get(unit)=='intentional' or operation=='DEDUPLICATE_ONLY'
            if intentional and not include_intentional:continue
            missing.append({'unit':unit,'geom':bytes(row['geom'] or b''),'attrs':row['attrs'],
                            'last_operation':operation,'intentional':intentional,
                            'last_change':ev['commit_time'] if ev else None})
        return missing

    def record_physical_deletions(self,dataset,rows):
        with self.db:
            for key,geom,attrs,status in rows:
                self.db.execute('INSERT INTO feature_deletions VALUES(?,?,?,?,?,?,?,?,?,?)',
                    (dataset,str(uuid.uuid4()),str(key),geom,json.dumps(attrs,default=str),'[]',
                     'processed' if status else 'not_processed','DELETED',now_utc(),'unresolved'))

    def deleted_features(self,dataset,include_intentional=False):
        rows=[];covered=set()
        for r in self.db.execute('SELECT * FROM feature_deletions WHERE dataset=? ORDER BY deleted_at,record',(dataset,)):
            units=json.loads(r['units']);covered.update(units)
            if r['flag']=='intentional' and not include_intentional:continue
            rows.append({'unit':'physical:'+r['record'],'feature':r['feature'],'geom':bytes(r['geom'] or b''),
                'attrs':r['attrs'],'previous_status':r['previous_status'],'last_operation':r['operation'],
                'last_change':r['deleted_at'],'intentional':r['flag']=='intentional','baseline_units':units})
        rows.extend(dict(r,feature=r['unit'],previous_status='legacy / unknown') for r in self.missing_baselines(dataset,include_intentional) if r['unit'] not in covered)
        return rows

    def review_feature_deletion(self,dataset,record,intentional=True):
        if not record.startswith('physical:'):
            return self.mark_deleted_intentional(dataset,record,intentional)
        rid=record.split(':',1)[1];stamp=now_utc()
        with self.db:
            cur=self.db.execute("UPDATE feature_deletions SET flag=? WHERE dataset=? AND record=?",('intentional' if intentional else 'unresolved',dataset,rid))
            if cur.rowcount!=1:raise ValueError('Deletion record unavailable')
            self.db.execute('INSERT INTO events(dataset,unit,feature,operation,edit_time,commit_time) VALUES(?,?,?,?,?,?)',
                (dataset,record,None,'INTENTIONAL_DELETE_ACK' if intentional else 'DELETE_REOPEN',stamp,stamp))

    def mark_deleted_intentional(self,dataset,unit,intentional=True):
        if unit not in {r['unit'] for r in self.missing_baselines(dataset,True)}:
            raise ValueError('This baseline unit is not currently missing')
        when=now_utc()
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO deletion_reviews VALUES(?,?,?,?)',
                            (dataset,unit,'intentional' if intentional else 'unresolved',when))
            self.db.execute('INSERT INTO events(dataset,unit,feature,operation,edit_time,commit_time) VALUES(?,?,?,?,?,?)',
                            (dataset,unit,None,'INTENTIONAL_DELETE_ACK' if intentional else 'DELETE_REOPEN',when,when))

    def review(self,dataset,units, mark=True):
        active=self.status(dataset); valid=set(units)&set(active)
        time=now_utc()
        affected=0
        with self.db:
            for unit in valid:
                if mark:
                    if active[unit]=='edited':op='VERIFY_EDITED'
                    else:
                        self.db.execute('INSERT OR IGNORE INTO reviews VALUES (?,?)',(dataset,unit))
                        op='REVIEW'
                else:
                    # Unmark Review only changes reviewed features. Edited
                    # geometries must NEVER be reset by this separate action.
                    if active[unit]!='reviewed':continue
                    self.db.execute('DELETE FROM reviews WHERE dataset=? AND unit=?',(dataset,unit))
                    # Unmark manual review excludes previous REVIEW activity.
                    self.db.execute('INSERT OR IGNORE INTO overrides VALUES(?,?)',(dataset,unit))
                    op='UNREVIEW'
                self.db.execute('INSERT INTO events(dataset,unit,feature,operation,edit_time,commit_time) VALUES(?,?,?,?,?,?)',
                                (dataset,unit,None,op,time,time))
                affected+=1
        return affected

    def reset(self,dataset,units):
        active=set(self.status(dataset));valid=set(units)&active
        time=now_utc()
        with self.db:
            for unit in valid:
                self.db.execute('DELETE FROM reviews WHERE dataset=? AND unit=?',(dataset,unit))
                self.db.execute('INSERT OR IGNORE INTO overrides VALUES(?,?)',(dataset,unit))
                self.db.execute('INSERT INTO events(dataset,unit,feature,operation,edit_time,commit_time) VALUES(?,?,?,?,?,?)',
                                (dataset,unit,None,'RESET_NOT_PROCESSED',time,time))
        return len(valid)

    _eligible=''' FROM events e WHERE e.dataset=? AND e.edit_time>=? AND e.edit_time<?
        AND e.operation IN ('GEOMETRY','ATTRIBUTE','ADDED','REVIEW')
        AND EXISTS (SELECT 1 FROM lineage l WHERE l.dataset=e.dataset AND l.unit=e.unit)
        AND e.id > COALESCE((SELECT MAX(e2.id) FROM events e2 WHERE e2.dataset=e.dataset AND e2.unit=e.unit
          AND e2.operation IN ('RESET_NOT_PROCESSED','UNREVIEW')),0)
    '''

    def report(self,dataset, start, end):
        r=self.db.execute('''SELECT COUNT(DISTINCT e.unit) AS total, COUNT(*) AS operations,
           COUNT(DISTINCT CASE WHEN e.operation='REVIEW' THEN e.unit END) AS reviewed,
           COUNT(DISTINCT CASE WHEN e.operation IN ('GEOMETRY','ATTRIBUTE','ADDED') THEN e.unit END) AS edited
        '''+self._eligible,(dataset,start,end)).fetchone()
        return dict(r)

    def report_rows(self,dataset,start,end):
        return [dict(r) for r in self.db.execute('''SELECT e.unit,e.feature,e.operation,e.edit_time,e.commit_time
            '''+self._eligible+' ORDER BY e.edit_time,e.id',(dataset,start,end))]

    def all_datasets(self):
        return list(self.db.execute('SELECT id,name FROM datasets ORDER BY created DESC'))
