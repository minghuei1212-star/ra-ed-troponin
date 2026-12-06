# Troponin testing during emergency visits for chest pain in patients with documented rheumatoid arthritis

Analysis code for the study *Troponin testing and time to first sampling in emergency department patients with chest pain and documented rheumatoid arthritis: a retrospective cohort study*. The primary comparison uses only coded records. The sensitivity analyses add a locally adjudicated history of rheumatoid arthritis (RA) from discharge summaries available before ED arrival.

## Data and environment

Use the same credentialed PhysioNet releases: [MIMIC-IV-ED v2.2](https://doi.org/10.13026/5ntk-km72), [MIMIC-IV v3.1](https://doi.org/10.13026/kpb9-mt58) and, for clinical-text analyses, [MIMIC-IV-Note v2.2](https://doi.org/10.13026/1n74-ne17). All processing of individual visits, laboratory results, summaries and adjudications takes place on the authorized researcher's own machine. No source data, individual labels or saved clinical records are included here.

Use Python 3.11 or newer and install the requirements in a virtual environment. The archived study run recorded Python 3.11.17, DuckDB 2.0.0, NumPy 2.4.6 and pandas 3.0.6. The broader dependency ranges in requirements.txt allow the synthetic checks to be run in other environments. Tk is needed only for the optional local review interface.

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s . -p 'test_*.py'
```

The tests cover result-bound and reference-only comments, cancellations, clinical-text screening, and a four-person synthetic cohort that exercises linkage, direct standardization and the interval code. All test data are invented. Run the commands below from the repository directory. Replace the example paths with your own. The ED directory contains edstays, triage and diagnosis. The hospital directory contains patients, admissions, diagnoses_icd, d_labitems and labevents. Both .csv and .csv.gz are accepted. Keep the output directories outside the repository and the raw data directories.

## Primary analysis

```sh
python run_analysis.py --ed ../data/ed --hosp ../data/hosp --out ../private-work/primary-run
```

The entry point runs the study SQL and streams the official laboratory table once. This portable wrapper removes the original machine-specific compressed intermediate-file requirement. It verifies the official ED release counts, the unique eligible cohort and test counts, and the published primary baseline. Each invocation needs a new output directory. The study's original prepublication run used a private lab slice derived by restricting the same source to the inclusive ED window. The public entry point applies the same window and laboratory parser directly to the source table.

| Files | Role |
| --- | --- |
| audit.py, cohort.sql | Data schema, index cohort, three-year prior history, complete RA and coronary disease code lists |
| lab_staging.py, labs.sql | Laboratory dictionary, interval and admission linkage, result identification, recorded specimen and report times |
| summary.sql, extra_summary.sql | Cohort flow, laboratory coverage, crude and directly standardized proportions, tested-only time distributions, triage strata |
| outcomes.py, precision.py | Sensitivity-group definitions, common-support comparisons and within-group patient bootstrap (2,000 replicates, seed 20261206) |
| stage.py, note_coverage.py, screen.py, phenotype.py | Eligible pre-index notes, text rules, deterministic blinded review queue |
| worklist.py, apply_reviews.py, anchor_audit.py, independence.py | Local review interface, signed decision merge and count of selected supporting notes from the original coded encounter |
| run_analysis.py, test_*.py | Portable orchestration and data-free tests |

In the output directory, primary/output_flow.csv gives all inclusion denominators. primary/output_coverage.csv and primary/output_esi_times.csv describe ascertained tests and times. primary/output_result_source.csv counts laboratory rows by source and linkage class. Sum the numeric and comment_censored_ctnt_template rows across the two unique-link classes to reproduce 3,415 numeric and 20,624 comment-bound results among 24,039 linked result rows. primary/tested_by_parser_rule.csv gives the corresponding distinct-visit counts before and after adding that template. The ra2 group changes from 16 to 59 tested people and the no_ra group changes from 836 to 4,132. A person may contribute multiple result rows.

The output comparisons/standardized_contrasts.csv gives risk differences as fractions. Multiply by 100 for percentage points. comparisons/standardized_times.csv gives differences in minutes. bootstrap_intervals.csv holds the conditional percentile intervals. point_checks.csv compares the bootstrap implementation at the original sample weights with the SQL point estimators. A complete run of the published primary definition found 20,978 eligible adults, 68 RA and 5,407 comparators. The shared strata for the no-record comparison included 68 and 2,314 people (difference −2.5 percentage points, 95% CI −10.5 to +7.0). Among those with recorded tests, the timing comparison included 58 and 1,785 (median 64 and 56 minutes, difference +8, 95% CI −8 to +37).

## Sensitivity analyses with local blinded adjudication

Start with a private writable directory on the authorized machine. The following commands create local files containing controlled data. The review stage selects eligible notes from completed prior hospital encounters. Both the note chart time and storage time must precede the index arrival. The adjudicator reviews all eligible notes per selected person. The default review interface is in Traditional Chinese.

```sh
python stage.py --prior-code . --ed ../data/ed --hosp ../data/hosp --notes ../data/note/discharge.csv.gz --private ../private-work/notes
python screen.py --private ../private-work/notes --out ../private-work/screen-counts
python worklist.py --private-dir ../private-work/notes/review --check
python worklist.py --private-dir ../private-work/notes/review --reviewer LOCAL_REVIEWER
```

The frozen releases produce 75 single-code patients with eligible notes, 75 reproducibly sampled comparators, and one additional text-screened comparator, with 383 summaries across these 151 people. Assess personal history, ambiguous evidence, explicit negation, absence of mention and insufficient source material. The absence of a documented history does not rule out RA. For an affirmative assessment select a supporting eligible note. Save the signed decisions in the local interface and complete the full queue before running the published mixed-label scenarios. Replace LOCAL_REVIEWER with the same local reviewer code in the following commands.

```sh
python apply_reviews.py --private ../private-work/notes --reviewer LOCAL_REVIEWER --out-name signed --aggregate-out ../private-work/transitions.csv
python anchor_audit.py --prior-code . --ed ../data/ed --hosp ../data/hosp --notes ../data/note/discharge.csv.gz --private ../private-work/notes --reviewer LOCAL_REVIEWER --out ../private-work/anchor-counts.csv
python run_analysis.py --ed ../data/ed --hosp ../data/hosp --labels ../private-work/notes/signed/labels.csv --out ../private-work/reviewed-run
```

The signed review is a human input. Individual original adjudications and supporting note identifiers are not redistributed. Only use independently reviewed labels or the signed original snapshot on an authorized host. The primary code-only comparison is reproducible without this step. An independent reviewer can reach different sensitivity results. In the study, 55 of 75 note-eligible single-code patients had documented personal RA; 52 of the 55 selected supporting notes came from the same coded episode. Including all 55 produced 123 RA patients. The common-support population contained 94 RA patients for the no-record outcome and 77 tested RA patients for the timing outcome. The full reviewed run generates all six exposure scenarios, four paired sets of bootstrap analyses and 48 point checks. Sensitivity intervals condition on the individual review decisions.

## Verification scope

The public packaging was tested with synthetic records; the independent checks of study counts and estimates used the archived aggregate outputs. No credentialed patient-level dataset was transferred to test this distribution. The full release-specific denominators and same-run checks execute on the authorized researcher's host. When sharing this code, keep all private outputs, raw notes, identifiers, local database files and case-level adjudications out of the repository.
