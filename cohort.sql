-- DuckDB cohort feasibility audit. Input views contain unmodified MIMIC column names.
-- One first eligible ED stay per person, selected before looking up RA or troponin.
-- RA and CAD are prior *recorded* diagnoses. A three-year calendar search does not
-- establish enrollment, continuous observation, or coverage of rheumatology clinics.
CREATE TEMP TABLE ra_ed AS
SELECT CAST(subject_id AS BIGINT) AS subject_id, CAST(stay_id AS BIGINT) AS stay_id,
       TRY_CAST(hadm_id AS BIGINT) AS hadm_id, TRY_CAST(intime AS TIMESTAMP) AS intime,
       TRY_CAST(outtime AS TIMESTAMP) AS outtime, NULLIF(UPPER(TRIM(disposition)), '') AS disposition
FROM edstays;

-- Chief complaint is a triage field. Chest symptom terms are a conservative proxy.
-- Isolated "CP" is ambiguous and goes to the review group, never the main cohort.
-- Explicit trauma language and negated chest symptoms are removed to a review group.
CREATE TEMP TABLE ra_screen AS
WITH triage_rows AS (
    SELECT CAST(stay_id AS BIGINT) AS stay_id,
           LOWER(COALESCE(TRIM(chiefcomplaint), '')) AS complaint,
           TRY_CAST(acuity AS INTEGER) AS acuity
    FROM triage
), categorized AS (
    SELECT *,
      regexp_matches(complaint, '(^|[^a-z])(chest([ -]+wall)?|substernal|retrosternal|midsternal)[ -]+(pain|pains|discomfort|pressure|tightness|heaviness|ache|aching|burning)([^a-z]|$)|(^|[^a-z])(pain|pressure|tightness|discomfort) (in|across) (the |my )?chest([^a-z]|$)|(^|[^a-z])chestpain([^a-z]|$)') AS chest,
      regexp_matches(complaint, '(^|[^a-z])(cp|c/p|c[.]p[.]?)([^a-z]|$)|(^|[^a-z])(chest|substernal|retrosternal|midsternal)([^a-z]|$)') AS possible,
      regexp_matches(complaint, '(^|[^a-z])(denies|denied|denying|no|without|negative for|neg for) +(any +|current +|active +)?(chest|substernal|retrosternal|midsternal|cp)([^a-z]|$)') AS negated,
      regexp_matches(regexp_replace(complaint, '(^|[^a-z])((non[ -]?traumatic|atraumatic)|((no|denies|without) (recent |known |preceding )?(chest )?(trauma|injury|fall)))($|[^a-z])', ' ', 'g'),
        '(^|[^a-z])(trauma|traumatic|injury|injured|fall|falls|fell|mva|mvc|crash|collision|accident|assault|fracture|fractures|stab wound|stabbed|gunshot|ped[ -]?struck|struck)([^a-z]|$)') AS trauma
    FROM triage_rows
), rolled AS (
    SELECT stay_id, COUNT(DISTINCT complaint) AS n_complaints,
           COUNT(DISTINCT acuity) AS n_acuities, MAX(acuity) AS acuity,
           BOOL_OR(complaint <> '') AS known, BOOL_OR(chest) AS chest,
           BOOL_OR(possible) AS possible, BOOL_OR(negated) AS negated,
           BOOL_OR(trauma) AS trauma
    FROM categorized GROUP BY stay_id
)
SELECT e.*, p.gender AS sex, TRY_CAST(p.anchor_age AS INTEGER) AS anchor_age,
       CAST(TRY_CAST(p.anchor_age AS INTEGER) + YEAR(e.intime) - TRY_CAST(p.anchor_year AS INTEGER) AS INTEGER) AS age,
       CASE WHEN r.n_acuities=1 AND r.acuity BETWEEN 1 AND 5 THEN r.acuity END AS acuity,
       CASE WHEN e.intime IS NULL OR e.outtime IS NULL OR e.outtime <= e.intime THEN 'invalid_interval'
            WHEN age IS NULL THEN 'unknown_age'
            WHEN age < 18 THEN 'under18'
            WHEN NOT COALESCE(r.known, FALSE) THEN 'no_complaint'
            WHEN (r.chest OR r.possible) AND r.n_complaints>1 THEN 'conflicting_complaints'
            WHEN r.chest AND (r.negated OR r.trauma) THEN 'chest_with_trauma_or_negation'
            WHEN r.chest THEN 'eligible'
            WHEN r.possible THEN 'uncertain_chest_or_CP'
            ELSE 'other_complaint' END AS screen
