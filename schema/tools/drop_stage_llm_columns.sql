-- 2026-12-12 (user: "The individual table having _llm - give a separate delete script.. will delete.."):
-- drops the LLM columns the stage tables carried while LLM answers were written into Extracted
-- (2026-12-05 .. 2026-12-12). Nothing reads or writes them now: Extracted = the stage tables, Final =
-- imaging_final, Final (LLM) = imaging_final_llm. Also drops imaging_final.final_llm_* (replaced by
-- imaging_final_llm the same day). run_usage / page_usage llm_* usage columns STAY.
-- DESTRUCTIVE: the values are gone. Run it by hand when you choose; migrate.sql never runs it.
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f schema/tools/drop_stage_llm_columns.sql
-- v_accuracy_page reads these through to_jsonb(...), so it keeps working without them.

BEGIN;

ALTER TABLE dos_extraction_results
    DROP COLUMN IF EXISTS llm_dos_from,
    DROP COLUMN IF EXISTS llm_dos_to,
    DROP COLUMN IF EXISTS llm_confidence,
    DROP COLUMN IF EXISTS llm_method,
    DROP COLUMN IF EXISTS llm_detail;

ALTER TABLE member_extraction_results
    DROP COLUMN IF EXISTS llm_name,
    DROP COLUMN IF EXISTS llm_dob,
    DROP COLUMN IF EXISTS llm_confidence,
    DROP COLUMN IF EXISTS llm_method,
    DROP COLUMN IF EXISTS llm_detail;

ALTER TABLE provider_signature_results
    DROP COLUMN IF EXISTS llm_signature_present,
    DROP COLUMN IF EXISTS llm_provider_name,
    DROP COLUMN IF EXISTS llm_provider_credentials,
    DROP COLUMN IF EXISTS llm_confidence,
    DROP COLUMN IF EXISTS llm_method,
    DROP COLUMN IF EXISTS llm_detail;

ALTER TABLE blank_junk_classification
    DROP COLUMN IF EXISTS llm_blank_junk_flag,
    DROP COLUMN IF EXISTS llm_junk_subtype,
    DROP COLUMN IF EXISTS llm_confidence,
    DROP COLUMN IF EXISTS llm_method;

ALTER TABLE page_classification
    DROP COLUMN IF EXISTS llm_page_type,
    DROP COLUMN IF EXISTS llm_page_subtype,
    DROP COLUMN IF EXISTS llm_classification_category,
    DROP COLUMN IF EXISTS llm_confidence,
    DROP COLUMN IF EXISTS llm_method,
    DROP COLUMN IF EXISTS llm_detail;

ALTER TABLE imaging_final
    DROP COLUMN IF EXISTS final_llm_page_type,
    DROP COLUMN IF EXISTS final_llm_page_subtype,
    DROP COLUMN IF EXISTS final_llm_dos_from,
    DROP COLUMN IF EXISTS final_llm_dos_to,
    DROP COLUMN IF EXISTS final_llm_signature_present,
    DROP COLUMN IF EXISTS final_llm_provider_name,
    DROP COLUMN IF EXISTS final_llm_provider_credentials,
    DROP COLUMN IF EXISTS final_llm_member_match,
    DROP COLUMN IF EXISTS final_llm_detail;

COMMIT;
