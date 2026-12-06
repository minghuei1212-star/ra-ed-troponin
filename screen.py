"""Apply identical rules to all eligible pre-index notes; prepare a blinded local review."""
import argparse
import csv
import hashlib
import json
import re
import sqlite3
import zlib
from collections import Counter,defaultdict
from pathlib import Path
from phenotype import assess_note

def ordered(salt, ids):
    return sorted(ids,key=lambda sid:hashlib.sha256((salt+'|'+sid).encode()).digest())
def csvwrite(path,names,rows):
    with path.open('x',encoding='utf-8-sig',newline='') as of:
        w=csv.writer(of); w.writerow(names); w.writerows(rows)
def status(hits,n):
    if not n:return 'no_note'
    statuses={h['status'] for h in hits}
    if 'strong' in statuses:
        return 'ambiguous' if 'negative' in statuses else 'explicit'
    if 'ambiguous' in statuses:return 'ambiguous'
    if 'negative' in statuses:return 'negative'
    if 'family' in statuses:return 'family_only'
    return 'no_mention'
def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--private',type=Path,required=True);ap.add_argument('--out',type=Path,required=True)
    a=ap.parse_args(); priv=a.private; out=a.out
    db=sqlite3.connect((priv/'eligible_notes.sqlite').resolve().as_uri()+'?mode=ro',uri=True)
    group=dict(db.execute('SELECT subject_id,ra_group FROM people'))
    people_hits=defaultdict(list);number=Counter(); nstrong=Counter(); strong_notes=Counter()
    for nid,sid,raw in db.execute('SELECT note_id,subject_id,txt FROM notes ORDER BY subject_id,note_id'):
        text=zlib.decompress(raw).decode('utf8')
        number[sid]+=1
        found=assess_note(text)
        if any(h['status']=='strong' for h in found):strong_notes[sid]+=1
        for h in found:people_hits[sid].append(dict(note_id=nid,**h))
    labels={sid:status(people_hits[sid],number[sid]) for sid in group}
    controls=[i for i in group if group[i]=='no_ra' and number[i]>0]
    assert len(controls)==3909 and len(group)==5559
    random_controls=set(ordered('RAED_note_v003_controls_20261206',controls)[:75])
    roles={s:('one_code' if group[s]=='ra1' else 'random_control' if s in random_controls else 'additional_screen_positive_control') for s in group if (group[s]=='ra1' and number[s]>0) or s in random_controls or (group[s]=='no_ra' and labels[s]=='explicit')}
    keys={s:'V'+str(i+1).zfill(4) for i,s in enumerate(ordered('RAED_note_v003_blind_20261206',roles))}
    assert sum(r=='one_code' for r in roles.values())==75
    review=priv/'review';review.mkdir(exist_ok=False)
    for _,sid in sorted((v,k) for k,v in keys.items()):
        p=review/'notes'/keys[sid];p.mkdir(parents=True,exist_ok=False)
        for nid,raw in db.execute('SELECT note_id,txt FROM notes WHERE subject_id=?',(sid,)):
            if not re.fullmatch('[0-9A-Za-z_-]+',nid):raise ValueError('Invalid note identifier')
            (p/(nid+'.txt')).write_text(zlib.decompress(raw).decode('utf8'),encoding='utf8')
    db.close()
    csvwrite(priv/'labels.csv',['subject_id','ra_group','note_status'],((s,group[s],labels[s]) for s in sorted(group)))
    csvwrite(review/'review_cases.csv',['case_key','subject_id','ra_group','sample_role','note_status','n_notes'],((keys[s],s,group[s],roles[s],labels[s],number[s]) for s in keys))
    csvwrite(review/'review_evidence.csv',['case_key','note_id','status','reason','excerpt'],((keys[s],h['note_id'],h['status'],h['reason'],h['excerpt']) for s in keys for h in people_hits[s]))
    out.mkdir(exist_ok=True)
    classes=('explicit','ambiguous','negative','family_only','no_mention','no_note')
    rows=[]
    for label,subset in [('ra1',[s for s in group if group[s]=='ra1']),('ra2',[s for s in group if group[s]=='ra2']),('no_ra',[s for s in group if group[s]=='no_ra']),('random_control',list(random_controls)),('additional_screen_positive_control',[s for s in roles if roles[s]=='additional_screen_positive_control'])]:
        cc=Counter(labels[s] for s in subset)
        rows.append([label,len(subset),sum(number[s]>0 for s in subset),sum(number[s] for s in subset),*(cc[k] for k in classes)])
    csvwrite(out/'note_screen.csv',['group','people','people_with_note','n_notes',*classes],rows)
    combos=Counter((group[s],labels[s],h['reason']) for s in group for h in {v['reason']:v for v in people_hits[s]}.values())
    csvwrite(out/'note_reason_counts.csv',['group','patient_note_status','reason','people'],((*k,v) for k,v in sorted(combos.items())))
    csvwrite(out/'blinded_queue.csv',['role','n_people','n_eligible_notes'],((r,sum(q==r for q in roles.values()),sum(number[s] for s in roles if roles[s]==r)) for r in ('one_code','random_control','additional_screen_positive_control')))
    print(json.dumps({'stage':'complete','people':len(group),'eligible_notes':sum(number.values()),'blinded_queue_size':len(keys),'reviewed_by_human_at_creation':0}))
if __name__=='__main__':main()
