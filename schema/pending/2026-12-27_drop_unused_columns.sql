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
    DROP COLUMN IF EXISTS score,
    DROP COLUMN IF EXISTS review_required,
    DROP COLUMN IF EXISTS start_confirmed,
    DROP COLUMN IF EXISTS in_progress_note,
    DROP COLUMN IF EXISTS evidence,
    DROP COLUMN IF EXISTS note_end_reason;
ALTER TABLE member_extraction_results
    DROP COLUMN IF EXISTS ner_key_source_member_id,
    DROP COLUMN IF EXISTS page_verified,
    DROP COLUMN IF EXISTS provided_external_member_id;

DROP TABLE IF EXISTS page_usage;

COMMIT;
