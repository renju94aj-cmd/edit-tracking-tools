"""Pure provisional tracking projection; never writes saved history."""
from collections import defaultdict, Counter


def project(saved, links, baseline, statuses, changes, transfers=()):
    # changes: fid -> (geometry hash, attribute hash), or None for absent.
    current = {k: (r['gh'], r['ah']) for k,r in saved.items()}
    for k,v in changes.items():
        if v is None: current.pop(k,None)
        else: current[k]=v
    relations={k:set(v) for k,v in links.items()}
    for removed,target in transfers:
        relations.setdefault(target,set()).update(relations.get(removed,{f'live:{removed}'}))
    groups=defaultdict(list)
    for k,v in current.items():
        for u in relations.get(k) or {f'live:{k}'}:groups[u].append((k,v))
    oldgroups=defaultdict(list)
    for k,us in links.items():
        if k in saved:
            for u in us:oldgroups[u].append((k,(saved[k]['gh'],saved[k]['ah'])))
    unit_status={}
    for u,entries in groups.items():
        if sorted(entries)==sorted(oldgroups.get(u,())):
            unit_status[u]=statuses.get(u,'edited')
        elif u in baseline and len(entries)==1 and entries[0][1]==(baseline[u]['gh'],baseline[u]['ah']):
            unit_status[u]='not_processed'
        else:unit_status[u]='edited'
    colors={}
    for k in current:
        values={unit_status[u] for u in relations.get(k) or {f'live:{k}'}}
        colors[k]='processed' if 'edited' in values else ('reviewed' if 'reviewed' in values else 'not_processed')
    c=Counter(unit_status.values())
    return colors,dict(original=len(baseline),current=len(current),active=len(unit_status),edited=c['edited'],reviewed=c['reviewed'],remaining=c['not_processed'],processed=c['edited']+c['reviewed'])


def active_transfers(commands,index):
    return [pair for i,pairs in sorted(commands.items()) if i<=index for pair in pairs]
