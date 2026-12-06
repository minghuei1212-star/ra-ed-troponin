"""Apply one named human reviewer's saved, attested decisions to a fresh private label file."""
import argparse
import csv
import hashlib
import json
import sqlite3
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path

from worklist import Worklist, valid_component


DECISION_MAP = {"supported": "explicit", "explicit_negative": "negative",
                "indeterminate": "ambiguous", "insufficient_source": "ambiguous",
                "no_mention": "no_mention"}
STATUSES = {"explicit", "ambiguous", "negative", "family_only", "no_mention", "no_note"}


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_rows(path, names, rows):
    with path.open("x", encoding="utf-8-sig", newline="") as handle:
        wr = csv.writer(handle)
        wr.writerow(names)
        wr.writerows(rows)


def read_reviews(folder, csv_file, reviewer):
    if csv_file is not None:
        return [r for r in read_rows(csv_file) if r["reviewer"] == reviewer]
    db = folder / "human_reviews.sqlite3"
    if not db.exists():
        return []
    conn = sqlite3.connect(db.resolve().as_uri()+"?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return list(map(dict, conn.execute("SELECT * FROM decisions WHERE reviewer=?", (reviewer,))))
    finally:
        conn.close()


def signed_latest(rows, queue, worklist):
    revisions = {}
    for row in rows:
        k = row["case_key"]
        if k not in queue:
            raise ValueError("Review source includes a case outside this review queue.")
        decision = row["decision"]
        rev = int(row["revision"])
        if decision == "pending":
            if rev != 0 or str(row["attested"]) != "0" or (row["reviewed_utc"] or "").strip():
                raise ValueError("Pending row contains an incompatible signature.")
        elif decision not in DECISION_MAP or rev < 1:
            raise ValueError("Unrecognized human decision or revision.")
        keyrev = (k, rev)
        if keyrev in revisions:
            raise ValueError("Ambiguous duplicate reviewer/case/revision.")
        revisions[keyrev] = row
    chosen = {}
    for (k, rev), row in sorted(revisions.items()):
        if rev == 0 and any(other_k == k and v > 0 for other_k, v in revisions):
            raise ValueError("A case has both a pending row and signed revisions.")
        if rev:
            chosen[k] = row
    for k, row in chosen.items():
        stamp = datetime.fromisoformat(row["reviewed_utc"].replace("Z","+00:00"))
        decision = row["decision"]
        names = {path.stem for path in worklist.note_files[k]}
        anchor = row["evidence_note_id"] or ""
        if str(row["attested"]) != "1" or not row["reason"].strip() or stamp.utcoffset() is None:
            raise ValueError("Latest human decision lacks attestation, reason, or a timezone-aware timestamp.")
        if (anchor and anchor not in names) or (decision in {"supported","explicit_negative"} and not anchor):
            raise ValueError("Latest human assertion lacks a valid eligible source note.")
        if decision == "no_mention" and (not names or worklist.counts[k] != len(names)):
            raise ValueError("No-mention decision has incomplete eligible source notes.")
    return chosen


def apply(private, reviewer, out_name, review_csv=None, aggregate_out=None):
    reviewer = reviewer.strip()
    if not reviewer or not valid_component(out_name):
        raise ValueError("A named reviewer and a single private output subdirectory are required.")
    qdir = private / "review"
    w = Worklist(qdir)
    labels = read_rows(private / "labels.csv")
    by_id = {r["subject_id"]: r for r in labels}
    if len(by_id) != len(labels) or any(not r["subject_id"] or r["note_status"] not in STATUSES for r in labels):
        raise ValueError("Invalid original labels.")
    cases = read_rows(qdir / "review_cases.csv")
    queue = {r["case_key"]: r for r in cases}
    by_subject = {r["subject_id"]: r for r in cases}
    if len(queue) != len(cases) or len(by_subject) != len(cases):
        raise ValueError("Review queue identifiers must be unique.")
    for r in cases:
        old = by_id.get(r["subject_id"])
        if not old or any(old[name] != r[name] for name in ("ra_group","note_status")):
            raise ValueError("Queue and frozen algorithm labels disagree.")
    evidence = signed_latest(read_reviews(qdir, review_csv, reviewer), queue, w)
    summary = {"all_people":len(labels), "in_review_queue":len(cases), "human_adjudicated":len(evidence),
               "queue_pending":len(cases)-len(evidence), "outside_queue":len(labels)-len(cases),
               "algorithm_retained":len(labels)-len(evidence)}
    if not evidence:
        return {**summary, "merged_labels_written":False}
    dest = private / out_name
    if dest.exists() or (aggregate_out is not None and aggregate_out.exists()):
        raise FileExistsError("Choose unused output paths for a new signed review snapshot.")
    data, transitions = [], Counter()
    changed = 0
    for r in labels:
        case = by_subject.get(r["subject_id"])
        decision = evidence.get(case["case_key"]) if case else None
        old = r["note_status"]
        new = DECISION_MAP[decision["decision"]] if decision else old
        origin = "human" if decision else "pending" if case else "outside_queue"
        changed += (old != new)
        data.append((r["subject_id"],r["ra_group"],new,old,origin,
                     decision["reviewer"] if decision else "", decision["revision"] if decision else "",
                     decision["reviewed_utc"] if decision else ""))
        transitions[(r["ra_group"], case["sample_role"] if case else "outside_queue", origin, old, new,
                     decision["decision"] if decision else "")] += 1
    tr_header = ("ra_group","sample_role","review_state","algorithm_note_status","final_note_status",
                 "human_decision","n_people")
    summary.update(merged_labels_written=True, changed_labels=changed)
    # Atomically publish the private file together with its exact input / decision snapshot.
    with tempfile.TemporaryDirectory(dir=private) as tmp:
        handoff = Path(tmp)/"output"
        handoff.mkdir()
        write_rows(handoff/"labels.csv", ("subject_id","ra_group","note_status","original_note_status",
                   "review_state","reviewer","revision","reviewed_utc"), data)
        snapshot = sorted((k, dict(v)) for k,v in evidence.items())
        record = {"reviewer":reviewer, "rule":"latest attested decision; pending retains algorithm",
                  "algorithm_labels_sha256":hashlib.sha256((private/"labels.csv").read_bytes()).hexdigest(),
                  "selected_decisions_sha256":hashlib.sha256(json.dumps(snapshot,sort_keys=True,
                      ensure_ascii=False,default=str).encode()).hexdigest(), **summary}
        (handoff/"manifest.json").write_text(json.dumps(record,ensure_ascii=False,indent=2), encoding="utf-8")
        write_rows(handoff/"aggregate_transitions.csv",tr_header,((*k,n) for k,n in sorted(transitions.items())))
        handoff.rename(dest)
    if aggregate_out is not None:
        # No identifiers, timestamps, excerpts, rationale text, or reviewer names in these rows.
        aggregate_out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=aggregate_out.parent) as tmp:
            staged=Path(tmp)/"summary.csv"
            staged.write_bytes((dest/"aggregate_transitions.csv").read_bytes())
            staged.rename(aggregate_out)
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--private",type=Path,required=True,help="Restricted directory containing labels.csv and review/")
    p.add_argument("--reviewer",required=True,help="Exactly the name/code entered into the review form")
    p.add_argument("--out-name",default="reviewed_v001",help="New subdirectory name, inside --private only")
    p.add_argument("--reviews-csv",type=Path,help="Use a previous worklist CSV export instead of the live SQLite file")
    p.add_argument("--aggregate-out",type=Path,help="Optional new CSV filename for anonymous transition counts")
    args = p.parse_args()
    result = apply(args.private,args.reviewer,args.out_name,args.reviews_csv,args.aggregate_out)
    print(json.dumps(result,ensure_ascii=False))


if __name__ == "__main__":
    main()
