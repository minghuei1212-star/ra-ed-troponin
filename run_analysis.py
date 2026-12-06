"""Rebuild the cohort, laboratory linkage, standardized estimates and bootstrap CIs."""
import argparse
import csv
import json
import platform
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
import numpy as np

from audit import EXPECTED, HERE, SPECS, quote
from lab_staging import stage_labs
from outcomes import SCENARIOS, check_labels, contrasts, export, find_source
from precision import TARGETS, run_bootstrap


def load_views(con, ed, hosp):
    for view, (module, stem, _) in SPECS.items():
        if view == "labevents":
            continue  # stage_labs streams labevents in patient/day-filtered chunks.
        source = find_source(ed if module == "ed" else hosp, stem)
        con.execute(f"CREATE TEMP VIEW {view} AS SELECT * FROM read_csv({quote(source)}, "
                    "header=true, all_varchar=true, parallel=false, sample_size=2048)")


def run_sql(con, name):
    con.execute((HERE / name).read_text(encoding="utf-8-sig"))


def require(observed, expected, label):
    if observed != expected:
        raise ValueError(f"{label} differs from the frozen releases: {observed} vs {expected}")


def build_tables(con, labfile):
    run_sql(con, "cohort.sql")
    lab_counts = stage_labs(con, labfile)
    for name in ("labs.sql", "summary.sql", "extra_summary.sql"):
        run_sql(con, name)
    return lab_counts


def export_base(con, destination):
    destination.mkdir()
    views = con.execute("SELECT view_name FROM duckdb_views() "
                        "WHERE starts_with(view_name,'output_') ORDER BY view_name").fetchall()
    for (name,) in views:
        con.execute(f"COPY (SELECT * FROM {name} ORDER BY ALL) "
                    f"TO {quote(destination / (name + '.csv'))} (HEADER,FORMAT CSV)")
    # The paper reports both result-row and distinct tested-person denominators.
    con.execute(f"""COPY (
        WITH received AS (
          SELECT c.ra_group,c.stay_id,
                 bool_or(r.measure_source <> 'comment_censored_ctnt_template') AS without_template
          FROM cohort c JOIN lab_window_rows r USING (stay_id)
          WHERE r.use_class='measurement' AND r.has_measurement
            AND r.link_status IN ('unique_hadm_match','unique_time_match')
          GROUP BY c.ra_group,c.stay_id
        )
        SELECT ra_group, count(*) FILTER (WHERE without_template) AS tested_without_template,
               count(*) AS tested_with_template
        FROM received GROUP BY ra_group ORDER BY ra_group
    ) TO {quote(destination / 'tested_by_parser_rule.csv')} (HEADER,FORMAT CSV)""")


def prepare_analysis_groups(con, labels):
    if labels is None:
        # The primary code-based comparison never consults a discharge note.
        con.execute("""CREATE TEMP TABLE baseline AS
            SELECT subject_id,ra_group,prior_coded_n,'not_used' AS note_status
            FROM cohort WHERE ra_group IN ('ra2','ra1','no_ra')""")
        return ("original_two_codes",), ("original_two_codes",)

    with labels.open(encoding="utf-8-sig", newline="") as handle:
        states = Counter(row["review_state"] for row in csv.DictReader(handle))
    require(states, {"human": 151, "outside_queue": 5408}, "complete blinded review")
    check_labels(con, labels, quote)
    return tuple(SCENARIOS), TARGETS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ed", type=Path, required=True)
    parser.add_argument("--hosp", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="New directory outside the code and data directories")
    parser.add_argument("--labels", type=Path, help="Optional completed, locally adjudicated mixed-label CSV")
    args = parser.parse_args()
    destination = args.out.resolve()
    if destination.exists() or any(destination.is_relative_to(p.resolve()) for p in (HERE, args.ed, args.hosp)):
        parser.error("Use a fresh private output directory outside this repository and the source directories.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temporary:
        working = Path(temporary)
        staging = working / "completed"
        staging.mkdir()
        with duckdb.connect(":memory:", config={
            "threads": "1", "memory_limit": "4GB", "preserve_insertion_order": "false",
            "temp_directory": str(working / "db_work")
        }) as con:
            load_views(con, args.ed, args.hosp)
            for view, count in EXPECTED.items():
                require(con.execute(f"SELECT count(*) FROM {view}").fetchone()[0], count, view)
            lab_counts = build_tables(con, find_source(args.hosp, "labevents"))
            counts = con.execute("""SELECT count(*),count(DISTINCT c.subject_id),count(DISTINCT c.stay_id),
                        sum(l.trop),count(*) FILTER(WHERE l.trop=1 AND (l.first_min IS NULL OR l.first_min<0))
                    FROM cohort c JOIN lab_status l USING(stay_id)""").fetchone()
            require(counts, (20978, 20978, 20978, 15720, 0), "index cohort and measurements")
            export_base(con, staging / "primary")
            scenarios, targets = prepare_analysis_groups(con, args.labels)
            points = staging / "comparisons"
            points.mkdir()
            contrasts(con, points, scenarios)
            intervals, checks = run_bootstrap(con, points, 2000, 20261206, targets)
            export(staging / "bootstrap_intervals.csv", intervals)
            export(staging / "point_checks.csv", checks)
        manifest = {
            "python": platform.python_version(), "numpy": np.__version__, "duckdb": duckdb.__version__,
            "label_source": "local_signed_review_and_algorithm" if args.labels else "codes_only",
            "scenarios": list(scenarios), "replicates": 2000, "seed": 20261206,
            "lab_staging": lab_counts
        }
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        staging.rename(destination)


if __name__ == "__main__":
    main()
