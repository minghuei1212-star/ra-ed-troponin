"""Bounded-memory, one-pass emergency-visit laboratory linkage."""
import csv
import gzip
import math
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path

DICTIONARY_SQL = r"""
CREATE TEMP TABLE lab_dictionary AS
WITH labels AS (
    SELECT try_cast(itemid AS BIGINT) AS itemid, label, fluid, category,
           trim(regexp_replace(lower(coalesce(label,'')), '[^a-z0-9]+', ' ', 'g')) AS norm,
           lower(trim(coalesce(fluid,''))) IN ('blood','whole blood','serum','plasma') AS is_blood
    FROM d_labitems
), classify AS (
    SELECT *,
        regexp_matches(norm, 'troponin|(^| )(hs ?)?(c?tn[ti]|trop ?[it]|trop)( |$)') AS candidate,
        regexp_matches(norm, 'delta|change|ratio|percentile|reference|interpret|comment|panel|order|cancel|control|index|baseline to') AS derived_or_nonmeasurement
    FROM labels
)
SELECT *,
    CASE
        WHEN NOT candidate THEN 'other'
        WHEN NOT is_blood AND lower(trim(coalesce(fluid,''))) NOT IN ('','unknown','other','other body fluid') THEN 'nonblood'
        WHEN derived_or_nonmeasurement OR NOT is_blood THEN 'review'
        WHEN regexp_full_match(norm, '((high sensitivity|high sensitive|hs|hs cardiac|cardiac|poc|point of care) )*(troponin [it]|trop ?[it]|c?tn[ti]|hs ?c?tn[ti])( (high sensitivity|high sensitive|hs|poc|point of care|5th gen|5th generation|stat|quantitative|qualitative|baseline|blood|serum|plasma|hs stat|[0-9]+ (h|hr|hrs|hour|hours)))*')
            THEN 'measurement'
        ELSE 'review'
    END AS use_class
FROM classify;

"""

# CSV exports use ISO timestamps. Cheap day filtering is deliberately wider
# than the closed encounter interval; parsed datetimes enforce the precise rule.
FIELDS = ['subject_id', 'charttime', 'itemid', 'hadm_id', 'storetime', 'valuenum', 'value', 'comments']
CANCEL = re.compile(r'^(?:CANCEL|NOT (?:DONE|PERFORMED|MEASURED)|HEMOLY[ZS]ED|QNS\b|TNP\b|UNABLE|INSUFFICIENT|NO (?:SPECIMEN|SAMPLE)|SPECIMEN (?:REJECTED|HEMOLY[ZS])|TEST (?:CANCEL|NOT ))', re.I)
PLACEHOLDER = {'', '___', 'SEE COMMENT', 'SEE COMMENTS', 'SEE BELOW', 'COMMENT', 'COMMENTS'}
RESULT = re.compile(
    r'(?:(?:RESULT|TROPONIN [IT])\s*[:=]\s*)?'
    r'(?:(?:<=?|>=?|≤|≥|LESS THAN(?: OR EQUAL TO)?|GREATER THAN(?: OR EQUAL TO)?|EQUAL TO)\s*)?'
    r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:E[+-]?[0-9]+)?'
    r'(?:\s*(?:NG|UG|PG)\s*/\s*(?:ML|L))?\.?', re.I)
QUAL = re.compile(r'NEG(?:ATIVE)?|POS(?:ITIVE)?|DETECTED|NOT DETECTED|UNDETECTABLE|BELOW (?:THE )?(?:LIMIT OF (?:DETECTION|QUANTITATION)|DETECTION LIMIT)', re.I)
LINKED = {'unique_hadm_match','unique_time_match'}



# The first inequality is a censored patient result. The second, always
# followed by "suggests acute MI", is an interpretation threshold. Match
# the whole comment and count only the former; never extract thresholds
# from an unlabelled reference paragraph. limit application to blood TnT.
_TNT_N = r'(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:E[+-]?[0-9]+)?'
_TNT_OP = r'(?:<=?|>=?|≤|≥|(?:LESS|GREATER)\s+THAN(?:\s+OR\s+EQUAL\s+TO)?)'
_TNT_COMMENT = re.compile(
    _TNT_OP + r'\s*' + _TNT_N + r'(?:\s*NG\s*/\s*ML)?\s*\.\s*'
    r'(?P<marker>[A-Z]{1,16})\s*(?:>|GREATER\s+THAN)\s*' + _TNT_N
    + r'\s*NG\s*/\s*ML\s+SUGGESTS\s+ACUTE\s+MI\s*\.', re.I | re.ASCII)
