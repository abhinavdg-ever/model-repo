-- 2026-12-05 and 2026-12-06 in one file (2026-12-06, user: one migration for the last two days; the
-- 2026-12-05 file is folded in here). Re-runnable: a database that already ran either part is fine.
--
-- ===== 2026-12-05 =====================================================================================
-- 2026-12-05: LLM assist (modules/llm_assist) -- Extracted (LLM assist) for DOS, member and provider signature.
--  * dos_extraction_results / member_extraction_results gain llm_* columns (core-pipeline also
--    adds them on its first write to an older database).
--  * pipeline_stage gains llm_assist (seq 85), after dos_extract and before continuity.
--  * v_accuracy_page's Extracted DOS / member name / DOB read Extracted (LLM assist) when it is there.
-- Re-runnable.

ALTER TABLE dos_extraction_results ADD COLUMN IF NOT EXISTS llm_dos_from DATE;
ALTER TABLE dos_extraction_results ADD COLUMN IF NOT EXISTS llm_dos_to DATE;
ALTER TABLE dos_extraction_results ADD COLUMN IF NOT EXISTS llm_confidence NUMERIC(5,4);
ALTER TABLE dos_extraction_results ADD COLUMN IF NOT EXISTS llm_method VARCHAR(20);
ALTER TABLE dos_extraction_results ADD COLUMN IF NOT EXISTS llm_detail JSONB;

ALTER TABLE member_extraction_results ADD COLUMN IF NOT EXISTS llm_name VARCHAR(255);
ALTER TABLE member_extraction_results ADD COLUMN IF NOT EXISTS llm_dob DATE;
ALTER TABLE member_extraction_results ADD COLUMN IF NOT EXISTS llm_confidence NUMERIC(5,4);
ALTER TABLE member_extraction_results ADD COLUMN IF NOT EXISTS llm_method VARCHAR(20);
ALTER TABLE member_extraction_results ADD COLUMN IF NOT EXISTS llm_detail JSONB;

ALTER TABLE provider_signature_results ADD COLUMN IF NOT EXISTS llm_signature_present BOOLEAN;
ALTER TABLE provider_signature_results ADD COLUMN IF NOT EXISTS llm_provider_name TEXT;
ALTER TABLE provider_signature_results ADD COLUMN IF NOT EXISTS llm_provider_credentials TEXT;
ALTER TABLE provider_signature_results ADD COLUMN IF NOT EXISTS llm_confidence NUMERIC(5,4);
ALTER TABLE provider_signature_results ADD COLUMN IF NOT EXISTS llm_method VARCHAR(20);
ALTER TABLE provider_signature_results ADD COLUMN IF NOT EXISTS llm_detail JSONB;

INSERT INTO pipeline_stage (stage_name, pass_no, seq, label, is_phase1) VALUES
    ('llm_assist', 1, 85, 'LLM Assist (DOS + Member)', TRUE)
ON CONFLICT (stage_name, pass_no) DO NOTHING;
-- Later the same day (user: "continuity to take post llm inputs only"): LLM assist runs before
-- continuity, seq 85 (was 98, before imaging_final).
UPDATE pipeline_stage SET seq = 85 WHERE stage_name = 'llm_assist' AND pass_no = 1 AND seq <> 85;

