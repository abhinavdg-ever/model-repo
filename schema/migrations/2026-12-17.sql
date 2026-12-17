-- 2026-12-17: chart_list.language. Re-runnable.
-- The chart's language -- spanish / mixed / english / unknown -- written by utilities/spanish_check.py
-- (NULL: not checked). review-ui's Accuracy View leaves Spanish charts out.
ALTER TABLE chart_list ADD COLUMN IF NOT EXISTS language VARCHAR(20);

-- The page's language, the same values (spanish: Spanish on its own, or Mixed / Unknown in a Spanish chart).
ALTER TABLE page_list ADD COLUMN IF NOT EXISTS language VARCHAR(20);
