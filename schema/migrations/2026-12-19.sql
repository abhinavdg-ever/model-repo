-- 2026-12-19: page_list.spanish_share. Re-runnable.
-- Spanish words / (Spanish + English function words) on the page, 0-1, written with page_list.language by the
-- section_headers stage and utilities/spanish_check.py. Over 0.80 the page's LLM budget is 100%.
ALTER TABLE page_list ADD COLUMN IF NOT EXISTS spanish_share NUMERIC(5,4);

-- 2026-12-19 (user: "sequencing before continuity as it may be impacted"): page sequencing runs before continuity
-- (seq 86, was 115), on the Extracted values; continuity reads the pages in its order.
UPDATE pipeline_stage SET seq = 86 WHERE stage_name = 'page_sequencing' AND pass_no = 1;
