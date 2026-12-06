-- Read after summary.sql. Both tables use inverse empirical CDF quantiles
-- (type 1): the first recorded time at which cumulative probability reaches
-- the stated percentile. They do not interpolate between recorded times.
CREATE OR REPLACE TEMP VIEW output_esi_times AS
WITH cells AS (
    SELECT ra_group, acuity, count(*) AS n_index, sum(has_trop) AS n_measured,
           count(valid_minutes) AS n_tested_with_valid_time,
           quantile_disc(valid_minutes, 0.25) AS p25_minutes,
           quantile_disc(valid_minutes, 0.50) AS median_minutes,
           quantile_disc(valid_minutes, 0.75) AS p75_minutes
    FROM audit_visits WHERE ra_group IN ('ra2', 'no_ra')
    GROUP BY ra_group, acuity
)
SELECT g.ra_group, a.acuity, coalesce(c.n_index, 0) AS n_index,
       coalesce(c.n_measured, 0) AS n_measured,
       coalesce(c.n_tested_with_valid_time, 0) AS n_tested_with_valid_time,
       c.p25_minutes, c.median_minutes, c.p75_minutes
FROM (VALUES ('ra2'),('no_ra')) AS g(ra_group)
CROSS JOIN (VALUES (1),(2),(3),(4),(5),(NULL::INTEGER)) AS a(acuity)
LEFT JOIN cells c ON g.ra_group=c.ra_group AND a.acuity IS NOT DISTINCT FROM c.acuity;

-- Descriptive contrast conditional on having a measured test with a valid
-- in-ED time. For stratum s in joint TESTED support, each RA visit has weight
-- one and each comparison visit has weight n_RA(s)/n_control(s). Thus each
-- group has the same total weight in that stratum. Take each group's median
-- from its complete weighted distribution, not from medians within strata.
CREATE OR REPLACE TEMP VIEW output_comparable_minutes AS
WITH tested AS (
    SELECT ra_group, valid_minutes, floor(least(age, 90) / 10)::INTEGER AS age_decade,
           sex, cad, CASE WHEN prior_n <= 1 THEN 0 WHEN prior_n <= 3 THEN 1 ELSE 2 END AS prior_n_band,
           prior_hosp > 0 AS prior_hospital_care, days_since_last <= 365 AS care_within_year
    FROM audit_visits
    WHERE ra_group IN ('ra2','no_ra') AND valid_minutes IS NOT NULL
          AND age >= 18 AND sex IN ('F','M') AND cad IN (0,1)
          AND prior_n IS NOT NULL AND prior_hosp IS NOT NULL AND days_since_last >= 0
), cells AS (
    SELECT age_decade, sex, cad, prior_n_band, prior_hospital_care, care_within_year,
           count(*) FILTER (WHERE ra_group='ra2') AS n_ra,
           count(*) FILTER (WHERE ra_group='no_ra') AS n_control
    FROM tested GROUP BY ALL
    HAVING n_ra > 0 AND n_control > 0
), mass AS (
    SELECT t.ra_group, t.valid_minutes,
           fsum(CASE WHEN t.ra_group='ra2' THEN 1.0 ELSE c.n_ra::DOUBLE/c.n_control END) AS weight_at_time
    FROM tested t JOIN cells c USING(age_decade, sex, cad, prior_n_band, prior_hospital_care, care_within_year)
    GROUP BY t.ra_group, t.valid_minutes
), cumulative AS (
    SELECT ra_group, valid_minutes,
           fsum(weight_at_time) OVER (PARTITION BY ra_group ORDER BY valid_minutes
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cumulative_weight
    FROM mass
), support AS (
    SELECT count(*) AS n_joint_tested_strata,
           coalesce(sum(n_ra),0) AS n_supported_ra2,
           coalesce(sum(n_control),0) AS n_supported_no_ra
    FROM cells
), medians AS (
    -- Theoretical total mass in each group is exactly n_supported_ra2.
    -- Use a relative 1e-14 tolerance only to avoid dropping exact half-mass
    -- boundaries after floating-point division of a stratum's control weights.
    SELECT min(valid_minutes) FILTER (WHERE ra_group='ra2') AS ra2_median_minutes,
           min(valid_minutes) FILTER (WHERE ra_group='no_ra') AS standardized_no_ra_median_minutes
    FROM cumulative CROSS JOIN support
    WHERE cumulative_weight >= n_supported_ra2 * (0.5 - 1e-14)
), totals AS (
    SELECT count(*) FILTER (WHERE ra_group='ra2' AND valid_minutes IS NOT NULL) AS all_timed_ra2,
           count(*) FILTER (WHERE ra_group='no_ra' AND valid_minutes IS NOT NULL) AS all_timed_no_ra
    FROM audit_visits
)
SELECT t.*, s.*, m.*,
       m.ra2_median_minutes - m.standardized_no_ra_median_minutes AS descriptive_difference_minutes
FROM totals t CROSS JOIN support s CROSS JOIN medians m;
