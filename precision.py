"""Patient bootstrap for the standardized ED chest-pain estimates.

Each resample holds the original arm sizes fixed and draws people with replacement
independently within arms. Category multinomial sampling is exactly equivalent for
these estimators because all people within a stratum and test-time category contribute
identically. The common-support strata and weights are re-estimated in every sample.
"""
import argparse
import csv
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
import numpy as np

from outcomes import SCENARIOS

TARGETS = ("original_two_codes", "two_codes_or_one_with_explicit", "symmetric_screen",
           "symmetric_note_available_two_coded")
ENDPOINT_NAMES = ("no_record_by_exit", "time_among_tested")

@dataclass
class Counts:
    counts: np.ndarray
    stratum: np.ndarray
    time: np.ndarray
    tested: np.ndarray

@dataclass
class Dataset:
    case: Counts
    control: Counts
    time_values: np.ndarray
    # Index 0 is a special cell for incomplete stratification covariates.
    n_strata: int

def pack(rows):
    # Input already comprises only aggregate within-device cell counts.
    strata = sorted({tuple(r[2:8]) for r in rows if r[1]})
    mapping = {s:i+1 for i,s in enumerate(strata)}
    times = sorted({r[8] for r in rows if r[8] is not None})
    tmap = {t:i for i,t in enumerate(times)}
    arrays = {}
    for arm in ("case","control"):
        part = [r for r in rows if r[0] == arm]
        counts = np.asarray([int(r[9]) for r in part],dtype=np.int64)
        s = np.asarray([mapping[tuple(r[2:8])] if r[1] else 0 for r in part],dtype=np.intp)
        t = np.asarray([tmap[r[8]] if r[8] is not None else -1 for r in part],dtype=np.intp)
        arrays[arm] = Counts(counts,s,t,t>=0)
    return Dataset(arrays["case"],arrays["control"],np.asarray(times,dtype=float),len(strata)+1)

def bins(indices, count, size):
    return np.bincount(indices,weights=count,minlength=size)

def median(values, mass, total):
    # First value reaching half mass, with original SQL's tolerance for exact ties.
    cumulative = np.cumsum(mass,dtype=float)
    ix = np.searchsorted(cumulative,total*(0.5-1e-14),side="left")
    return float(values[ix])

def measures(data, cases, controls):
    a,b = data.case,data.control
    sa = bins(a.stratum,cases,data.n_strata)
    sb = bins(b.stratum,controls,data.n_strata)
    ta = bins(a.stratum[a.tested],cases[a.tested],data.n_strata)
    tb = bins(b.stratum[b.tested],controls[b.tested],data.n_strata)
    result = []
    for is_time,aa,bb in ((False,sa,sb),(True,ta,tb)):
        common = (aa>0)&(bb>0)
        common[0] = False
        n_a = int(aa[common].sum())
        n_b = int(bb[common].sum())
        weighted_a = weighted_b = float("nan")
        if n_a and n_b:
            if is_time:
                ratio = np.divide(aa,bb,out=np.zeros_like(aa),where=common)
                acount = cases[a.tested]*common[a.stratum[a.tested]]
                bcount = controls[b.tested]*ratio[b.stratum[b.tested]]
                mass_a = bins(a.time[a.tested],acount,len(data.time_values))
                mass_b = bins(b.time[b.tested],bcount,len(data.time_values))
                weighted_a = median(data.time_values,mass_a,n_a)
                weighted_b = median(data.time_values,mass_b,n_a)
            else:
                weighted_a = float((sa-ta)[common].sum()/n_a)
                weighted_b = float(np.dot(sa[common],(sb-tb)[common]/sb[common])/n_a)
        result.append((weighted_a-weighted_b,weighted_a,weighted_b,n_a,n_b,int(common.sum()),
                       int((aa[common]==1).sum()),int((bb[common]==1).sum())))
    return result

def bootstrap(data, n_reps, rng):
    point = measures(data,data.case.counts,data.control.counts)
    a,b = data.case.counts,data.control.counts
    n_a,n_b = int(a.sum()),int(b.sum())
    if not n_a or not n_b:
        raise ValueError("Empty resampling arm")
    p_a,p_b = a/n_a,b/n_b
    draws = np.empty((n_reps,2,8),dtype=float)
    for i in range(n_reps):
        draws[i] = measures(data,rng.multinomial(n_a,p_a),rng.multinomial(n_b,p_b))
    return point,draws

