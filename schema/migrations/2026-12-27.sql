-- 2026-12-27: chart_list.spanish_share; pipeline_stage cleanup; Part 2 tables dropped; unused columns and page_usage
-- dropped; confidence_calibration dropped (was schema/pending/2026-12-27_*.sql, merged 2026-12-31). Re-runnable.

-- ===== 2026-12-27_chart_spanish_share.sql
-- 2026-12-27: chart_list.spanish_share -- the chart's Spanish share, 0-1, from every page's word counts summed
-- (word-weighted). chart_list.language is decided on it (spanish > 0.80 with 20+ Spanish words, mixed >= 0.25).
-- Written by the section_headers stage when the column exists. Re-runnable.
ALTER TABLE chart_list ADD COLUMN IF NOT EXISTS spanish_share NUMERIC(5,4);

-- ===== 2026-12-27_pipeline_stage_cleanup.sql
-- 2026-12-27: keep only the stages the chain runs (core-pipeline/apps/worker/stage_names.py STAGES); delete
-- every other pipeline_stage row (rejection_logic, the Part 2 proposal, included) and the page_stage_status
-- rows of those stages. Results stay in their own tables. Re-runnable: a second run deletes nothing.
BEGIN;

CREATE TEMP TABLE keep_stage (stage_name VARCHAR(50), pass_no SMALLINT) ON COMMIT DROP;
INSERT INTO keep_stage VALUES
    ('rotation', 1), ('ocr_quality', 1), ('ocr_prelim', 1), ('ocr_final1', 1), ('ocr_final2', 1),
    ('section_headers', 1), ('kv_extract', 1), ('blank_junk', 2), ('member_verify', 1), ('page_subtype', 1),
    ('dos_extract', 1), ('llm_page_type', 1), ('page_sequencing', 1), ('continuity', 1), ('duplicates', 1),
    ('imaging_final', 1), ('llm_final', 1), ('llm_encounter', 1), ('member_decision', 1);

-- What goes (shown before it is deleted).
SELECT stage_name, pass_no, seq, label FROM pipeline_stage p
WHERE NOT EXISTS (SELECT 1 FROM keep_stage k WHERE k.stage_name = p.stage_name AND k.pass_no = p.pass_no)
ORDER BY seq;

DELETE FROM page_stage_status s
WHERE NOT EXISTS (SELECT 1 FROM keep_stage k WHERE k.stage_name = s.stage_name AND k.pass_no = s.pass_no);

DELETE FROM pipeline_stage p
WHERE NOT EXISTS (SELECT 1 FROM keep_stage k WHERE k.stage_name = p.stage_name AND k.pass_no = p.pass_no);

SELECT stage_name, pass_no, seq, label, is_phase1 FROM pipeline_stage ORDER BY seq;

COMMIT;

-- ===== 2026-12-27_drop_part2.sql
-- 2026-12-27 (user): the Part 2 proposal tables and views are removed. Nothing ever read or wrote them; invoices,
-- rejection and review come from page classification, member verification and the review-ui tables, and the audit
-- trail is user_login, chart_deletion and the ground-truth / review entries. Re-runnable.
BEGIN;

DROP VIEW IF EXISTS consolidated_chart_results;
DROP VIEW IF EXISTS model_accuracy_latest;
DROP VIEW IF EXISTS pipeline_stage_performance;

DROP TABLE IF EXISTS audit_log;
DROP TABLE IF EXISTS manual_review;
DROP TABLE IF EXISTS model_accuracy_snapshots;
DROP TABLE IF EXISTS field_accuracy_log;
DROP TABLE IF EXISTS model_registry;
DROP TABLE IF EXISTS ground_truth_csv;
DROP TABLE IF EXISTS invoice_matching_results;
DROP TABLE IF EXISTS rejection_results;
DROP TABLE IF EXISTS chunk_results;

DELETE FROM page_stage_status WHERE stage_name = 'rejection_logic';
DELETE FROM pipeline_stage WHERE stage_name = 'rejection_logic';

COMMIT;

-- ===== 2026-12-27_drop_unused_columns.sql
-- 2026-12-27 (user): columns nothing reads (column audit of 2026-12-27) and the page_usage table. The code stopped
-- writing them first, so it runs with or without this file. Kept on purpose: the columns the local CSVs print
-- (input_dpi, handwritten_probability, ocr_source), page_list.image_sha256 (the duplicate check reads it) and
-- page_stage_status.error_message. Re-runnable.
BEGIN;

ALTER TABLE page_list DROP COLUMN IF EXISTS file_size_bytes;
ALTER TABLE ocr_results DROP COLUMN IF EXISTS text_sha256;
ALTER TABLE ocr_quality_results
    DROP COLUMN IF EXISTS review_required,
    DROP COLUMN IF EXISTS readability_review_required,
    DROP COLUMN IF EXISTS readability_score;
ALTER TABLE blank_junk_classification
    DROP COLUMN IF EXISTS page_match_score,
    DROP COLUMN IF EXISTS encounter_match_score;
ALTER TABLE dos_extraction_results
    DROP COLUMN IF EXISTS date_count,
    DROP COLUMN IF EXISTS dates;
ALTER TABLE page_classification
    DROP COLUMN IF EXISTS bert_model_type,
    DROP COLUMN IF EXISTS bert_confidence,
    DROP COLUMN IF EXISTS keyword_page_subtype,
    DROP COLUMN IF EXISTS keyword_score,
    DROP COLUMN IF EXISTS keyword_margin,
    DROP COLUMN IF EXISTS confidence_level;
ALTER TABLE encounter_type_results
    DROP COLUMN IF EXISTS matched_keyword,
    DROP COLUMN IF EXISTS reason,
    DROP COLUMN IF EXISTS conflict,
    DROP COLUMN IF EXISTS contenders;
ALTER TABLE page_sequencing_results DROP COLUMN IF EXISTS review_flag;
ALTER TABLE provider_signature_results
    DROP COLUMN IF EXISTS signature_key,
    DROP COLUMN IF EXISTS region,
    DROP COLUMN IF EXISTS scale,
    DROP COLUMN IF EXISTS sentence,
    DROP COLUMN IF EXISTS ner_text,
    DROP COLUMN IF EXISTS signature_date;
ALTER TABLE additional_page_details
    DROP COLUMN IF EXISTS page_number_key,
    DROP COLUMN IF EXISTS page_number_region,
    DROP COLUMN IF EXISTS page_number_sentence,
    DROP COLUMN IF EXISTS source;
ALTER TABLE page_continuity_results
    DROP COLUMN IF EXISTS relation,
    DROP COLUMN IF EXISTS review_required,
    DROP COLUMN IF EXISTS start_confirmed,
    DROP COLUMN IF EXISTS in_progress_note,
    DROP COLUMN IF EXISTS note_end_reason;
ALTER TABLE member_extraction_results
    DROP COLUMN IF EXISTS ner_key_source_member_id,
    DROP COLUMN IF EXISTS page_verified,
    DROP COLUMN IF EXISTS provided_external_member_id;

DROP TABLE IF EXISTS page_usage;

COMMIT;

-- ===== 2026-12-27_drop_confidence_calibration.sql
-- 2026-12-27 (user): confidence calibration removed. review-ui no longer reads or writes the Page Type /
-- Codability curves; High / Medium / Low come from the fixed cut-offs on the stored confidence.
-- Re-runnable.
DROP TABLE IF EXISTS confidence_calibration;
