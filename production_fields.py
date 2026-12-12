"""Portable production fields; excluded from geometry identity signatures."""
import datetime as dt
STATUS='ET_STATUS'
STAMP='ET_STAMP'
RESERVED={STATUS.lower(),STAMP.lower()}

def local_stamp(value):
    if not value:return None
    return dt.datetime.fromisoformat(value).astimezone().strftime('%Y-%m-%d %H:%M:%S')

def desired_rows(store,dataset):
    states=store.status(dataset)
    latest={}
    for row in store.db.execute("SELECT unit,edit_time,commit_time FROM events WHERE dataset=? AND operation IN ('GEOMETRY','ATTRIBUTE','ADDED','REVIEW','VERIFY_EDITED') ORDER BY id",(dataset,)):
        latest[row['unit']]=row['edit_time'] or row['commit_time']
    result={}
    for key,units in store.links(dataset).items():
        active=[u for u in units if states.get(u) in ('edited','reviewed')]
        times=[latest[u] for u in active if u in latest]
        result[key]=(int(bool(active)),local_stamp(max(times)) if times else None)
    return result
