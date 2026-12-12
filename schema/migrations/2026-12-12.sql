-- 2026-12-12 (user; "Imaging pipeline overhaul: platform and stage order"): an LLM check inside each
-- stage instead of the one LLM stage with a budget.
--  * pipeline_stage: llm_page_type (seq 85, the low-confidence page types, before continuity) replaces
--    llm_assist (kept, retired: is_phase1 FALSE, moved to seq 185 so 85 is free).
--  * pipeline_stage: duplicates (seq 90) after continuity, before page sequencing (overhaul 6a); continuity
--    is 'Continuity + Encounter Type'.
--  * imaging_final_llm (Final (LLM), the third value layer: llm_final and llm_encounter). Extracted =
--    the stage tables, Final = imaging_final (no LLM answer). The stage tables' llm_* columns are no
--    longer written: schema/tools/drop_stage_llm_columns.sql drops them when you choose.
--  * pipeline_stage: page_sequencing (115) and member_decision (117) last, on Final (LLM).
--  * pipeline_stage: llm_final (seq 105) and llm_encounter (seq 110, last) after imaging_final.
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



-- 2026-12-12 (user; overhaul doc stages 8-9): Final (LLM), the third value layer -- Extracted is the
-- stage tables, Final is imaging_final, Final (LLM) is this table. One row per page with imaging_final's
-- columns: llm_final copies each page's imaging_final row here, then writes the LLM's values where it
-- answered (member, signature, DOS); llm_encounter then its page-type changes. A page the LLM was not
-- asked about keeps Final's values. member_match: the LLM's member answer (NULL = not asked).
-- llm_detail: per field {method, model, prompt_version, confidence, reason, flags} (method llm /
-- rejected / not_sent / non_codable / not_found).
CREATE TABLE IF NOT EXISTS imaging_final_llm (
    id                       BIGSERIAL PRIMARY KEY,
    chart_id                 BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_id                  BIGINT NOT NULL REFERENCES page_list(id) ON DELETE CASCADE,
    member_name              VARCHAR(255),
    member_dob               DATE,
    member_id                VARCHAR(100),
    printed_or_handwritten   VARCHAR(20),
    handwritten_area_pct     NUMERIC(5,2),
    is_visible               BOOLEAN,
    quality_tag              VARCHAR(10),
    orientation_angle        NUMERIC(6,2),
    tilt_angle               NUMERIC(6,2),
    mirrored                 BOOLEAN,
    blank_junk_flag          VARCHAR(30),
    is_duplicate             BOOLEAN,
    document_seq             INT,
    page_type                VARCHAR(100),
    page_subtype             VARCHAR(200),
    specialty                VARCHAR(100),
    model_type               VARCHAR(100),
    codability               VARCHAR(20),
    classification_category  VARCHAR(20),
    page_type_source         VARCHAR(20) CHECK (page_type_source IS NULL OR
                                                page_type_source IN ('page','continuation','embedded','duplicate','progress_note')),
    continuation_rule        VARCHAR(30),
    needs_review             BOOLEAN NOT NULL DEFAULT FALSE,
    dos_from                 DATE,
    dos_to                   DATE,
    dos_source               VARCHAR(10) CHECK (dos_source IS NULL OR
                                                dos_source IN ('page','document','duplicate')),
    encounter_type           VARCHAR(30),
    provider_name            TEXT,
    provider_credentials     TEXT,
    signers                  JSONB,
    provider_version         SMALLINT,
    provider_confidence      NUMERIC(5,4),
    confidences              JSONB,
    review_fields            JSONB,
    is_readable              BOOLEAN,
    readability_confidence   NUMERIC(5,4),
    readability_rule         VARCHAR(8),
    signature_present        BOOLEAN,
    seq                      INT,
    duplicate_of_page_id     BIGINT REFERENCES page_list(id) ON DELETE SET NULL,
    member_match             BOOLEAN,
    llm_detail               JSONB,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (page_id)
);
CREATE INDEX IF NOT EXISTS idx_imaging_final_llm_chart_id ON imaging_final_llm(chart_id);
CREATE INDEX IF NOT EXISTS idx_imaging_final_llm_page_id ON imaging_final_llm(page_id);
CREATE INDEX IF NOT EXISTS idx_imaging_final_llm_duplicate_of_page_id ON imaging_final_llm(duplicate_of_page_id);

DROP TRIGGER IF EXISTS trg_imaging_final_llm_updated_at ON imaging_final_llm;
CREATE TRIGGER trg_imaging_final_llm_updated_at
    BEFORE UPDATE ON imaging_final_llm
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

INSERT INTO pipeline_stage (stage_name, pass_no, seq, label, is_phase1) VALUES
    ('llm_final',     1, 105, 'LLM: Final checks (Final (LLM))',   TRUE),
    ('llm_encounter', 1, 110, 'LLM: Encounter consistency',        TRUE)
ON CONFLICT (stage_name, pass_no) DO UPDATE SET seq = EXCLUDED.seq, label = EXCLUDED.label, is_phase1 = TRUE;

UPDATE pipeline_stage SET label = 'Final + Chart Quality' WHERE stage_name = 'imaging_final' AND pass_no = 1;
INSERT INTO pipeline_stage (stage_name, pass_no, seq, label, is_phase1) VALUES
    ('page_sequencing', 1, 115, 'Page Sequencing',                  TRUE),
    ('member_decision', 1, 117, 'Member Decision (on Final (LLM))', TRUE)
ON CONFLICT (stage_name, pass_no) DO UPDATE SET seq = EXCLUDED.seq, label = EXCLUDED.label, is_phase1 = TRUE;

-- 2026-12-12: the continuity LLM's calls are stored decided_by = 'llm' (LLM_CONTINUITY); the CHECK refused them.
ALTER TABLE page_continuity_results DROP CONSTRAINT IF EXISTS page_continuity_results_decided_by_check;
ALTER TABLE page_continuity_results ADD CONSTRAINT page_continuity_results_decided_by_check
    CHECK (decided_by IN (
        'chart_start','decisive','decisive_conflict','sum','tie',
        'conflict_a','conflict_b','final_pass','attached',
        'model','visual_continues','llm',
        'first_page','blank_junk','same_dos','new_dos','pagination',
        'signature','page_number_end','weighted',
        'first_page_marker','page_type','page_end','continue_page','progress_note'
    )) NOT VALID;
