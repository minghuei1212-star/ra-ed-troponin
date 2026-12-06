"""Recompute RA chest-pain outcomes using the frozen cohort, assay rules and local labels.

All subject-level inputs and intermediate objects stay on the authorized machine.
The output directory holds only aggregated tables, hashes and provenance.
"""
import argparse
import csv
import hashlib
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

STATES = {"explicit", "provisional", "ambiguous", "negative", "family_only", "no_mention", "no_note"}
GROUPS = {"ra2": 68, "ra1": 84, "no_ra": 5407}
SCENARIOS = {
    "original_two_codes": ("b.ra_group='ra2'", "b.ra_group='no_ra'"),
    "two_codes_or_one_with_explicit": (
        "(b.ra_group='ra2' OR (b.ra_group='ra1' AND b.note_status='explicit'))",
        "b.ra_group='no_ra'"),
    "symmetric_screen": (
        "(b.ra_group='ra2' OR (b.ra_group='ra1' AND b.note_status='explicit'))",
        "(b.ra_group='no_ra' AND b.note_status<>'explicit')"),
    "symmetric_two_coded_episodes": (
        "(b.ra_group='ra2' OR (b.ra_group='ra1' AND b.note_status='explicit' AND b.prior_coded_n>=2))",
        "(b.ra_group='no_ra' AND b.note_status<>'explicit' AND b.prior_coded_n>=2)"),
    "symmetric_note_available_two_coded": (
        "(b.note_status<>'no_note' AND b.prior_coded_n>=2 AND (b.ra_group='ra2' OR (b.ra_group='ra1' AND b.note_status='explicit')))",
        "(b.ra_group='no_ra' AND b.note_status NOT IN ('explicit','no_note') AND b.prior_coded_n>=2)"),
    "any_prior_code": ("b.ra_group IN ('ra2','ra1')", "b.ra_group='no_ra'"),
}
# These are aggregate baseline anchors from the completed v1.3 feasibility audit.
BASELINE_VALUES = {
    "n_case": 68, "n_control": 5407, "no_record_case": 9, "no_record_control": 1275,
    "within_hour_case": 27, "within_hour_control": 2119, "tested_case": 59, "tested_control": 4132,
    "crude_median_case": 67, "crude_median_control": 59, "standardized_no_record_difference": -0.024952250347070465,
    "no_record_common_case": 68, "no_record_common_control": 2314,
    "time_common_case": 58, "time_common_control": 1785, "time_common_case_median": 64, "time_common_control_median": 56,
}
TABLES = {
    "arm_endpoints": "SELECT * FROM output_endpoints WHERE ra_group IN ('ra2','no_ra')",
    "crude_contrasts": "SELECT * FROM output_crude_difference",
    "standardized_contrasts": "SELECT * FROM output_standardized_difference",
    "arm_times": "SELECT * FROM output_tested_minutes WHERE ra_group IN ('ra2','no_ra')",
    "standardized_times": "SELECT * FROM output_comparable_minutes",
    "disposition_coverage": "SELECT * FROM output_coverage WHERE ra_group IN ('ra2','no_ra')",
    "esi_endpoints": "SELECT * FROM output_esi WHERE ra_group IN ('ra2','no_ra')",
    "arm_background": "SELECT * FROM output_groups WHERE ra_group IN ('ra2','no_ra')",
}

def utc():
    return datetime.now(timezone.utc).isoformat()

def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def find_source(folder, stem):
    for ext in (".csv.gz", ".csv"):
        path = folder/(stem+ext)
        if path.is_file():
            return path
    raise ValueError("Missing source table " + stem)

def query(con, sql):
    cur = con.execute(sql)
    names = [x[0] for x in cur.description]
    return [dict(zip(names, row)) for row in cur.fetchall()]

def export(path, rows):
    if not rows:
        raise ValueError("Aggregate table empty " + path.stem)
    with path.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

