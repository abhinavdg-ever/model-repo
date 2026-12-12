-- 2026-12-12 (user; "Imaging pipeline overhaul: platform and stage order"): an LLM check inside each
-- stage instead of the one LLM stage with a budget.
--  * pipeline_stage: llm_page_type (seq 85, the low-confidence page types, before continuity) replaces
--    llm_assist (kept, retired: is_phase1 FALSE, moved to seq 185 so 85 is free).
--  * pipeline_stage: duplicates (seq 90) after continuity, before page sequencing (overhaul 6a); continuity
--    is 'Continuity + Encounter Type'.
-- Re-runnable.

UPDATE pipeline_stage SET is_phase1 = FALSE, seq = 185,
       label = 'LLM (flagged pages; retired 2026-12-12: each stage asks its own)'
 WHERE stage_name = 'llm_assist' AND pass_no = 1;
INSERT INTO pipeline_stage (stage_name, pass_no, seq, label, is_phase1) VALUES
    ('llm_page_type', 1, 85, 'LLM: Page Type (low confidence)', TRUE)
ON CONFLICT (stage_name, pass_no) DO UPDATE SET seq = EXCLUDED.seq, label = EXCLUDED.label, is_phase1 = TRUE;

UPDATE pipeline_stage SET label = 'Continuity + Encounter Type' WHERE stage_name = 'continuity' AND pass_no = 1;
INSERT INTO pipeline_stage (stage_name, pass_no, seq, label, is_phase1) VALUES
    ('duplicates', 1, 90, 'Duplicates', TRUE)
ON CONFLICT (stage_name, pass_no) DO UPDATE SET seq = EXCLUDED.seq, label = EXCLUDED.label, is_phase1 = TRUE;

