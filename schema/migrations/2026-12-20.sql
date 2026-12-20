-- 2026-12-20 (user): chart_llm_cost -- one row per chart, its last run's LLM cost by type and total.
-- 2026-12-20 (user: "a table that can store chart level - last run and also llm cost by type and total ... chart_name
-- as row, types as columns"): one row per chart, rewritten at the end of every run from that run's LLM calls
-- (apps/worker/usage.py). A batched call's cost is split evenly over the types it answered; encounter = the chart's
-- page-type consistency check (llm_encounter); other = a call of no known type. llm_cost = the sum of the type
-- columns; total_cost = llm_cost + docintel_cost. run_usage keeps every run.
CREATE TABLE IF NOT EXISTS chart_llm_cost (
    id                     BIGSERIAL PRIMARY KEY,
    chart_id               BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    chart_name             VARCHAR(255) NOT NULL,
    last_run_started_at    TIMESTAMPTZ,
    last_run_completed_at  TIMESTAMPTZ,
    last_run_status        VARCHAR(20),
    last_run_seconds       NUMERIC(10,1),
    pages                  INT NOT NULL DEFAULT 0,
    llm_calls              INT NOT NULL DEFAULT 0,
    rotation_cost          NUMERIC(12,6) NOT NULL DEFAULT 0,
    readability_cost       NUMERIC(12,6) NOT NULL DEFAULT 0,
    blank_junk_cost        NUMERIC(12,6) NOT NULL DEFAULT 0,
    page_type_cost         NUMERIC(12,6) NOT NULL DEFAULT 0,
    member_cost            NUMERIC(12,6) NOT NULL DEFAULT 0,
    signature_cost         NUMERIC(12,6) NOT NULL DEFAULT 0,
    dos_cost               NUMERIC(12,6) NOT NULL DEFAULT 0,
    encounter_cost         NUMERIC(12,6) NOT NULL DEFAULT 0,
    duplicates_cost        NUMERIC(12,6) NOT NULL DEFAULT 0,
    other_cost             NUMERIC(12,6) NOT NULL DEFAULT 0,
    llm_cost               NUMERIC(12,6) NOT NULL DEFAULT 0,
    docintel_cost          NUMERIC(12,6) NOT NULL DEFAULT 0,
    total_cost             NUMERIC(12,6) NOT NULL DEFAULT 0,
    currency               VARCHAR(3) NOT NULL DEFAULT 'USD',
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (chart_id)
);

CREATE INDEX IF NOT EXISTS idx_chart_llm_cost_chart_name ON chart_llm_cost(chart_name);
DROP TRIGGER IF EXISTS trg_chart_llm_cost_updated_at ON chart_llm_cost;
CREATE TRIGGER trg_chart_llm_cost_updated_at
    BEFORE UPDATE ON chart_llm_cost
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
