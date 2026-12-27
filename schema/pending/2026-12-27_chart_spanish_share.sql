-- 2026-12-27: chart_list.spanish_share -- the chart's Spanish share, 0-1, from every page's word counts summed
-- (word-weighted). chart_list.language is decided on it (spanish > 0.80 with 20+ Spanish words, mixed >= 0.25).
-- Written by the section_headers stage when the column exists. Re-runnable.
ALTER TABLE chart_list ADD COLUMN IF NOT EXISTS spanish_share NUMERIC(5,4);
