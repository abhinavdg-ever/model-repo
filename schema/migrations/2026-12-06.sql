-- 2026-12-06: cost per page (page_usage), one row per page that cost something in a run; chart quality
-- (chart_list.chart_quality / chart_quality_detail); rotation its own stage (pipeline_stage).
-- Re-runnable.

-- Cost per page (2026-12-06, user): one row per page that cost something in a run -- Azure Doc
-- Intel read it, or an LLM call was made for it -- under its run_usage row. run_usage's Doc Intel
-- and LLM totals are the sum of these (plus an LLM call made for no page). Prices from
-- core-pipeline resources/canon/price_canon.json, stored with the row. llm_cases: the case codes
-- that sent the page (D1, M2, P3 ...). Cached input tokens are part of input, reasoning part of
-- output. Written by core-pipeline/apps/worker/usage.py.
CREATE TABLE IF NOT EXISTS page_usage (
    id                       BIGSERIAL PRIMARY KEY,
    run_usage_id             BIGINT NOT NULL REFERENCES run_usage(id) ON DELETE CASCADE,
    chart_id                 BIGINT REFERENCES chart_list(id) ON DELETE SET NULL,
    page_id                  BIGINT REFERENCES page_list(id) ON DELETE SET NULL,
    docintel_used            BOOLEAN NOT NULL DEFAULT FALSE,
    docintel_cost            NUMERIC(12,6) NOT NULL DEFAULT 0,
    llm_used                 BOOLEAN NOT NULL DEFAULT FALSE,
    llm_rotation_used        BOOLEAN NOT NULL DEFAULT FALSE,
    llm_readability_used     BOOLEAN NOT NULL DEFAULT FALSE,
    llm_blank_junk_used      BOOLEAN NOT NULL DEFAULT FALSE,
    llm_dos_used             BOOLEAN NOT NULL DEFAULT FALSE,
    llm_member_used          BOOLEAN NOT NULL DEFAULT FALSE,
    llm_provider_used        BOOLEAN NOT NULL DEFAULT FALSE,
    llm_cases                JSONB NOT NULL DEFAULT '[]'::jsonb,
    llm_calls                INT NOT NULL DEFAULT 0,
    llm_model                VARCHAR(255),
    llm_input_tokens         BIGINT NOT NULL DEFAULT 0,
    llm_cached_input_tokens  BIGINT NOT NULL DEFAULT 0,
    llm_output_tokens        BIGINT NOT NULL DEFAULT 0,
    llm_reasoning_tokens     BIGINT NOT NULL DEFAULT 0,
    llm_cost                 NUMERIC(12,6) NOT NULL DEFAULT 0,
    total_cost               NUMERIC(12,6) NOT NULL DEFAULT 0,
    currency                 VARCHAR(3) NOT NULL DEFAULT 'USD',
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_page_usage_updated_at ON page_usage;
CREATE TRIGGER trg_page_usage_updated_at
    BEFORE UPDATE ON page_usage
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE INDEX IF NOT EXISTS idx_page_usage_run_usage_id ON page_usage(run_usage_id);
CREATE INDEX IF NOT EXISTS idx_page_usage_chart_id ON page_usage(chart_id);
CREATE INDEX IF NOT EXISTS idx_page_usage_page_id ON page_usage(page_id);

-- Chart quality (2026-12-06, user; Overview stage 13), written by imaging_final: readable pages / pages
-- with a readability answer, and every No with its reason.
ALTER TABLE chart_list ADD COLUMN IF NOT EXISTS chart_quality NUMERIC(5,4);
ALTER TABLE chart_list ADD COLUMN IF NOT EXISTS chart_quality_detail JSONB;

-- Rotation its own stage (2026-12-06, user; Overview stage 2), before the quality stage (seq 5); the
-- quality stage keeps ocr_quality. Both write ocr_quality_results (no column change).
INSERT INTO pipeline_stage (stage_name, pass_no, seq, label, is_phase1) VALUES
    ('rotation', 1, 5, 'Rotation', TRUE)
ON CONFLICT (stage_name, pass_no) DO NOTHING;
UPDATE pipeline_stage SET label = 'Quality + Page Kind' WHERE stage_name = 'ocr_quality' AND pass_no = 1;

-- Final OCR 1 right after Tesseract, before blank / junk pass 1 (2026-12-06, user; Overview stage 3:
-- one OCR step, no blank / junk pass between Tesseract and Docling).
UPDATE pipeline_stage SET seq = 25 WHERE stage_name = 'ocr_final1' AND pass_no = 1;
