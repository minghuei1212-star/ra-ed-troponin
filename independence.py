"""Compare strongly supportive RA1 notes with the single RA-coded encounter.

Read controlled notes and identifiers on the study host. Only patient and note
counts by provenance category are written. A note from a different encounter
can still repeat earlier text and does not by itself establish an independent
clinical diagnosis.
"""
import argparse
import csv
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path


def prior_events(code, ed, hosp, persons):
    sys.path.insert(0,str(code.resolve()))
    from audit import SPECS,quote
    from note_coverage import VIEWS,csv_path
    import duckdb
    sql=(code/'cohort.sql').read_text(encoding='utf-8-sig')
    start='CREATE TEMP TABLE ra_history AS\n'
    end='), ed_flag AS ('
    if sql.count(start)!=1 or sql.count(end)!=1:
        raise ValueError('Unexpected cohort SQL boundary')
    before,tail=sql.split(start)
    flags=tail.split(end,1)[0]+') SELECT index_stay,kind,key_id,ra,coded FROM flags'
    with duckdb.connect(':memory:',config={'threads':'1','memory_limit':'3GB','preserve_insertion_order':'false'}) as con:
        for name in VIEWS:
            module,stem,_=SPECS[name]
            path=csv_path(ed if module=='ed' else hosp,stem)
            con.execute(f"CREATE TEMP VIEW {name} AS SELECT * FROM read_csv({quote(path)}, header=true,all_varchar=true,parallel=false,sample_size=2048)")
        con.execute(before)
        con.execute('CREATE TEMP TABLE unit_flags AS '+flags)
        con.execute('CREATE TEMP TABLE target(sid BIGINT PRIMARY KEY)')
        con.executemany('INSERT INTO target VALUES (?)',[(int(s),) for s in persons])
        units=con.execute("""SELECT u.subject_id::VARCHAR,u.kind,u.key_id::VARCHAR,i.intime,
                                       coalesce(f.ra,0),coalesce(f.coded,0)
                            FROM target t JOIN ra_prior_units u ON t.sid=u.subject_id
                            JOIN ra_index i ON i.stay_id=u.index_stay AND i.subject_id=u.subject_id
                            LEFT JOIN unit_flags f USING(index_stay,kind,key_id)""").fetchall()
    events=defaultdict(dict)
    for sid,kind,key,intime,ra,coded in units:
        key=(kind,key)
        if key in events[sid]:
            raise ValueError('Duplicate prior encounter')
        events[sid][key]=(intime,ra,coded)
    if set(events)!=set(persons) or any(sum(r[1] for r in v.values())!=1 for v in events.values()):
        raise ValueError('Index set or single-code definition disagrees with frozen review')
    return events
