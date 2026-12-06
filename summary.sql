-- DuckDB. cohort and lab_status must each have at most one row per stay.
-- Only output_* views are intended for export. All reported proportions are fractions.
CREATE OR REPLACE TEMP VIEW audit_visits AS
SELECT c.*, coalesce(l.blood = 1, false)::INTEGER AS has_blood,
       coalesce(l.trop = 1, false)::INTEGER AS has_trop,
       (l.stay_id IS NULL)::INTEGER AS missing_lab_status,
       (l.stay_id IS NULL OR l.uncertain IS NULL OR l.uncertain = 1 OR l.trop IS NULL)::INTEGER AS possible_link_issue,
       l.first_uncertain_min,
       CASE WHEN l.trop = 1 AND l.first_min >= 0 THEN l.first_min END AS valid_minutes
FROM cohort c LEFT JOIN lab_status l USING (stay_id);

CREATE OR REPLACE TEMP VIEW output_flow AS
SELECT stage, n_stays, n_people FROM flow;

CREATE OR REPLACE TEMP VIEW output_groups AS
SELECT ra_group, count(*) AS n_stays, count(DISTINCT subject_id) AS n_people,
       median(age) AS median_age, count(*) FILTER (WHERE sex = 'F') AS n_female,
       count(cad) AS n_with_cad_status, count(*) FILTER (WHERE cad = 1) AS n_prior_cad,
       median(prior_ed) AS median_prior_ed, median(prior_hosp) AS median_prior_hosp,
       median(prior_n) AS median_prior_encounters, median(days_since_last) AS median_days_since_last
FROM audit_visits GROUP BY ra_group;

CREATE OR REPLACE TEMP VIEW output_coverage AS
SELECT ra_group, coalesce(disposition, 'UNKNOWN') AS disposition,
       count(*) AS n_stays, count(DISTINCT subject_id) AS n_people,
       sum(has_blood) AS n_with_blood_lab, avg(has_blood) AS p_with_blood_lab,
       sum(has_trop) AS n_with_troponin, avg(has_trop) AS p_with_troponin,
       sum(1 - has_trop) AS n_without_unique_troponin,
       count(*) FILTER (WHERE has_blood = 0 AND has_trop = 0) AS n_no_blood_lab_and_no_troponin,
       sum(possible_link_issue) AS n_with_possible_link_issue,
       sum(missing_lab_status) AS n_missing_lab_status
FROM audit_visits GROUP BY ra_group, disposition;

-- possible_low and possible_high vary flagged ambiguity only. They cannot
-- account for unrecorded tests (e.g., POC testing absent from this extract).
CREATE OR REPLACE TEMP VIEW audit_endpoints AS
SELECT v.*, e.endpoint, e.observed, e.possible_low, e.possible_high
FROM audit_visits v
CROSS JOIN LATERAL (VALUES
    ('no_unique_troponin_by_exit', 1 - has_trop,
     CASE WHEN has_trop = 0 AND possible_link_issue = 0 THEN 1 ELSE 0 END,
     1 - has_trop),
    ('unique_troponin_within_60min', coalesce(valid_minutes <= 60, false)::INTEGER,
     coalesce(valid_minutes <= 60, false)::INTEGER,
     (coalesce(valid_minutes <= 60, false) OR (possible_link_issue = 1 AND (first_uncertain_min IS NULL OR first_uncertain_min <= 60))
      OR (has_trop = 1 AND valid_minutes IS NULL))::INTEGER)
) AS e(endpoint, observed, possible_low, possible_high);

CREATE OR REPLACE TEMP VIEW output_endpoints AS
SELECT ra_group, endpoint, count(*) AS n_stays, count(DISTINCT subject_id) AS n_people,
       sum(observed) AS n_observed, avg(observed) AS p_observed,
       sum(possible_high - possible_low) AS n_linkage_unresolved,
       avg(possible_low) AS p_low_linkage_scenario, avg(possible_high) AS p_high_linkage_scenario
FROM audit_endpoints GROUP BY ra_group, endpoint;

CREATE OR REPLACE TEMP VIEW output_tested_minutes AS
SELECT ra_group, count(*) AS n_stays, sum(has_trop) AS n_tested,
       count(valid_minutes) AS n_tested_with_valid_time,
       quantile_cont(valid_minutes, 0.25) AS p25_minutes_recorded_tests,
       median(valid_minutes) AS median_minutes_recorded_tests,
       quantile_cont(valid_minutes, 0.75) AS p75_minutes_recorded_tests
FROM audit_visits GROUP BY ra_group;

CREATE OR REPLACE TEMP VIEW output_esi AS
SELECT ra_group, acuity, endpoint, count(*) AS n_stays,
       sum(observed) AS n_observed, avg(observed) AS p_observed,
       sum(possible_high - possible_low) AS n_linkage_unresolved
FROM audit_endpoints GROUP BY ra_group, acuity, endpoint;

