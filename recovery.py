"""Conservative, export-only recovery of a suspected FID-reindex commit.

Never rewrites a live tracking database. Full unique attributes are candidate
identity evidence, not a universal feature ID. Restrict this recovery to a
one-to-one baseline/current case with no manual status overrides and review all
results before use. Quarantined events retain their original fields/timestamps.
"""
from collections import defaultdict
import json
import os
import tempfile
from .store import Store, sig, now_utc, fingerprint
from .transfer import export_package


def plan_recovery(store,dataset):
    db=store.db
    base=store.baselines(dataset);state=store.snapshots(dataset);links=store.links(dataset)
    if not base or len(base)!=len(state) or set(links)!=set(state):
        raise ValueError('Recovery requires one current feature per baseline feature; complex split/deletion history needs manual review.')
    if any(len(v)!=1 for v in links.values()) or len({next(iter(v)) for v in links.values()})!=len(state):
        raise ValueError('Multi-feature lineage needs manual review; no automatic recovery candidate.')
    for query in (
        'SELECT 1 FROM reviews WHERE dataset=? LIMIT 1',
        'SELECT 1 FROM overrides WHERE dataset=? LIMIT 1',
        'SELECT 1 FROM pins WHERE dataset=? LIMIT 1',
        'SELECT 1 FROM deletion_reviews WHERE dataset=? LIMIT 1',
    ):
        if db.execute(query,(dataset,)).fetchone():
            raise ValueError('Manual status decisions exist; this limited recovery cannot safely transfer them.')
    bi=defaultdict(list);ci=defaultdict(list)
    for k,r in base.items():bi[r['ah']].append(k)
    for k,r in state.items():ci[r['ah']].append(k)
    if set(bi)!=set(ci) or any(len(v)!=1 or len(ci[h])!=1 for h,v in bi.items()):
        raise ValueError('Attributes are not a unique, unchanged one-to-one identity. Recovery requires manual mapping.')
    mapping={ci[h][0]:v[0] for h,v in bi.items()}
    exact={k for k,u in mapping.items() if state[k]['gh']==base[u]['gh']}
    wrong_exact={k for k in exact if links[k]!={mapping[k]}}
    if not wrong_exact:
        raise ValueError('No exact-content baseline identity mismatch found.')
    commit=db.execute('SELECT MAX(commit_time) FROM events WHERE dataset=?',(dataset,)).fetchone()[0]
    events=list(db.execute('SELECT * FROM events WHERE dataset=? AND commit_time=?',(dataset,commit)))
    if not events or any(r['operation'] not in ('GEOMETRY','ATTRIBUTE','ADDED','DELETED','RESTORE_ORIGINAL') for r in events):
        raise ValueError('Most recent commit is not a simple suspected tracking reconciliation; do not guess history.')
    suspects={r['feature'] for r in events if r['operation'] in ('GEOMETRY','ATTRIBUTE','ADDED','RESTORE_ORIGINAL')}
    if not wrong_exact.issubset(suspects):
        raise ValueError('Wrong identities do not all belong to the latest suspected commit; manual audit required.')
    bysig=defaultdict(list)
    for k,r in state.items():bysig[(r['gh'],r['ah'])].append(k)
    restored=[]
    for r in db.execute('SELECT * FROM feature_deletions WHERE dataset=? AND deleted_at=?',(dataset,commit)):
        hits=bysig[sig(r['geom'],r['attrs'])[:2]]
        units=json.loads(r['units'])
        if r['flag']!='unresolved' or len(hits)!=1 or len(units)!=1:
            raise ValueError('Latest commit includes a deletion that cannot be uniquely verified as a surviving feature.')
        k=hits[0];u=units[0]
        if u not in base and not db.execute('SELECT 1 FROM events WHERE dataset=? AND unit=? AND commit_time<?',(dataset,u,commit)).fetchone():
            raise ValueError('Deleted identity has no earlier history.')
        if k in exact and u!=mapping[k]:
            raise ValueError('Deleted identity conflicts with an exact baseline match.')
        mapping[k]=u;restored.append(r['record'])
    if len(set(mapping.values()))!=len(mapping):raise ValueError('Recovery would create duplicate logical identities.')
    changed={k for k,u in mapping.items() if links[k]!={u}}
    return {'mapping':mapping,'commit':commit,'event_ids':[r['id'] for r in events],
            'restored':restored,'exact_count':len(exact),'wrong_exact':len(wrong_exact),
            'changed_count':len(changed),'current':len(state),
            'estimated_processed':sum(u not in base or state[k]['gh']!=base[u]['gh'] or state[k]['ah']!=base[u]['ah'] for k,u in mapping.items())}


def _apply_to_copy(store,dataset,plan):
    # Re-plan the isolated copy: never use a stale plan to overwrite anything.
    if plan_recovery(store,dataset)!=plan:raise ValueError('Recovery plan no longer matches database.')
    db=store.db;stamp=now_utc()
    with db:
        db.execute('DELETE FROM lineage WHERE dataset=?',(dataset,))
        db.executemany('INSERT INTO lineage(dataset,feature,unit) VALUES(?,?,?)',
                       [(dataset,k,u) for k,u in plan['mapping'].items()])
        # Keep the suspect records, but do not credit their unreliable shifts.
        db.executemany("UPDATE events SET operation='QUARANTINED_'||operation WHERE dataset=? AND id=?",
                       [(dataset,i) for i in plan['event_ids']])
        db.executemany("UPDATE feature_deletions SET flag='restored' WHERE dataset=? AND record=?",
                       [(dataset,r) for r in plan['restored']])
        db.execute('INSERT INTO events(dataset,unit,feature,operation,edit_time,commit_time) VALUES(?,?,?,?,?,?)',
                   (dataset,'identity-recovery',None,'IDENTITY_RECOVERY_CANDIDATE',None,stamp))
    return store.summary(dataset)


def export_recovery_candidate(store,dataset,features,source,geomtype,crs,fields,destination):
    plan=plan_recovery(store,dataset)
    saved=store.snapshots(dataset)
    if fingerprint(features)!=fingerprint([(k,r['geom'],r['attrs']) for k,r in saved.items()]):
        raise ValueError('Selected GIS content differs from saved tracking snapshot.')
    with tempfile.TemporaryDirectory(prefix='ett_recovery_') as tmp:
        path=os.path.join(tmp,'candidate.sqlite');store.backup(path)
        copy=Store(path)
        try:
            _apply_to_copy(copy,dataset,plan)
            manifest=export_package(copy,dataset,features,source,geomtype,crs,fields,destination)
        finally:copy.close()
    return manifest,plan