FROM ra_ed e
LEFT JOIN patients p ON e.subject_id=TRY_CAST(p.subject_id AS BIGINT)
LEFT JOIN rolled r USING(stay_id);

CREATE TEMP TABLE ra_index AS
SELECT * FROM ra_screen WHERE screen='eligible'
QUALIFY ROW_NUMBER() OVER (PARTITION BY subject_id ORDER BY intime, stay_id)=1;

CREATE TEMP TABLE flow AS
SELECT '01_all_ED' AS stage, COUNT(*)::BIGINT AS n_stays,
       COUNT(DISTINCT subject_id)::BIGINT AS n_people FROM ra_screen
UNION ALL
SELECT '02_screen_' || screen, COUNT(*), COUNT(DISTINCT subject_id)
FROM ra_screen GROUP BY screen
UNION ALL
SELECT '03_first_eligible_per_person', COUNT(*), COUNT(DISTINCT subject_id) FROM ra_index;

-- Distinct finished encounters ending within the lookback. A hospital episode
-- absorbs all linked ED visits. Admit/ED duplicates never supply two RA codes.
-- An ED with a non-null admission link and no valid corresponding discharge time
-- cannot demonstrate the end of the full episode and contributes no history.
CREATE TEMP TABLE ra_prior_units AS
WITH prior_hosp AS (
    SELECT i.stay_id AS index_stay, i.subject_id, CAST(a.hadm_id AS BIGINT) AS key_id,
           'H' AS kind, TRY_CAST(a.dischtime AS TIMESTAMP) AS ended
    FROM ra_index i JOIN admissions a ON i.subject_id=TRY_CAST(a.subject_id AS BIGINT)
    WHERE TRY_CAST(a.dischtime AS TIMESTAMP) >= i.intime - INTERVAL '3 years'
      AND TRY_CAST(a.dischtime AS TIMESTAMP) < i.intime
      AND TRY_CAST(a.admittime AS TIMESTAMP) <= TRY_CAST(a.dischtime AS TIMESTAMP)
      AND CAST(a.hadm_id AS BIGINT) IS DISTINCT FROM i.hadm_id
), prior_ed_only AS (
    SELECT i.stay_id AS index_stay, e.subject_id, e.stay_id AS key_id, 'E' AS kind, e.outtime AS ended
    FROM ra_index i JOIN ra_ed e ON i.subject_id=e.subject_id
    WHERE e.hadm_id IS NULL AND e.outtime >= i.intime - INTERVAL '3 years'
      AND e.outtime < i.intime AND e.intime <= e.outtime
)
SELECT * FROM prior_hosp UNION ALL SELECT * FROM prior_ed_only;

