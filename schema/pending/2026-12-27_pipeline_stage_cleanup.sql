-- 2026-12-27: keep only the stages the chain runs (core-pipeline/apps/worker/stage_names.py STAGES) plus the
-- Part 2 proposal rejection_logic; delete every other pipeline_stage row and the page_stage_status rows of
-- those stages. Results stay in their own tables. Re-runnable: a second run deletes nothing.
BEGIN;

CREATE TEMP TABLE keep_stage (stage_name VARCHAR(50), pass_no SMALLINT) ON COMMIT DROP;
INSERT INTO keep_stage VALUES
    ('rotation', 1), ('ocr_quality', 1), ('ocr_prelim', 1), ('ocr_final1', 1), ('ocr_final2', 1),
    ('section_headers', 1), ('kv_extract', 1), ('blank_junk', 2), ('member_verify', 1), ('page_subtype', 1),
    ('dos_extract', 1), ('llm_page_type', 1), ('page_sequencing', 1), ('continuity', 1), ('duplicates', 1),
    ('imaging_final', 1), ('llm_final', 1), ('llm_encounter', 1), ('member_decision', 1),
    ('rejection_logic', 1);

-- What goes (shown before it is deleted).
SELECT stage_name, pass_no, seq, label FROM pipeline_stage p
WHERE NOT EXISTS (SELECT 1 FROM keep_stage k WHERE k.stage_name = p.stage_name AND k.pass_no = p.pass_no)
ORDER BY seq;

DELETE FROM page_stage_status s
WHERE NOT EXISTS (SELECT 1 FROM keep_stage k WHERE k.stage_name = s.stage_name AND k.pass_no = s.pass_no);

DELETE FROM pipeline_stage p
WHERE NOT EXISTS (SELECT 1 FROM keep_stage k WHERE k.stage_name = p.stage_name AND k.pass_no = p.pass_no);

SELECT stage_name, pass_no, seq, label, is_phase1 FROM pipeline_stage ORDER BY seq;

COMMIT;
