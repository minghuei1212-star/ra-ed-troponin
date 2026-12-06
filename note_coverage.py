"""Determine eligible prior hospital episodes and pre-index discharge-note coverage."""
import csv
from collections import Counter
from datetime import datetime
from pathlib import Path

from audit import HERE, SPECS, csvopen, quote, utc


GROUPS = ("ra2", "ra1", "no_ra", "limited_no_ra", "no_history")
VIEWS = ("edstays", "triage", "eddiagnosis", "patients", "admissions", "diagnoses_icd")
METADATA = ("subject_id", "hadm_id", "charttime", "storetime")
HEADER = (
    "ra_group", "n_people", "n_with_prior_hosp", "n_with_eligible_prior_note",
    "n_with_prior_note_any_time", "n_with_prior_chart_before_index_store_missing",
    "n_without_eligible_note_with_prior_chart_before_index_store_missing",
    "n_with_prior_note_chart_missing",
)


def csv_path(directory, stem):
    for suffix in (".csv.gz", ".csv"):
        path = directory / (stem + suffix)
        if path.is_file():
            return path
    raise FileNotFoundError(f"Missing input table {stem}")


def timestamp(value):
    return datetime.fromisoformat(value) if value.strip() else None


def coverage_rows(note_file, people, prior_admissions):
    # One person per index is enforced by the cohort loader. Sets count each
    # person once even if several notes or hospitalizations qualify.
    flags = {name: set() for name in ("linked", "eligible", "store_missing", "chart_missing")}
    hospitalized = {sid for sid, _ in prior_admissions}
    csv.field_size_limit(64 * 1024 * 1024)
    with csvopen(note_file) as stream:
        reader = csv.reader(stream, strict=True)
        header = next(reader)
        if any(header.count(name) != 1 for name in METADATA):
            raise ValueError("Unexpected discharge metadata header")
        positions = tuple(header.index(name) for name in METADATA)
        for record in reader:
            if len(record) != len(header):
                raise ValueError("Unexpected discharge column count")
            sid, hadm, chart, stored = (record[i] for i in positions)
            del record
            if (sid, hadm) not in prior_admissions:
                continue
            flags["linked"].add(sid)
            intime = people[sid][1]
            charttime = timestamp(chart)
            if charttime is None:
                flags["chart_missing"].add(sid)
                continue
            if charttime < intime:
                storetime = timestamp(stored)
                if storetime is None:
                    flags["store_missing"].add(sid)
                elif storetime < intime:
                    flags["eligible"].add(sid)

    def count_groups(ids):
        return Counter(people[sid][0] for sid in ids)

    counts = [count_groups(ids) for ids in (
        people, hospitalized, flags["eligible"], flags["linked"], flags["store_missing"],
        flags["store_missing"] - flags["eligible"], flags["chart_missing"],
    )]
    return [(g, *(count[g] for count in counts)) for g in GROUPS]


def load_cohort(ed, hosp):
    import duckdb

    with duckdb.connect(":memory:", config={
        "threads": "1", "memory_limit": "3GB", "preserve_insertion_order": "false",
    }) as con:
        for name in VIEWS:
            module, stem, _ = SPECS[name]
            path = csv_path(ed if module == "ed" else hosp, stem)
            con.execute(f"CREATE TEMP VIEW {name} AS SELECT * FROM read_csv({quote(path)}, "
                        "header=true, all_varchar=true, parallel=false, sample_size=2048)")
        con.execute((HERE / "cohort.sql").read_text(encoding="utf-8-sig"))
        people = {}
        expected_hospitalized = set()
        for sid, group, intime, n_hosp in con.execute(
            "SELECT subject_id::VARCHAR, ra_group, intime, prior_hosp FROM cohort"
        ).fetchall():
            if sid in people or group not in GROUPS or intime is None:
                raise ValueError("Cohort integrity check failed")
            people[sid] = (group, intime)
            if n_hosp:
                expected_hospitalized.add(sid)
        admissions = set(con.execute("""
            SELECT c.subject_id::VARCHAR, u.key_id::VARCHAR
            FROM cohort c JOIN ra_prior_units u
              ON c.subject_id = u.subject_id AND c.stay_id = u.index_stay
            WHERE u.kind='H'
        """).fetchall())
        if expected_hospitalized != {sid for sid, _ in admissions}:
            raise ValueError("Prior hospitalization denominator check failed")
    return people, admissions