def count_cells(con, name):
    case,ctrl = SCENARIOS[name]
    return con.execute(f"""WITH members AS (
      SELECT c.*, CASE WHEN {case} THEN 'case' WHEN {ctrl} THEN 'control' END AS arm,
        (c.age>=18 AND c.sex IN ('F','M') AND c.cad IN (0,1) AND c.prior_n IS NOT NULL AND
         c.prior_hosp IS NOT NULL AND c.days_since_last>=0) AS complete_covariates, ls.first_min, ls.trop
      FROM cohort c JOIN baseline b USING(subject_id) JOIN lab_status ls USING(stay_id)
    )
    SELECT arm,complete_covariates,floor(least(age,90)/10)::integer AS age_decade,sex,cad,
           CASE WHEN prior_n<=1 THEN 0 WHEN prior_n<=3 THEN 1 ELSE 2 END AS prior_band,
           prior_hosp>0 AS inpatient,days_since_last<=365 AS recent,
           CASE WHEN trop=1 AND first_min>=0 THEN first_min END AS event_min,
           count(*) AS n FROM members WHERE arm IS NOT NULL GROUP BY ALL ORDER BY ALL
    """).fetchall()

def refs(folder, name):
    def get(f):
        with (folder/f).open(encoding="utf-8-sig",newline="") as stream:
            return next(r for r in csv.DictReader(stream) if r["scenario"]==name and
                        r.get("endpoint","no_unique_troponin_by_exit")=="no_unique_troponin_by_exit")
    rd = get("standardized_contrasts.csv")
    ti = get("standardized_times.csv")
    return (
        [float(rd[c]) for c in ("standardized_rd_descriptive","p_case_overlap","p_control_standardized_to_case",
                                "n_overlap_case","n_overlap_control","n_overlap_strata")],
        [float(ti[c]) for c in ("descriptive_difference_minutes","case_median_minutes","standardized_control_median_minutes",
                                "n_supported_case","n_supported_control","n_joint_tested_strata")],
        [int(rd["all_case"]),int(rd["all_control"])],
    )

def run_bootstrap(con, refdir, n_reps, seed, targets=TARGETS):
    summary,checks = [],[]
    for name,seq in zip(targets,np.random.SeedSequence(seed).spawn(len(targets))):
        dataset = pack(count_cells(con,name))
        r0,r1,denoms = refs(refdir,name)
        if [int(dataset.case.counts.sum()),int(dataset.control.counts.sum())] != denoms:
            raise ValueError("Arm size disagreement with same-run point estimates")
        point,draws = bootstrap(dataset,n_reps,np.random.default_rng(seq))
        for j,(target,reference) in enumerate(zip(ENDPOINT_NAMES,(r0,r1))):
            observed = point[j]
            for metric,r,o in zip(("difference","case","standardized_control","supported_case","supported_control","overlap_strata"),
                                  reference,observed):
                good = math.isclose(o,r,rel_tol=1e-11,abs_tol=1e-11)
                if not good:
                    raise ValueError("Bootstrap reference/point-estimator mismatch")
                checks.append(dict(scenario=name,endpoint=target,metric=metric,observed=o,reference=r,passed=good))
            sample = draws[:,j,:]
            valid = np.isfinite(sample[:,0])
            if valid.any():
                low,high = np.quantile(sample[valid,0],[.025,.975])
            else:
                low,high = None,None
            row = dict(scenario=name,endpoint=target,unit="minutes" if j else "proportion",
                       n_case=denoms[0],n_control=denoms[1],standardized_difference=observed[0],
                       case_point=observed[1],control_standardized_point=observed[2],
                       bootstrap_p025=low,bootstrap_p975=high,n_requested=n_reps,n_valid=int(valid.sum()),
                       n_invalid=int((~valid).sum()),n_case_singletons=int(observed[6]),
                       n_control_singletons=int(observed[7]))
            for k,metric in ((3,"supported_case"),(4,"supported_control"),(5,"overlap_strata")):
                row[metric+"_point"]=int(observed[k])
                for q,lab in ((.025,"p025"),(.5,"median"),(.975,"p975")):
                    row[metric+"_bootstrap_"+lab]=float(np.quantile(sample[:,k],q))
            summary.append(row)
    return summary,checks