CREATE TEMP TABLE ra_history AS
WITH unit_ed AS (
    SELECT u.index_stay,u.subject_id,u.kind,u.key_id,e.stay_id AS prior_ed_stay
    FROM ra_prior_units u JOIN ra_ed e ON u.subject_id=e.subject_id
    WHERE ((u.kind='H' AND u.key_id=e.hadm_id) OR (u.kind='E' AND u.key_id=e.stay_id))
      AND e.intime <= e.outtime AND e.outtime <= u.ended
), raw_codes AS (
    SELECT u.index_stay,u.kind,u.key_id,TRY_CAST(d.icd_version AS INTEGER) AS version,
           UPPER(REPLACE(TRIM(d.icd_code),'.','')) AS code
    FROM ra_prior_units u JOIN diagnoses_icd d ON u.subject_id=TRY_CAST(d.subject_id AS BIGINT)
      AND u.kind='H' AND u.key_id=TRY_CAST(d.hadm_id AS BIGINT)
    UNION ALL
    SELECT e.index_stay,e.kind,e.key_id,TRY_CAST(d.icd_version AS INTEGER),UPPER(REPLACE(TRIM(d.icd_code),'.',''))
    FROM unit_ed e JOIN eddiagnosis d ON e.subject_id=TRY_CAST(d.subject_id AS BIGINT)
      AND e.prior_ed_stay=TRY_CAST(d.stay_id AS BIGINT)
), flags AS (
    SELECT index_stay,kind,key_id,
      MAX(CASE WHEN version IN (9,10) AND NULLIF(code,'') IS NOT NULL THEN 1 ELSE 0 END) AS coded,
      MAX(CASE WHEN (version=9 AND code IN ('7140','7141','7142','71481'))
                 OR (version=10 AND regexp_matches(code,'^(M05|M060|M068|M069)')) THEN 1 ELSE 0 END) AS ra,
      -- Atherosclerotic coronary disease, prior MI or coronary revascularization status.
      MAX(CASE WHEN (version=9 AND (regexp_matches(code,'^(410|4140)') OR code IN ('412','V4581','V4582')))
                 OR (version=10 AND (regexp_matches(code,'^(I21|I22|I251|I252|I257|I2581)') OR code IN ('Z951','Z955')))
               THEN 1 ELSE 0 END) AS cad
    FROM raw_codes GROUP BY index_stay,kind,key_id
), ed_flag AS (
    SELECT DISTINCT index_stay,kind,key_id FROM unit_ed
)
SELECT u.index_stay, COUNT(*)::INTEGER AS prior_n,
       COUNT(e.key_id)::INTEGER AS prior_ed,
       SUM(CASE WHEN u.kind='H' THEN 1 ELSE 0 END)::INTEGER AS prior_hosp,
       SUM(COALESCE(f.coded,0))::INTEGER AS prior_coded_n,
       SUM(COALESCE(f.ra,0))::INTEGER AS n_ra,
       MAX(COALESCE(f.cad,0))::INTEGER AS cad,
       MAX(u.ended) AS last_end, MIN(u.ended) AS first_end
FROM ra_prior_units u LEFT JOIN flags f USING(index_stay,kind,key_id)
LEFT JOIN ed_flag e USING(index_stay,kind,key_id)
GROUP BY u.index_stay;

CREATE TEMP TABLE cohort AS
SELECT i.stay_id,i.subject_id,i.intime,i.outtime,i.disposition,
       CASE WHEN h.n_ra>=2 THEN 'ra2' WHEN h.n_ra=1 THEN 'ra1'
            WHEN h.prior_coded_n>=2 THEN 'no_ra' WHEN h.prior_n>=1 THEN 'limited_no_ra'
            ELSE 'no_history' END AS ra_group,
       COALESCE(h.prior_n,0)::INTEGER AS prior_n, COALESCE(h.prior_ed,0)::INTEGER AS prior_ed,
       COALESCE(h.prior_hosp,0)::INTEGER AS prior_hosp,
       CAST(FLOOR(epoch(i.intime-h.last_end)/86400) AS INTEGER) AS days_since_last,
       i.age,i.sex,COALESCE(h.cad,0)::INTEGER AS cad,i.acuity,
       COALESCE(h.n_ra,0)::INTEGER AS n_prior_ra, COALESCE(h.prior_coded_n,0)::INTEGER AS prior_coded_n,
       CAST(FLOOR(epoch(i.intime-h.first_end)/86400) AS INTEGER) AS days_since_first,
       i.anchor_age=91 AS topcoded_anchor_age, i.hadm_id
FROM ra_index i LEFT JOIN ra_history h ON i.stay_id=h.index_stay;

INSERT INTO flow
SELECT '04_' || ra_group, COUNT(*), COUNT(DISTINCT subject_id) FROM cohort GROUP BY ra_group;
