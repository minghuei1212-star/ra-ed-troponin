"""Prepare on-device eligible pre-index note material. No bedside outcomes used."""
import argparse
import csv
import json
import sqlite3
import sys
import zlib
from collections import Counter
from datetime import datetime
from pathlib import Path

ap=argparse.ArgumentParser()
ap.add_argument('--prior-code',type=Path,required=True)
ap.add_argument('--ed',type=Path,required=True)
ap.add_argument('--hosp',type=Path,required=True)
ap.add_argument('--notes',type=Path,required=True)
ap.add_argument('--private',type=Path,required=True)
args=ap.parse_args()
sys.path.insert(0,str(args.prior_code.resolve()))
from note_coverage import load_cohort
from audit import csvopen
groups={'ra1','ra2','no_ra'}
cohort,enc=load_cohort(args.ed,args.hosp)
people={sid:(g,t) for sid,(g,t) in cohort.items() if g in groups}
assert Counter(g for g,t in people.values())=={'ra1':84,'ra2':68,'no_ra':5407}
args.private.mkdir(parents=True,exist_ok=True)
dest=args.private/'eligible_notes.sqlite'
tmp=args.private/'eligible_notes_stage.sqlite'
if dest.exists() or tmp.exists(): raise FileExistsError('Use fresh run')
csv.field_size_limit(64*1024*1024)
with sqlite3.connect(tmp) as db:
    db.execute('CREATE TABLE people(subject_id TEXT PRIMARY KEY, ra_group TEXT NOT NULL)')
    db.executemany('INSERT INTO people VALUES(?,?)',[(sid,g) for sid,(g,t) in people.items()])
    db.execute('CREATE TABLE notes(note_id TEXT PRIMARY KEY, subject_id TEXT NOT NULL, txt BLOB NOT NULL)')
    with csvopen(args.notes) as fin:
        for row in csv.DictReader(fin):
            sid=row['subject_id']
            if sid not in people or (sid,row['hadm_id']) not in enc: continue
            intime=people[sid][1]
            if not row['charttime'] or not row['storetime']: continue
            if max(datetime.fromisoformat(row['charttime']),datetime.fromisoformat(row['storetime']))>=intime: continue
            db.execute('INSERT INTO notes VALUES(?,?,?)',(row['note_id'],sid,zlib.compress(row['text'].encode('utf8'),1)))
    db.execute('CREATE INDEX note_person ON notes(subject_id)')
    eligible=dict(db.execute('SELECT ra_group,count(distinct people.subject_id) FROM people JOIN notes USING(subject_id) GROUP BY ra_group'))
    assert eligible=={'ra1':75,'ra2':68,'no_ra':3909}, 'Freeze mismatch'
    n=db.execute('SELECT count(*) FROM notes').fetchone()[0]
db.close()
tmp.rename(dest)
print(json.dumps({'eligible_people':eligible,'eligible_notes':n}),flush=True)