-- Newcombe's two-sample interval (Wilson components, no continuity correction)
-- uses independent people. The intended cohort has one visit per person. If
-- a future input repeats a person within/across groups, the point estimate
-- stays visit-based and the interval is deliberately left uncomputed.
CREATE OR REPLACE TEMP VIEW output_crude_difference AS
WITH groups AS (
    SELECT ra_group, endpoint, count(*) AS n, avg(observed) AS p,
           avg(possible_low) AS lo, avg(possible_high) AS hi
    FROM audit_endpoints WHERE ra_group IN ('ra2','no_ra') GROUP BY ra_group, endpoint
), wilson AS (
    SELECT *, (p + 1.96 * 1.96 / (2*n)) / (1 + 1.96 * 1.96/n) AS center,
           1.96 * sqrt(p * (1-p) / n + 1.96 * 1.96 / (4.0*n*n)) / (1 + 1.96 * 1.96/n) AS half_width
    FROM groups
), independence AS (
    SELECT count(*) = count(DISTINCT subject_id) AS one_visit_per_person
    FROM audit_visits WHERE ra_group IN ('ra2','no_ra')
), contrasts AS (
    SELECT x.endpoint, coalesce(r.n,0) AS n_ra2, coalesce(c.n,0) AS n_no_ra,
           r.p AS p_ra2, c.p AS p_no_ra, r.p - c.p AS risk_difference,
           r.lo - c.hi AS rd_low_linkage_scenario, r.hi - c.lo AS rd_high_linkage_scenario,
           i.one_visit_per_person, r.center - r.half_width AS low_ra, r.center + r.half_width AS high_ra,
           c.center - c.half_width AS low_control, c.center + c.half_width AS high_control
    FROM (VALUES ('no_unique_troponin_by_exit'), ('unique_troponin_within_60min')) AS x(endpoint)
    CROSS JOIN independence i
    LEFT JOIN wilson r ON x.endpoint = r.endpoint AND r.ra_group = 'ra2'
    LEFT JOIN wilson c ON x.endpoint = c.endpoint AND c.ra_group = 'no_ra'
)
SELECT endpoint, n_ra2, n_no_ra, p_ra2, p_no_ra, risk_difference,
       rd_low_linkage_scenario, rd_high_linkage_scenario, one_visit_per_person,
       CASE WHEN one_visit_per_person THEN risk_difference -
            sqrt(power(p_ra2-low_ra,2) + power(high_control-p_no_ra,2)) END AS newcombe_ci95_low,
       CASE WHEN one_visit_per_person THEN risk_difference +
            sqrt(power(high_ra-p_ra2,2) + power(p_no_ra-low_control,2)) END AS newcombe_ci95_high
FROM contrasts;

-- Descriptive direct standardization to RA2 visits in strata observed in both
-- groups. Exclude missing comparison variables; retain them in the totals
-- below so the loss of support is visible. Coarse strata allow residual confounding.
CREATE OR REPLACE TEMP VIEW output_standardized_difference AS
WITH strata AS (
    SELECT endpoint, (floor(least(age, 90) / 10))::INTEGER AS age_decade,
           sex, cad,
           CASE WHEN prior_n <= 1 THEN '0-1' WHEN prior_n <= 3 THEN '2-3' ELSE '4+' END AS prior_n_band,
           (prior_hosp > 0) AS prior_hospital_care, (days_since_last <= 365) AS care_within_year,
           count(*) FILTER (WHERE ra_group = 'ra2') AS n_ra,
           count(*) FILTER (WHERE ra_group = 'no_ra') AS n_control,
           avg(observed) FILTER (WHERE ra_group = 'ra2') AS p_ra,
           avg(observed) FILTER (WHERE ra_group = 'no_ra') AS p_control
    FROM audit_endpoints
    WHERE ra_group IN ('ra2','no_ra') AND age >= 18 AND sex IN ('F','M') AND cad IN (0,1)
          AND prior_n IS NOT NULL AND prior_hosp IS NOT NULL AND days_since_last >= 0
    GROUP BY ALL
), overlap AS (
    SELECT endpoint, count(*) AS n_overlap_strata, sum(n_ra) AS n_overlap_ra2,
           sum(n_control) AS n_overlap_no_ra,
           sum(n_ra * p_ra) / sum(n_ra) AS p_ra2_overlap,
           sum(n_ra * p_control) / sum(n_ra) AS p_no_ra_standardized_to_ra2
    FROM strata WHERE n_ra > 0 AND n_control > 0 GROUP BY endpoint
), totals AS (
    SELECT count(*) FILTER (WHERE ra_group = 'ra2') AS all_ra2,
           count(*) FILTER (WHERE ra_group = 'no_ra') AS all_no_ra
    FROM audit_visits
)
SELECT x.endpoint, t.*, coalesce(o.n_overlap_strata, 0) AS n_overlap_strata,
       coalesce(o.n_overlap_ra2, 0) AS n_overlap_ra2, coalesce(o.n_overlap_no_ra, 0) AS n_overlap_no_ra,
       coalesce(o.n_overlap_ra2, 0) / nullif(t.all_ra2, 0) AS fraction_ra2_with_support,
       o.p_ra2_overlap, o.p_no_ra_standardized_to_ra2,
       o.p_ra2_overlap - o.p_no_ra_standardized_to_ra2 AS standardized_rd_descriptive
FROM (VALUES ('no_unique_troponin_by_exit'), ('unique_troponin_within_60min')) AS x(endpoint)
CROSS JOIN totals t LEFT JOIN overlap o ON x.endpoint = o.endpoint;