_TNT_NONPATIENT = {'QC','CONTROL','CONTROLS','CALIBRATOR','CALIBRATION',
                   'REFERENCE','RANGE','INTERVAL','THRESHOLD','CUTOFF','CANCEL',
                   'CANCELLED','CANCELED','CORRECTED','RETRACTED','BLANK','STANDARD'}


def measured(valuenum, value, comments, itemid=None):
    v = value.strip()
    note = comments.strip()
    missing_value = v.upper().rstrip(' .:') in PLACEHOLDER
    text = note if missing_value else v
    # When a lab records explicit invalidation, do not count a coexisting
    # numeric field as proof of a valid measurement.
    if CANCEL.match(v) or CANCEL.match(note):
        return False, 'unusable_or_cancelled'
    try:
        if math.isfinite(float(valuenum)):
            return True, 'numeric'
    except (ValueError, TypeError):
        pass
    if str(itemid)=='51003' and missing_value:
        match = _TNT_COMMENT.fullmatch(note)
        if match and match.group('marker').upper() not in _TNT_NONPATIENT:
            return True, 'comment_censored_ctnt_template'
    # Never fish for a number within the prose or an unlabelled reference
    # interval. A second line must be explicitly labelled as an annotation.
    head, _, tail = text.partition('\n')
    if tail and not re.match(r'^(?:REFERENCE|INTERPRETATION|METHOD|NORMAL RANGE)\b', tail.strip(), re.I):
        return False, 'other_text'
    if RESULT.fullmatch(head.strip()) or QUAL.fullmatch(head.strip().rstrip('.')):
        return True, 'comment_measurement' if missing_value else 'text_measurement'
    return False, 'empty' if text in ('','___') else 'other_text'


def iso_day(value):
    # Return None on unexpected formats so that the exact check can fail
    # explicitly or handle them rather than silently dropping a record.
    return value[:10] if len(value)>=10 and value[4]=='-' and value[7]=='-' else None


def scan_rows(path, bounds):
    """Yield only target persons and candidate ED calendar days, in file order."""
    try:
        import pandas as pd
    except ImportError:
        pd = None
    path = Path(path)
    if pd is not None:
        # dtype and null policy preserve censored textual values. The C engine
        # projects just eight columns and holds one bounded chunk in memory.
        ids = list(bounds)
        starts = {k:v[0] for k,v in bounds.items()}
        ends = {k:v[1] for k,v in bounds.items()}
        total = 0
        with pd.read_csv(path, chunksize=100_000, usecols=FIELDS, dtype=str, engine='c',
                         encoding='utf-8-sig', na_filter=False) as reader:
            for batch in reader:
                total += len(batch)
                subset = batch.loc[batch['subject_id'].isin(ids)]
                if not subset.empty:
                    day = subset['charttime'].str.slice(0,10)
                    canonical = day.str.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
                    keep = (~canonical | (day.ge(subset['subject_id'].map(starts))
                                          & day.le(subset['subject_id'].map(ends))))
                    yield from subset.loc[keep, FIELDS].itertuples(index=False, name=None)
                if total % 10_000_000 == 0:
                    print('labevents rows read:',total,flush=True)
        print('labevents rows read:',total,flush=True)
        return
    opener = gzip.open if path.suffix.lower()=='.gz' else open
    csv.field_size_limit(64*1024*1024)
    with opener(path, 'rt', encoding='utf-8-sig', newline='') as handle:
        reader = csv.reader(handle)
        header = next(reader)
        inds = [header.index(field) for field in FIELDS]
        si, ti = inds[:2]
        for row in reader:
            bound = bounds.get(row[si])
            if bound:
                d = iso_day(row[ti])
                if d is None or bound[0] <= d <= bound[1]:
                    yield tuple(row[i] for i in inds)


def flush(conn, rows):
    if rows:
        conn.executemany('INSERT INTO lab_window_rows VALUES (?,?,?,?,?,?,?,?,?)', rows)
        rows.clear()


def parsed_time(raw):
    return datetime.fromisoformat(raw) if raw else None


