-- Run stage_labs before these cohort-level reductions. No raw results are persisted.
CREATE TEMP TABLE lab_status AS
WITH rows AS (
    SELECT *, link_status IN ('unique_hadm_match','unique_time_match') AS linked
    FROM lab_window_rows
), summary AS (
    SELECT c.stay_id, c.intime, c.outtime,
           min(r.taken_at) FILTER (WHERE r.use_class = 'measurement' AND r.linked) AS first_registered,
           min(r.taken_at) FILTER (WHERE r.use_class = 'measurement' AND r.linked AND r.has_measurement) AS first_confirmed,
           min(r.taken_at) FILTER (WHERE r.use_class IN ('measurement','review')
               AND r.link_status <> 'belongs_to_other_visit'
               AND (NOT r.linked OR NOT r.has_measurement OR r.use_class = 'review')) AS first_uncertain,
           max(CASE WHEN r.use_class = 'measurement' AND r.linked AND r.has_measurement
               AND r.reported_at > c.outtime THEN 1 ELSE 0 END) AS any_report_after_exit
    FROM cohort c LEFT JOIN rows r ON r.stay_id = c.stay_id
    GROUP BY c.stay_id, c.intime, c.outtime
)
SELECT s.stay_id, coalesce(b.measured,0) AS blood, coalesce(b.registered,0) AS blood_registered,
       cast(first_registered IS NOT NULL AS INTEGER) AS trop_registered,
       epoch(first_registered - intime) / 60.0 AS first_registered_min,
       cast(first_confirmed IS NOT NULL AS INTEGER) AS trop,
       cast(first_uncertain IS NOT NULL AS INTEGER) AS uncertain,
       epoch(first_confirmed - intime) / 60.0 AS first_min,
       epoch(first_uncertain - intime) / 60.0 AS first_uncertain_min,
       cast(first_uncertain < first_confirmed AS INTEGER) AS earlier_uncertain,
       any_report_after_exit
FROM summary s LEFT JOIN blood_staging b USING (stay_id);

-- Dictionary and counts only. No dates, IDs of individuals, or free-text
-- results/comments are exported. Counts are reported by candidate assay.
CREATE TEMP VIEW output_troponin_dictionary AS
SELECT d.itemid, d.label, d.fluid, d.category, d.use_class,
       count(r.itemid) AS candidate_lab_visit_links,
       count(*) FILTER (WHERE r.link_status IN ('unique_hadm_match','unique_time_match')
                              AND r.has_measurement) AS linked_result_rows
FROM lab_dictionary d LEFT JOIN lab_window_rows r ON d.itemid = r.itemid
WHERE d.candidate
GROUP BY d.itemid, d.label, d.fluid, d.category, d.use_class
ORDER BY d.itemid;

CREATE TEMP VIEW output_lab_link_quality AS
SELECT r.itemid, r.use_class, r.link_status, r.has_measurement,
       count(*) AS lab_visit_links,
       count(*) FILTER (WHERE r.reported_at IS NULL) AS missing_storetime,
       count(*) FILTER (WHERE r.reported_at < r.taken_at) AS store_before_chart,
       count(*) FILTER (WHERE r.reported_at > c.outtime) AS store_after_exit
FROM lab_window_rows r JOIN cohort c USING (stay_id)
WHERE r.use_class <> 'other'
GROUP BY r.itemid, r.use_class, r.link_status, r.has_measurement
ORDER BY r.itemid, r.link_status, r.has_measurement;


CREATE TEMP VIEW output_result_source AS
SELECT c.ra_group, r.itemid, r.link_status, r.measure_source, count(*) AS n_rows,
       count(DISTINCT r.stay_id) AS n_visits
FROM lab_window_rows r JOIN cohort c USING (stay_id)
WHERE r.use_class='measurement'
GROUP BY ALL;

CREATE TEMP VIEW output_occurrence AS
SELECT c.ra_group, c.disposition, count(*) AS n_visits, sum(l.trop) AS n_measured,
       count(*) FILTER(WHERE l.uncertain=1 AND l.trop=0) AS n_unresolved_only,
       count(*) FILTER(WHERE l.earlier_uncertain=1) AS n_earlier_unresolved,
       sum(l.any_report_after_exit) AS n_any_result_post_exit
FROM cohort c JOIN lab_status l USING(stay_id)
GROUP BY ALL;

-- One row per visit and assay for the registration measure; cancellation and
-- empty result rows are retained here. Registration is not proof of a draw.
CREATE TEMP VIEW output_registered_troponin_items AS
WITH first_per_item AS (
    SELECT r.stay_id, r.itemid,
           min(r.taken_at) AS first_registration,
           min(r.taken_at) FILTER (WHERE has_measurement) AS first_result_specimen
    FROM lab_window_rows r
    WHERE use_class='measurement' AND link_status IN ('unique_hadm_match','unique_time_match')
    GROUP BY r.stay_id, r.itemid
)
SELECT c.ra_group, c.disposition, r.itemid, count(*) AS visits_registered,
       count(r.first_result_specimen) AS visits_measured,
       count(*) FILTER (WHERE r.first_result_specimen IS NULL) AS visits_registered_only,
       median(epoch(r.first_registration - c.intime)/60.0) AS median_min_to_registered_item,
       median(epoch(r.first_result_specimen - c.intime)/60.0) AS median_min_to_measured_item
FROM first_per_item r JOIN cohort c USING(stay_id) GROUP BY ALL;

CREATE TEMP VIEW output_registered_assay_times AS
SELECT c.ra_group, c.disposition, count(*) AS n_visits, sum(s.blood_registered) AS n_any_blood_row,
       sum(s.blood) AS n_any_blood_result, sum(s.trop_registered) AS n_troponin_registered,
       sum(s.trop) AS n_troponin_measured,
       count(*) FILTER (WHERE s.trop_registered=1 AND s.trop=0) AS n_registered_only,
       count(*) FILTER (WHERE s.first_registered_min<s.first_min) AS n_registered_before_first_measured,
       median(s.first_registered_min) AS median_minutes_registered,
       median(s.first_min) AS median_minutes_measured
FROM cohort c JOIN lab_status s USING(stay_id) GROUP BY ALL;
