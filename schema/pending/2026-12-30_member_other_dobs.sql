-- 2026-12-30 (user: "Should a second DOB the extractor reads strongly also be picked ... Yes - Same as member name
-- same logic"): the page's other DOBs, read as strongly as a second name (above flags.M2.extracted_score_above), shown
-- beside the page's DOB in Extracted. The pipeline writes it only when the column exists; review-ui reads it through
-- to_jsonb, so either order is safe. Hand-applied, re-runnable.
ALTER TABLE member_extraction_results ADD COLUMN IF NOT EXISTS other_dobs JSONB NOT NULL DEFAULT '[]'::jsonb;
