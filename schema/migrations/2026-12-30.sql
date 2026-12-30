-- 2026-12-30: page_continuity_results.evidence + score; member_extraction_results.other_dobs
-- (was schema/pending/2026-12-30_*.sql, merged 2026-12-31). Re-runnable.

-- ===== 2026-12-30_continuity_evidence.sql
-- 2026-12-30 (user: "add the column back"): continuity's Break Before signals and score, for review-ui's Debug tab.
-- 2026-12-27_drop_unused_columns.sql dropped them; it no longer does. Re-runnable. Apply by hand:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f schema/pending/2026-12-30_continuity_evidence.sql
ALTER TABLE page_continuity_results
    ADD COLUMN IF NOT EXISTS evidence TEXT,
    ADD COLUMN IF NOT EXISTS score NUMERIC(6,2);

-- ===== 2026-12-30_member_other_dobs.sql
-- 2026-12-30 (user: "Should a second DOB the extractor reads strongly also be picked ... Yes - Same as member name
-- same logic"): the page's other DOBs, read as strongly as a second name (above flags.M2.extracted_score_above), shown
-- beside the page's DOB in Extracted. The pipeline writes it only when the column exists; review-ui reads it through
-- to_jsonb, so either order is safe. Hand-applied, re-runnable.
ALTER TABLE member_extraction_results ADD COLUMN IF NOT EXISTS other_dobs JSONB NOT NULL DEFAULT '[]'::jsonb;
