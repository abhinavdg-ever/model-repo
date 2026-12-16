-- 2026-12-16: review-ui archived chart tags (Users page). Re-runnable.
-- Archived chart tags (2026-12-16, user: "within users can the admin get option to archive ... hide certain
-- tags"): review-ui hides every chart carrying one of these tags (chart list, Accuracy, Playground) unless an
-- admin switches Show archived on. Written by review-ui's Users page; nothing is deleted.
CREATE TABLE IF NOT EXISTS archived_tag (
    id          BIGSERIAL PRIMARY KEY,
    tag         VARCHAR(60) NOT NULL UNIQUE,
    user_id     BIGINT REFERENCES users(id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_archived_tag_updated_at ON archived_tag;
CREATE TRIGGER trg_archived_tag_updated_at
    BEFORE UPDATE ON archived_tag
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
