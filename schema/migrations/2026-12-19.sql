-- 2026-12-19: page_list.spanish_share. Re-runnable.
-- Spanish words / (Spanish + English function words) on the page, 0-1, written with page_list.language by the
-- section_headers stage and utilities/spanish_check.py. Over 0.80 the page's LLM budget is 100%.
ALTER TABLE page_list ADD COLUMN IF NOT EXISTS spanish_share NUMERIC(5,4);
