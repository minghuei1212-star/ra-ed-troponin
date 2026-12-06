"""End-to-end smoke test on four invented persons. Uses no research data."""
import csv
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import duckdb

from audit import SPECS
from outcomes import contrasts
from precision import run_bootstrap
from run_analysis import build_tables, export_base, load_views, prepare_analysis_groups


def write_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(fields.split())
        writer.writerows(rows)


def make_tables(root):
    ed, hosp = root / "ed", root / "hosp"
    ed.mkdir()
    hosp.mkdir()
    rows = {table: [] for table in SPECS}
    arrival = datetime(2080, 5, 1, 10)
    for person in range(1, 5):
        stay = 10 + person
        rows["edstays"].append((person, stay, "", arrival, arrival + timedelta(hours=2), "HOME"))
        rows["triage"].append((person, stay, "chest pain", 2))
        rows["patients"].append((person, "F", 55, 2080))
        for i in (1, 2):
            admission = person * 10 + i
            start = arrival - timedelta(days=30*i)
            rows["admissions"].append((person, admission, start, start + timedelta(days=1)))
            code = "M069" if person <= 2 else "I10"
            rows["diagnoses_icd"].append((person, admission, code, 10))
    rows["d_labitems"].append((51003, "Troponin T", "Blood", "Chemistry"))
    # Text result after ED departure; numeric result from the other study arm;
    # reference-only text on a third synthetic person must not count as a draw.
    specimens = [
        (1, 60, "", "___", "<0.037. ABC > 1.2 ng/mL suggests acute MI."),
        (3, 40, "0.15", "0.15", ""),
        (4, 30, "", "", "ABC > 1.2 ng/mL suggests acute MI.")
    ]
    for i, (person, minutes, number, value, note) in enumerate(specimens, 1):
        rows["labevents"].append((person, "", i, 51003, arrival + timedelta(minutes=minutes),
                                   arrival + timedelta(hours=3), value, number, note))
    for table, (module, stem, fields) in SPECS.items():
        write_csv((ed if module == "ed" else hosp) / (stem + ".csv"), fields, rows[table])
    return ed, hosp


class PipelineSmokeTest(unittest.TestCase):
    def test_linkage_overlap_and_intervals(self):
        with TemporaryDirectory() as tmp, duckdb.connect(":memory:") as con:
            root = Path(tmp)
            ed, hosp = make_tables(root)
            load_views(con, ed, hosp)
            build_tables(con, hosp / "labevents.csv")
            self.assertEqual(con.execute(
                "SELECT ra_group, count(*), sum(trop), min(first_min), sum(any_report_after_exit) "
                "FROM cohort JOIN lab_status USING(stay_id) GROUP BY ALL ORDER BY ra_group"
            ).fetchall(), [("no_ra", 2, 1, 40.0, 1), ("ra2", 2, 1, 60.0, 1)])
            export_base(con, root / "primary")
            with (root / "primary" / "tested_by_parser_rule.csv").open() as stream:
                self.assertEqual(list(csv.reader(stream))[1:], [["no_ra", "1", "1"], ["ra2", "0", "1"]])
            scenarios, targets = prepare_analysis_groups(con, None)
            points = root / "points"
            points.mkdir()
            contrasts(con, points, scenarios, validate_baseline=False)
            results, checks = run_bootstrap(con, points, 32, 20261206, targets)
            self.assertEqual([r["standardized_difference"] for r in results], [0, 20.0])
            self.assertEqual(len(checks), 12)
            self.assertTrue(all(r["passed"] for r in checks))
            self.assertTrue(all(r["n_valid"] > 0 for r in results))


if __name__ == "__main__":
    unittest.main()
