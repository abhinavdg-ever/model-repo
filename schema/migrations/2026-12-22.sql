-- 2026-12-22 (user: "Can we store encounter level match and page level match somewhere"): the duplicate check's
-- matches on blank_junk_classification's pass-3 row -- the page's best page-to-page match and its encounter's best
-- match to another encounter (0-1; NULL when none was found).
ALTER TABLE blank_junk_classification ADD COLUMN IF NOT EXISTS page_match_score NUMERIC(5,4);
ALTER TABLE blank_junk_classification ADD COLUMN IF NOT EXISTS encounter_match_score NUMERIC(5,4);