def stage_labs(con, path):
    """Create lab_dictionary, blood_staging and classified lab_window_rows.

    cohort has one index ED visit per person. All same-person ED visits that
    actually intersect the index interval participate in ambiguity checks.
    Space is bounded by small dictionaries, one chunk and troponin-only rows.
    """
    con.execute(DICTIONARY_SQL)
    dictionary = {str(i):(bool(b),u) for i,b,u in con.execute(
        'SELECT itemid,is_blood,use_class FROM lab_dictionary WHERE is_blood OR candidate').fetchall()}
    visits = con.execute('SELECT subject_id,stay_id,intime,outtime FROM cohort').fetchall()
    index = {str(s):(int(k),a,b) for s,k,a,b in visits}
    if len(index)!=len(visits):
        raise ValueError('Lab staging requires one index visit per person')
    bounds = {s:(a.date().isoformat(), b.date().isoformat()) for s,(_,a,b) in index.items()}
    windows = defaultdict(list)
    for s,k,h,a,b in con.execute("""
        SELECT DISTINCT c.subject_id, try_cast(e.stay_id AS BIGINT), try_cast(e.hadm_id AS BIGINT),
                        try_cast(e.intime AS TIMESTAMP), try_cast(e.outtime AS TIMESTAMP)
        FROM cohort c JOIN edstays e ON try_cast(e.subject_id AS BIGINT)=c.subject_id
            AND try_cast(e.intime AS TIMESTAMP)<=c.outtime
            AND try_cast(e.outtime AS TIMESTAMP)>=c.intime
    """).fetchall():
        windows[str(s)].append((int(k),str(h) if h is not None else '',a,b))
    for subj,(key,a,b) in index.items():
        if not any(k==key and a==x and b==y for k,_,x,y in windows[subj]):
            raise ValueError('An index ED window could not be reconstructed')
    con.execute("""CREATE TEMP TABLE lab_window_rows (
        stay_id BIGINT, itemid BIGINT, is_blood BOOLEAN, use_class VARCHAR, link_status VARCHAR,
        has_measurement BOOLEAN, taken_at TIMESTAMP, reported_at TIMESTAMP, measure_source VARCHAR)""")
    con.execute("CREATE TEMP TABLE blood_staging(stay_id BIGINT, measured TINYINT, registered TINYINT)")
    pending = []
    blood = {}
    source_rows = index_rows = troponin_rows = 0
    for subj,chart,item,hadm,store,num,val,comment in scan_rows(path,bounds) if index else ():
        source_rows += 1
        meta = dictionary.get(item)
        if meta is None or not chart:
            continue
        taken = parsed_time(chart)
        stay,a,b = index[subj]
        if not a<=taken<=b:
            continue
        index_rows+=1
        is_blood,usage = meta
        if usage=='other' and blood.get(stay)==1:
            continue
        matches = [(k,h) for k,h,ed_a,ed_b in windows[subj] if ed_a<=taken<=ed_b]
        same_hadm = [k for k,h in matches if h and h==hadm]
        if len(same_hadm)==1:
            link = 'unique_hadm_match' if same_hadm[0]==stay else 'belongs_to_other_visit'
        elif len(matches)>1:
            link = 'overlap_uncertain'
        elif not hadm:
            link = 'unique_time_match'
        else:
            link = 'hadm_uncertain'
        # Ordinary blood tests preserve the prior audit's rule that free-text
        # comments are parsed only for candidate troponin assays.
        yes,source = measured(num,val,comment if usage!='other' else '',item)
        if is_blood and link in LINKED:
            blood[stay] = max(blood.get(stay,0), int(yes))
        if usage!='other':
            troponin_rows += 1
            pending.append((stay,int(item),is_blood,usage,link,yes,taken,parsed_time(store),source))
            if len(pending)>=4096:
                flush(con,pending)
    flush(con,pending)
    blood_rows=[(s,n,1) for s,n in blood.items()]
    for start in range(0,len(blood_rows),4096):
        con.executemany('INSERT INTO blood_staging VALUES (?,?,?)',blood_rows[start:start+4096])
    counts={'candidate_person_day_rows':source_rows, 'indexed_blood_or_candidate_rows':index_rows,
            'compact_troponin_rows':troponin_rows,'visits_with_registered_blood':len(blood)}
    print('lab staging complete:',counts,flush=True)
    return counts
