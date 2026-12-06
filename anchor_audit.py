"""Classify the one signed supporting note per human-supported single-code patient.

Only aggregate counts leave the source environment. Other available notes are not
classified, so the audit does not rule out evidence in a different admission.
"""
import argparse
import csv
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("prior-code","ed","hosp","notes","private","out"):
        parser.add_argument("--"+arg, type=Path, required=True)
    parser.add_argument("--reviewer", required=True)
    parser.add_argument("--verify-export", type=Path, help="Optional previously exported latest reviewer CSV")
    args = parser.parse_args()
    from apply_reviews import read_rows, read_reviews, signed_latest
    from independence import prior_events
    from worklist import EXPORT_COLUMNS, Worklist
    folder = args.private/"review"
    cases = read_rows(folder/"review_cases.csv")
    queue = {r["case_key"]:r for r in cases}
    roles = Counter(r["sample_role"] for r in cases)
    if len(queue)!=151 or len({r["subject_id"] for r in cases})!=151 or roles!={
            "one_code":75,"random_control":75,"additional_screen_positive_control":1}:
        raise ValueError("Unexpected blinded queue")
    w = Worklist(folder)
    signed = signed_latest(read_reviews(folder,None,args.reviewer),queue,w)
    if set(signed)!=set(queue): raise ValueError("Expected 151 signed latest cases")
    agreement = ""
    if args.verify_export:
        export = signed_latest(read_reviews(folder,args.verify_export,args.reviewer),queue,w)
        if set(export)!=set(signed):raise ValueError("Incomplete export")
        if not all(str(signed[k][c]) == str(export[k][c]) for k in signed for c in EXPORT_COLUMNS):
            raise ValueError("Export differs from latest signatures")
        agreement = len(signed)
    notes = {d["evidence_note_id"]:queue[k]["subject_id"] for k,d in signed.items()
             if queue[k]["ra_group"]=="ra1" and d["decision"]=="supported"}
    n_supported = sum(queue[k]["ra_group"]=="ra1" and d["decision"]=="supported" for k,d in signed.items())
    if n_supported!=len(notes) or n_supported!=len(set(notes.values())):
        raise ValueError("Signed evidence must give one anchor per supported patient")
    categories = Counter()
    with_history = Counter()
    if notes:
        events = prior_events(args.prior_code,args.ed,args.hosp,set(notes.values()))
        from audit import csvopen
        from note_coverage import csv_path
        path = csv_path(args.notes,"discharge") if args.notes.is_dir() else args.notes
        seen = set()
        csv.field_size_limit(64*1024*1024)
        with csvopen(path) as f:
            reader = csv.reader(f)
            header = next(reader)
            fields = [header.index(c) for c in ("note_id","subject_id","hadm_id","charttime","storetime")]
            for row in reader:
                nid = row[fields[0]]
                if nid not in notes: continue
                _,sid,hadm,chart,stored = (row[i] for i in fields)
                visit = ("H",hadm)
                if nid in seen or notes[nid]!=sid or visit not in events[sid]:
                    raise ValueError("Unable to attribute signed anchor to a unique completed prior encounter")
                intime,ra,coded = events[sid][visit]
                if not chart or not stored or max(datetime.fromisoformat(chart), datetime.fromisoformat(stored))>=intime:
                    raise ValueError("Signed anchor not available pre-index")
                which = "same_coded_encounter" if ra else "different_encounter"
                categories[which] += 1
                with_history[which] += int(sum(v[2] for v in events[sid].values())>=2)
                seen.add(nid)
        if set(notes)!=seen: raise ValueError("Signed note missing from discharge source")
    if sum(categories.values())!=n_supported:raise ValueError("Anchor denominator mismatch")
    args.out.parent.mkdir(parents=True,exist_ok=True)
    with args.out.open("x",encoding="utf-8-sig",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["selected_anchor_relation","n_people","n_with_at_least_two_coded_prior_encounters",
                         "n_latest_signed_all_roles","n_export_agree_if_checked"])
        writer.writerow(["all_human_supported_one_code",n_supported,sum(with_history.values()),len(signed),agreement])
        for cat in ("same_coded_encounter","different_encounter"):
            writer.writerow([cat,categories[cat],with_history[cat],"",""])
    print("Selected human anchor audit complete; aggregates written.")

if __name__=="__main__":
    main()
