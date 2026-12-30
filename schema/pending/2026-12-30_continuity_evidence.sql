-- 2026-12-30 (user: "add the column back"): continuity's Break Before signals and score, for review-ui's Debug tab.
-- 2026-12-27_drop_unused_columns.sql dropped them; it no longer does. Re-runnable. Apply by hand:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f schema/pending/2026-12-30_continuity_evidence.sql
ALTER TABLE page_continuity_results
    ADD COLUMN IF NOT EXISTS evidence TEXT,
    ADD COLUMN IF NOT EXISTS score NUMERIC(6,2);