def check_labels(con, path, quote):
    con.execute("""CREATE TEMP TABLE labels AS SELECT try_cast(subject_id AS BIGINT) AS subject_id,
        ra_group, note_status FROM read_csv(""" + quote(path) + """, header=true, all_varchar=true)""")
    valid = query(con, """SELECT count(*) AS n, count(DISTINCT subject_id) AS n_unique,
        count(*) FILTER (WHERE l.subject_id IS NULL OR c.subject_id IS NULL OR l.ra_group IS DISTINCT FROM c.ra_group) AS unmatched
        FROM labels l LEFT JOIN cohort c USING(subject_id)""")[0]
    if valid["n"] != valid["n_unique"] or valid["unmatched"]:
        raise ValueError("Labels missing a valid unique subject or disagree with the frozen group")
    counts = dict(con.execute("SELECT ra_group,count(*) FROM labels GROUP BY ra_group").fetchall())
    if counts != GROUPS:
        raise ValueError("Expected the complete RA2, RA1 and original comparison groups")
    states = {r[0] for r in con.execute("SELECT DISTINCT note_status FROM labels").fetchall()}
    if not states <= STATES:
        raise ValueError("Unrecognized or empty note_status")
    availability = dict(con.execute("""SELECT ra_group, count(*) FILTER(WHERE note_status<>'no_note')
        FROM labels GROUP BY ra_group""").fetchall())
    if availability != {"ra2":68, "ra1":75, "no_ra":3909}:
        raise ValueError("Pre-index note-availability denominators disagree with the frozen metadata audit")
    con.execute("""CREATE TEMP TABLE baseline AS
        SELECT c.subject_id,c.ra_group,c.prior_coded_n,l.note_status
        FROM cohort c JOIN labels l USING(subject_id)""")

def to_public(row):
    result = {}
    for col, value in row.items():
        if col == "ra_group":
            result["arm"] = {"ra2":"case","no_ra":"control"}[value]
        else:
            result[col.replace("ra2","case").replace("no_ra","control")] = value
    return result

def baseline_check(tables):
    end = {(r["arm"],r["endpoint"]):r for r in tables["arm_endpoints"]}
    time = {r["arm"]:r for r in tables["arm_times"]}
    adj = next(r for r in tables["standardized_contrasts"] if r["endpoint"]=="no_unique_troponin_by_exit")
    timed = tables["standardized_times"][0]
    observed = dict(
        standardized_no_record_difference=adj["standardized_rd_descriptive"],
        no_record_common_case=adj["n_overlap_case"], no_record_common_control=adj["n_overlap_control"],
        time_common_case=timed["n_supported_case"], time_common_control=timed["n_supported_control"],
        time_common_case_median=timed["case_median_minutes"], time_common_control_median=timed["standardized_control_median_minutes"])
    for arm in ("case","control"):
        no = end[arm,"no_unique_troponin_by_exit"]
        observed["n_"+arm] = no["n_people"]
        observed["no_record_"+arm] = no["n_observed"]
        observed["within_hour_"+arm] = end[arm,"unique_troponin_within_60min"]["n_observed"]
        observed["tested_"+arm] = time[arm]["n_tested"]
        observed["crude_median_"+arm] = time[arm]["median_minutes_recorded_tests"]
    checks = [dict(metric=k, expected=v, observed=observed[k], passed=math.isclose(float(observed[k]),v,abs_tol=1e-10,rel_tol=1e-11))
              for k,v in BASELINE_VALUES.items()]
    if not all(r["passed"] for r in checks):
        raise ValueError("The original two-code comparison failed baseline endpoint/time replication")
    return checks

def contrasts(con, staged, scenarios, validate_baseline=True):
    outputs = {k:[] for k in TABLES}
    flow = []
    for s in scenarios:
        case, ctrl = SCENARIOS[s]
        con.execute(f"""UPDATE cohort c SET ra_group=CASE WHEN {case} THEN 'ra2'
            WHEN {ctrl} THEN 'no_ra' ELSE 'excluded' END FROM baseline b WHERE c.subject_id=b.subject_id""")
        armflow = query(con, """SELECT b.ra_group AS original_group,b.note_status,
            CASE c.ra_group WHEN 'ra2' THEN 'case' WHEN 'no_ra' THEN 'control' ELSE 'excluded' END AS arm,
            count(*) AS n_people FROM cohort c JOIN baseline b USING(subject_id) GROUP BY ALL ORDER BY ALL""")
        flow.extend(dict(scenario=s,**r) for r in armflow)
        tables = {k:[dict(scenario=s,**to_public(r)) for r in query(con,sql+" ORDER BY ALL")] for k,sql in TABLES.items()}
        denom = {"case":0,"control":0}
        for row in armflow:
            if row["arm"] in denom:
                denom[row["arm"]] += row["n_people"]
        for r in tables["arm_endpoints"]:
            if r["n_people"] != denom[r["arm"]] or r["n_people"] != r["n_stays"]:
                raise ValueError("Scenario denominator reconciliation failed")
        for r in tables["arm_times"]:
            if r["n_tested"] != r["n_tested_with_valid_time"]:
                raise ValueError("A measured troponin lacks a usable time")
        if s == "original_two_codes" and validate_baseline:
            export(staged/"baseline_reproduction.csv",baseline_check(tables))
        for k, rows in tables.items():
            outputs[k].extend(rows)
    export(staged/"scenario_membership_counts.csv",flow)
    for k, rows in outputs.items():
        export(staged/(k+".csv"), rows)
