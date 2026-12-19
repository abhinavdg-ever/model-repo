-- 2026-12-19: page_list.spanish_share. Re-runnable.
-- Spanish words / (Spanish + English function words) on the page, 0-1, written with page_list.language by the
-- section_headers stage and utilities/spanish_check.py. Over 0.80 the page's LLM budget is 100%.
ALTER TABLE page_list ADD COLUMN IF NOT EXISTS spanish_share NUMERIC(5,4);

-- 2026-12-19 (user: "sequencing before continuity as it may be impacted"): page sequencing runs before continuity
-- (seq 86, was 115), on the Extracted values; continuity reads the pages in its order.
UPDATE pipeline_stage SET seq = 86 WHERE stage_name = 'page_sequencing' AND pass_no = 1;

-- 2026-12-19 (user: "Chart level sequencing - add or averaged ... another table please"): the page_sequencing
-- stage's chart summary, one row per chart (chart_name repeated for easy reading).
CREATE TABLE IF NOT EXISTS chart_sequencing_results (
    id                     BIGSERIAL PRIMARY KEY,
    chart_id               BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    chart_name             VARCHAR(255),
    sequence_method        VARCHAR(16),
    confidence             NUMERIC(5,4),
    min_confidence         NUMERIC(5,4),
    p_out_of_order         NUMERIC(5,4),
    pages_moved            INT,
    main_pages             INT,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (chart_id)
);
CREATE INDEX IF NOT EXISTS idx_chart_sequencing_results_chart_name ON chart_sequencing_results(chart_name);
DROP TRIGGER IF EXISTS trg_chart_sequencing_results_updated_at ON chart_sequencing_results;
CREATE TRIGGER trg_chart_sequencing_results_updated_at
    BEFORE UPDATE ON chart_sequencing_results
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
