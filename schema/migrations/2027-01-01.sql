-- 2027-01-01: the Lead role (users.role 'lead') and chart_allocation (History's Allocation upload).
-- Re-runnable.

-- Lead = a reviewer who can also allocate charts (2027-01-01, user).
ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check;
ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN ('reviewer','admin','viewer','lead'));

CREATE TABLE IF NOT EXISTS chart_allocation (
    id          BIGSERIAL PRIMARY KEY,
    chart_name  VARCHAR(150) NOT NULL,
    user_id     BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    seq         INT NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_chart_allocation_chart_name UNIQUE (chart_name)
);
CREATE INDEX IF NOT EXISTS idx_chart_allocation_user_id ON chart_allocation(user_id);

DROP TRIGGER IF EXISTS trg_chart_allocation_updated_at ON chart_allocation;
CREATE TRIGGER trg_chart_allocation_updated_at
    BEFORE UPDATE ON chart_allocation
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