CREATE OR REPLACE VIEW v_accuracy_page AS
SELECT
    g.chart_name,
    g.page_number,
    g.source_page_id,
    c.updated_at                                              AS chart_updated_at,
    g.member_name,
    g.member_dob,
    g.member_id,
    g.dos_from                                                AS gt_dos_from,
    g.dos_to                                                  AS gt_dos_to,
    g.encounter_type,
    g.page_type                                               AS gt_page_type,
    g.codeable                                                AS gt_codeable,
    g.blank_page,
    g.junk_page,
    g.is_invoice,
    g.page_sequence,
    g.rotation,
    g.is_visible,
    g.rendering_provider,
    g.provider_signature,
    pl.page_name,
    -- Extracted = Extracted (LLM assist) when llm_assist ran (2026-12-05), else the raw value.
    (CASE WHEN to_jsonb(m) ->> 'llm_method' IS NOT NULL THEN to_jsonb(m) ->> 'llm_name'
          ELSE m.extracted_name END)::VARCHAR(255)            AS extracted_name,
    (CASE WHEN to_jsonb(m) ->> 'llm_method' IS NOT NULL THEN (to_jsonb(m) ->> 'llm_dob')::date
          ELSE m.extracted_dob END)                           AS extracted_dob,
    m.extracted_member_id,
    (CASE WHEN to_jsonb(d) ->> 'llm_method' IS NOT NULL THEN (to_jsonb(d) ->> 'llm_dos_from')::date
          ELSE d.date_of_service_from END)                    AS date_of_service_from,
    (CASE WHEN to_jsonb(d) ->> 'llm_method' IS NOT NULL THEN (to_jsonb(d) ->> 'llm_dos_to')::date
          ELSE d.date_of_service_to END)                      AS date_of_service_to,
    b.blank_junk_flag,
    b.junk_subtype,
    -- "Page Type (Sub-type)", the shape review-ui shows; a pre-taxonomy row
    -- already holds that string in page_subtype.
    (CASE WHEN pc.page_type IS NOT NULL AND pc.page_type <> pc.page_subtype
          THEN pc.page_type || ' (' || pc.page_subtype || ')'
          ELSE COALESCE(pc.page_subtype, pc.page_type) END)::VARCHAR(200) AS page_subtype,
    pc.classification_category,
    (
        SELECT mm.external_member_id
          FROM manifest_member_list mm
         WHERE mm.record_id = g.chart_name
         ORDER BY mm.id
         LIMIT 1
    )                                                         AS external_member_id,
    (
        EXISTS (SELECT 1 FROM member_extraction_results mx WHERE mx.chart_id = c.id)
        OR EXISTS (SELECT 1 FROM member_verification_summary vx WHERE vx.chart_id = c.id)
    )                                                         AS member_known,
    EXISTS (SELECT 1 FROM dos_extraction_results dx WHERE dx.chart_id = c.id) AS dos_known,
    EXISTS (SELECT 1 FROM blank_junk_classification bx WHERE bx.chart_id = c.id) AS junk_known,
    EXISTS (SELECT 1 FROM page_classification px WHERE px.chart_id = c.id) AS codeable_known,
    g.updated_at                                              AS ground_truth_updated_at,
    -- Appended (a replaced view keeps its earlier columns in order): the
    -- stored text orientation, and the Final values the accuracy view scores
    -- ahead of the Extracted ones.
    q.orientation_angle,
    EXISTS (SELECT 1 FROM ocr_quality_results qx WHERE qx.chart_id = c.id) AS rotation_known,
    f.page_type                                               AS final_page_type,
    f.page_subtype                                            AS final_page_subtype,
    f.classification_category                                 AS final_category,
    f.dos_from                                                AS final_dos_from,
    f.dos_to                                                  AS final_dos_to,
    -- Provider Credentials ground truth (provider_signature is Yes / No).
    g.provider_credentials                                    AS gt_provider_credentials,
    -- The signature rows' provider and credentials, as review-ui shows them.
    f.provider_name                                           AS final_provider_name,
    to_jsonb(f) ->> 'provider_credentials'                    AS final_provider_credentials,
    to_jsonb(f) -> 'signers'                                  AS final_signers,
    to_jsonb(f) ->> 'provider_version'                        AS final_provider_version,
    -- Provider Signature accuracy: did the pipeline find a signature ('true' / 'false';
    -- NULL on a database whose imaging_final has no such column).
    to_jsonb(f) ->> 'signature_present'                       AS final_signature_present,
    -- Is Visible from the page-tag model (NULL = not measured), for Visibility Match %.
    q.is_visible                                              AS algo_is_visible,
    -- The reviewer's Is Duplicate (Yes / Partial / No), for Duplicate accuracy.
    g.is_duplicate                                            AS gt_is_duplicate,
    -- Each metric's Final confidence (2026-11-19): the page / chart confidence level.
    to_jsonb(f) -> 'confidences'                              AS final_confidences,
    -- Stage 1's measured confidences (orientation ...), 2026-11-19.
    q.quality_detail -> 'confidences'                          AS measured_confidences,
    -- The page classifier's model / keyword agreement (2026-11-24): its leaf, both rankings and
    -- the tier, for the Confidence Analysis' Agreement view.
    jsonb_build_object('tier', pc.axes #>> '{leaf,agreement,tier}', 'leaf', pc.axes #>> '{leaf,leaf}',
                       'model_source', pc.axes #>> '{leaf,model_source}',
                       'model_top', pc.axes #> '{leaf,model_top}', 'keyword_top', pc.axes #> '{leaf,keyword_top}')
                                                              AS classification_agreement,
    -- Readability v2 (2026-11-28): the pipeline's Is Readable (true / false; NULL = older run or
    -- Not Applicable) and its rule (R0 = blank page, Not Applicable: left out of accuracy).
    to_jsonb(q) -> 'is_readable'                              AS algo_is_readable,
    to_jsonb(f) ->> 'readability_rule'                        AS final_readability_rule,
    -- Extracted without the LLM assist (2026-12-05): review-ui's "No LLM" switch.
    m.extracted_name                                          AS raw_extracted_name,
    m.extracted_dob                                           AS raw_extracted_dob,
    d.date_of_service_from                                    AS raw_date_of_service_from,
    d.date_of_service_to                                      AS raw_date_of_service_to
