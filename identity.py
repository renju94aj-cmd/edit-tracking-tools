"""Verify complete pre/post provider identity without assuming stable FIDs."""
from collections import defaultdict
from .store import sig


def verified_mapping(before, after, structural=False):
    """Return edit-buffer ID -> saved ID. Refuse ambiguous or changed content."""
    a=defaultdict(list); b=defaultdict(list)
    for k,g,v in before:a[sig(g,v)[:2]].append(str(k))
    for k,g,v in after:b[sig(g,v)[:2]].append(str(k))
    if set(a)!=set(b) or any(len(v)!=len(b[s]) for s,v in a.items()):
        raise ValueError('Saved provider content differs from pre-save snapshot; tracking history not updated. Back up and verify the layer before resuming.')
    mapping={v[0]:b[s][0] for s,v in a.items() if len(v)==1}
    shifted=any(k!=v for k,v in mapping.items())
    for s,keys in a.items():
        if len(keys)==1:continue
        if structural or shifted or set(keys)!=set(b[s]):
            raise ValueError('Ambiguous identical features after provider FID reassignment; tracking history not updated.')
        mapping.update((k,k) for k in keys)
    return mapping


def validate_buffer(old,before,added,deleted,touched):
    """Require every untouched survivor to still be its saved identity."""
    current={str(k):sig(g,v)[:2] for k,g,v in before}
    added=set(added);deleted=set(deleted);touched=set(touched)
    if set(current)!=(set(old)-deleted)|added:
        raise ValueError('Edit-buffer identities do not match saved history; tracking update blocked.')
    for k in set(old)-deleted-touched:
        if current[k]!=(old[k]['gh'],old[k]['ah']):
            raise ValueError('Untouched feature {} differs from saved identity; tracking update blocked.'.format(k))
