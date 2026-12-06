"""Source-table schema and shared file helpers."""
import gzip
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPECS = {
    "edstays": ("ed", "edstays", "subject_id stay_id hadm_id intime outtime disposition"),
    "triage": ("ed", "triage", "subject_id stay_id chiefcomplaint acuity"),
    "eddiagnosis": ("ed", "diagnosis", "subject_id stay_id icd_code icd_version"),
    "patients": ("hosp", "patients", "subject_id gender anchor_age anchor_year"),
    "admissions": ("hosp", "admissions", "subject_id hadm_id admittime dischtime"),
    "diagnoses_icd": ("hosp", "diagnoses_icd", "subject_id hadm_id icd_code icd_version"),
    "d_labitems": ("hosp", "d_labitems", "itemid label fluid category"),
    "labevents": ("hosp", "labevents", "subject_id hadm_id labevent_id itemid charttime storetime value valuenum comments"),
}
EXPECTED = {"edstays":425087, "triage":425087, "eddiagnosis":899050}


def utc():
    return datetime.now(timezone.utc).isoformat()


def quote(s):
    return "'" + str(s).replace("'", "''") + "'"


def csvopen(path):
    return (gzip.open if path.suffix == ".gz" else open)(path, "rt", encoding="utf-8-sig", newline="")