FROM page_ground_truth g
LEFT JOIN chart_list c
       ON c.chart_name = g.chart_name
LEFT JOIN LATERAL (
    SELECT p.id, p.page_name
      FROM page_list p
     WHERE p.chart_id = c.id
       AND (
            p.page_name = g.source_page_id
         OR split_part(p.page_name, '.', 1) = g.page_number::text
       )
     ORDER BY (p.page_name IS NOT DISTINCT FROM g.source_page_id) DESC, p.id
     LIMIT 1
) pl ON TRUE
LEFT JOIN member_extraction_results m ON m.page_id = pl.id
LEFT JOIN dos_extraction_results d ON d.page_id = pl.id
LEFT JOIN v_page_blank_junk_final b ON b.page_id = pl.id
LEFT JOIN page_classification pc ON pc.page_id = pl.id
LEFT JOIN ocr_quality_results q ON q.page_id = pl.id
LEFT JOIN imaging_final f ON f.page_id = pl.id;

-- Progress Note sections (2026-12-05, user): Note / Additional pages and the note-end page of a
-- Progress Note document (modules/continuity/pn_sections.py).
ALTER TABLE page_continuity_results ADD COLUMN IF NOT EXISTS pn_section VARCHAR(12);
ALTER TABLE page_continuity_results ADD COLUMN IF NOT EXISTS is_note_end BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE page_continuity_results ADD COLUMN IF NOT EXISTS note_end_reason VARCHAR(40);
ALTER TABLE page_continuity_results ADD COLUMN IF NOT EXISTS note_end_confidence NUMERIC(5,4);
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'page_continuity_results_pn_section_check') THEN
        ALTER TABLE page_continuity_results ADD CONSTRAINT page_continuity_results_pn_section_check
            CHECK (pn_section IS NULL OR pn_section IN ('note','additional'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'page_continuity_results_note_end_confidence_check') THEN
        ALTER TABLE page_continuity_results ADD CONSTRAINT page_continuity_results_note_end_confidence_check
            CHECK (note_end_confidence IS NULL OR note_end_confidence BETWEEN 0 AND 1);
    END IF;
END $$;
-- The duplicate check after continuity (DUPLICATE_CHECK_AT=continuity) writes its verdicts as
-- blank_junk_classification rows with pass_no 3: no column change.

-- ===== 2026-12-06 =====================================================================================
-- 2026-12-06: cost per page (page_usage), one row per page that cost something in a run; chart quality
-- (chart_list.chart_quality / chart_quality_detail); rotation its own stage (pipeline_stage).
-- Re-runnable.

-- Cost per page (2026-12-06, user): one row per page that cost something in a run -- Azure Doc
-- Intel read it, or an LLM call was made for it -- under its run_usage row. run_usage's Doc Intel
-- and LLM totals are the sum of these (plus an LLM call made for no page). Prices from
-- core-pipeline resources/canon/price_canon.json, stored with the row. llm_cases: the case codes
-- that sent the page (D1, M2, P3 ...). Cached input tokens are part of input, reasoning part of
-- output. Written by core-pipeline/apps/worker/usage.py.
CREATE TABLE IF NOT EXISTS page_usage (
    id                       BIGSERIAL PRIMARY KEY,
    run_usage_id             BIGINT NOT NULL REFERENCES run_usage(id) ON DELETE CASCADE,
    chart_id                 BIGINT REFERENCES chart_list(id) ON DELETE SET NULL,
    page_id                  BIGINT REFERENCES page_list(id) ON DELETE SET NULL,
    docintel_used            BOOLEAN NOT NULL DEFAULT FALSE,
    docintel_cost            NUMERIC(12,6) NOT NULL DEFAULT 0,
    llm_used                 BOOLEAN NOT NULL DEFAULT FALSE,
    llm_rotation_used        BOOLEAN NOT NULL DEFAULT FALSE,
    llm_readability_used     BOOLEAN NOT NULL DEFAULT FALSE,
    llm_blank_junk_used      BOOLEAN NOT NULL DEFAULT FALSE,
    llm_dos_used             BOOLEAN NOT NULL DEFAULT FALSE,
    llm_member_used          BOOLEAN NOT NULL DEFAULT FALSE,
    llm_provider_used        BOOLEAN NOT NULL DEFAULT FALSE,
    llm_cases                JSONB NOT NULL DEFAULT '[]'::jsonb,
    llm_calls                INT NOT NULL DEFAULT 0,
    llm_model                VARCHAR(255),
    llm_input_tokens         BIGINT NOT NULL DEFAULT 0,
    llm_cached_input_tokens  BIGINT NOT NULL DEFAULT 0,
    llm_output_tokens        BIGINT NOT NULL DEFAULT 0,
    llm_reasoning_tokens     BIGINT NOT NULL DEFAULT 0,
    llm_cost                 NUMERIC(12,6) NOT NULL DEFAULT 0,
    total_cost               NUMERIC(12,6) NOT NULL DEFAULT 0,
    currency                 VARCHAR(3) NOT NULL DEFAULT 'USD',
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_page_usage_updated_at ON page_usage;
CREATE TRIGGER trg_page_usage_updated_at
    BEFORE UPDATE ON page_usage
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE INDEX IF NOT EXISTS idx_page_usage_run_usage_id ON page_usage(run_usage_id);
CREATE INDEX IF NOT EXISTS idx_page_usage_chart_id ON page_usage(chart_id);
CREATE INDEX IF NOT EXISTS idx_page_usage_page_id ON page_usage(page_id);

-- Chart quality (2026-12-06, user; Overview stage 13), written by imaging_final: readable pages / pages
-- with a readability answer, and every No with its reason.
ALTER TABLE chart_list ADD COLUMN IF NOT EXISTS chart_quality NUMERIC(5,4);
ALTER TABLE chart_list ADD COLUMN IF NOT EXISTS chart_quality_detail JSONB;

-- Rotation its own stage (2026-12-06, user; Overview stage 2), before the quality stage (seq 5); the
-- quality stage keeps ocr_quality. Both write ocr_quality_results (no column change).
INSERT INTO pipeline_stage (stage_name, pass_no, seq, label, is_phase1) VALUES
    ('rotation', 1, 5, 'Rotation', TRUE)
ON CONFLICT (stage_name, pass_no) DO NOTHING;
UPDATE pipeline_stage SET label = 'Quality + Page Kind' WHERE stage_name = 'ocr_quality' AND pass_no = 1;

-- Final OCR 1 right after Tesseract, before blank / junk pass 1 (2026-12-06, user; Overview stage 3:
-- one OCR step, no blank / junk pass between Tesseract and Docling).
UPDATE pipeline_stage SET seq = 25 WHERE stage_name = 'ocr_final1' AND pass_no = 1;

-- Blank / junk in one pass (2026-12-06, user; Overview stage 6): pass 1 is gone. The one pass is
-- stored as pass 2. Old pass-1 verdicts stay in blank_junk_classification until the chart's next
-- run (the stage deletes them). The pass-1 row stays registered, not phase 1 (migrations never
-- delete): no chart waits on it; a fresh schema.sql has no such row.
UPDATE pipeline_stage SET is_phase1 = FALSE, label = 'Blank/Junk pass 1 (removed 2026-12-06)'
 WHERE stage_name = 'blank_junk' AND pass_no = 1;
UPDATE pipeline_stage SET label = 'Blank/Junk (one pass)' WHERE stage_name = 'blank_junk' AND pass_no = 2;

-- The 14-stage chain (2026-12-06, user; Overview step 10): encounter_type is retired (continuity decides each
-- document's encounter type); its row stays registered, not phase 1. Labels follow the 14-stage flow.
UPDATE pipeline_stage SET is_phase1 = FALSE, label = 'Encounter Type (retired 2026-12-06; continuity decides)'
 WHERE stage_name = 'encounter_type' AND pass_no = 1;
UPDATE pipeline_stage SET label = 'Rotation', seq = 5 WHERE stage_name = 'rotation' AND pass_no = 1;
UPDATE pipeline_stage SET label = 'Quality + Page Kind', seq = 10 WHERE stage_name = 'ocr_quality' AND pass_no = 1;
UPDATE pipeline_stage SET label = 'OCR: Tesseract', seq = 20 WHERE stage_name = 'ocr_prelim' AND pass_no = 1;
UPDATE pipeline_stage SET label = 'OCR: Docling', seq = 25 WHERE stage_name = 'ocr_final1' AND pass_no = 1;
UPDATE pipeline_stage SET label = 'Azure DocIntel + Readability', seq = 50 WHERE stage_name = 'ocr_final2' AND pass_no = 1;
UPDATE pipeline_stage SET label = 'Section Headers', seq = 55 WHERE stage_name = 'section_headers' AND pass_no = 1;
UPDATE pipeline_stage SET label = 'Key/Value Extraction', seq = 56 WHERE stage_name = 'kv_extract' AND pass_no = 1;
UPDATE pipeline_stage SET label = 'Blank/Junk (one pass)', seq = 60 WHERE stage_name = 'blank_junk' AND pass_no = 2;
UPDATE pipeline_stage SET label = 'Member Extraction', seq = 70 WHERE stage_name = 'member_verify' AND pass_no = 1;
UPDATE pipeline_stage SET label = 'Page Type + Encounter Model', seq = 75 WHERE stage_name = 'page_subtype' AND pass_no = 1;
UPDATE pipeline_stage SET label = 'Date of Service', seq = 80 WHERE stage_name = 'dos_extract' AND pass_no = 1;
UPDATE pipeline_stage SET label = 'LLM (flagged pages)', seq = 85 WHERE stage_name = 'llm_assist' AND pass_no = 1;
UPDATE pipeline_stage SET label = 'Continuity + Duplicates + Encounter Type', seq = 87 WHERE stage_name = 'continuity' AND pass_no = 1;
UPDATE pipeline_stage SET label = 'Page Sequencing', seq = 95 WHERE stage_name = 'page_sequencing' AND pass_no = 1;
UPDATE pipeline_stage SET label = 'Final + Member Decision + Chart Quality', seq = 100 WHERE stage_name = 'imaging_final' AND pass_no = 1;

-- The reviewer's Progress Note section (2026-12-06, user; Overview step 11): Note / Additional / Signature
-- (Signature = the note-end page), entered in review-ui's Page Classification.
ALTER TABLE page_ground_truth ADD COLUMN IF NOT EXISTS note_section TEXT;
