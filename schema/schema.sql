-- =====================================================================
-- AI Imaging & Coding Pipeline — PostgreSQL schema (one database)
-- =====================================================================
-- The whole database in one file, in two parts:
--
--   PART 1  IMPLEMENTED       every table here is written or read by core-pipeline
--                             or review-ui today.
--   PART 2  NOT IMPLEMENTED   proposals: created so the design is reviewable and a
--                             module can start writing without a schema change, but
--                             nothing reads or writes them yet. Part 2 depends on
--                             Part 1; Part 1 never references Part 2.
--
-- When a Part 2 module ships, move its block into Part 1 (tests/test_contracts.py
-- TestSchemaSplit fails the moment code touches a Part 2 table).
--
-- NEW, EMPTY DATABASE: this file.
--     Ubuntu VM / macOS:   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f schema/schema.sql
--     Windows PowerShell:  psql $env:DATABASE_URL -v ON_ERROR_STOP=1 -f schema\schema.sql
-- EXISTING DATABASE: schema/migrate.sql (never re-apply this file on a live database).
-- History of changes: schema/CHANGELOG.md.
--
-- PART 1 — tables (implemented)
-- ---------------------------------------------------------------------
--   pipeline_stage               stage registry (15 phase-1 stages)
--   chart_list / page_list       chart and page identity, lifecycle, tags
--   page_stage_status            per-page per-stage per-pass progress
--   pipeline_jobs                run log
--   run_usage                    monitoring: time, Doc Intel and LLM cost per run
--   page_usage                   Doc Intel and LLM cost per page per run
--   chart_llm_cost               last run per chart: LLM cost by type, Doc Intel, total
--   manifest_member_list         the client roster and chart metadata
--   ocr_quality_results          rotation, quality, handwriting (stage 1)
--   ocr_results                  prelim / final1 / final2 OCR
--   blank_junk_classification    blank / junk / duplicate, pass 1 and 2
--   additional_page_details      printed page number, section headers, kv fields
--   provider_signature_results   provider signatures (kv_extract)
--   member_extraction_results    member_verify, per page
--   member_verification_summary  member_verify, per chart
--   page_classification          page type / subtype / codeable
--   dos_extraction_results       date of service
--   page_continuity_results      document continuity
--   encounter_type_results       encounter type
--   page_sequencing_results      page sequencing
--   chart_sequencing_results     page sequencing, one row per chart
--   imaging_final                Final values, one row per page
--   users / user_login           review-ui sign-in
--   page_ground_truth(_entry)    ground truth and every save
--   qa_ground_truth              Manual Review QA Ground Truth rows (upserted)
--   chart_ground_truth           member Accept / Reject per chart
--   chart_review(_entry)         Reviewed charts and the Review Log
--   encounter_review             a reviewer's encounters
--   chart_deletion               charts deleted in review-ui
--   views: v_page_blank_junk_final, v_chart_stage_progress, v_accuracy_page,
--          v_run_usage_daily, v_run_usage_hourly
--
-- PART 2 — tables (not implemented)
-- ---------------------------------------------------------------------
--   chunk_results                OCR text chunking
--   rejection_results            reviewer accept / reject / flag
--   invoice_matching_results     invoice reconciliation
--   ground_truth_csv             labelled data import
--   model_registry               model versions and storage
--   field_accuracy_log           per-field prediction vs truth
--   model_accuracy_snapshots     aggregate metrics per model
--   manual_review                reviewer corrections
--   audit_log                    who did what
--   views: pipeline_stage_performance, model_accuracy_latest,
--          consolidated_chart_results
--   stage: rejection_logic (seq 120, is_phase1 = FALSE: never blocks a chart)
--
-- ---------------------------------------------------------------------
-- NAMING CONVENTIONS — every table in both parts obeys these. A new table
-- that breaks one of them is a bug, not a style preference.
-- ---------------------------------------------------------------------
--  1. snake_case everywhere. No camelCase, no abbreviations that are not
--     already domain words (dos = date of service, ocr, ner, hw).
--  2. Primary key is  id BIGSERIAL PRIMARY KEY. The one exception is
--     pipeline_stage, a static registry keyed by its natural key
--     (stage_name, pass_no) — it is referenced by name, never by id.
--  3. A foreign key is named <referenced_table_singular>_id and nothing
--     else:  chart_id, page_id, user_id, model_id, matched_member_list_id.
--     Never reviewed_by / imported_by / review_id for the same idea.
--  4. Every table has  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
--     and                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
--     with a  trg_<table>_updated_at  trigger. No bespoke row-birth names
--     (no imported_at / compared_at / evaluated_at / decided_at).
--     Timestamps that mean something *other* than row lifecycle keep their
--     own name: started_at, completed_at, queued_at, trained_at.
--  5. A model/rule score in [0,1] is  confidence NUMERIC(5,4). When a table
--     carries more than one, each is prefixed: hw_confidence, quality_score.
--     Never confidence_score / similarity_score for the same idea.
--  6. An ordinal within a parent row is  seq INT.  Not chunk_index, not
--     sequence_no, not position.
--  7. Stage identity is always the pair  stage_name VARCHAR(50) +
--     pass_no SMALLINT.  A retry counter is  attempt INT.
--  8. Blob location is  blob_container VARCHAR(150) + blob_path TEXT.
--  9. Booleans read as assertions: is_final, is_active, mirrored,
--     rotation_applied, signature_present, use_corrected.
-- 10. Indexes:  idx_<table>_<columns>.  Views:  v_<name> for helper views;
--     report views keep their business name (consolidated_chart_results).
--
-- =====================================================================

SET search_path TO public;

-- #####################################################################
-- #####################################################################
-- ##                                                                 ##
-- ##   PART 1 — IMPLEMENTED                                          ##
-- ##                                                                 ##
-- #####################################################################
-- #####################################################################

CREATE OR REPLACE FUNCTION set_updated_at() RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- ---------------------------------------------------------------------
-- STAGE REGISTRY
-- ---------------------------------------------------------------------
-- The pipeline's shape as data. Orchestrator reads execution order from
-- here; chart status is derived by joining page_stage_status against it.

CREATE TABLE pipeline_stage (
    stage_name   VARCHAR(50)  NOT NULL,
    pass_no      SMALLINT     NOT NULL DEFAULT 1,
    seq          INT          NOT NULL,
    label        VARCHAR(80)  NOT NULL,
    is_phase1    BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at   TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (stage_name, pass_no),
    UNIQUE (seq)
);

CREATE TRIGGER trg_pipeline_stage_updated_at
    BEFORE UPDATE ON pipeline_stage
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

INSERT INTO pipeline_stage (stage_name, pass_no, seq, label, is_phase1) VALUES
    -- The 14-stage flow (2026-12-06, Overview): 1-2 rotation (first: it corrects the image every
    -- later stage reads) + quality, 3 OCR, 4 Azure + readability + section headers, 6 blank / junk,
    -- 7 key / value (kv_extract, member, DOS), 8 page type + encounter model, 9 LLM, 10 continuity
    -- (duplicates, Progress Note sections, encounter type), 11 sequencing, 12-13 final + member
    -- decision + chart quality. Two dependencies keep the run order off the Overview's numbering:
    -- blank / junk reads kv_extract's signatures, and DOS reads the page type.
    ('rotation',         1,   5, 'Rotation',                                  TRUE),
    ('ocr_quality',      1,  10, 'Quality + Page Kind',                       TRUE),
    ('ocr_prelim',       1,  20, 'OCR: Tesseract',                            TRUE),
    ('ocr_final1',       1,  25, 'OCR: Docling',                              TRUE),
    ('ocr_final2',       1,  50, 'Azure DocIntel + Readability',              TRUE),
    ('section_headers',  1,  55, 'Section Headers',                           TRUE),
    ('kv_extract',       1,  56, 'Key/Value Extraction',                      TRUE),
    -- Blank / junk in ONE pass, stored as pass 2 (pass 1 removed 2026-12-06).
    ('blank_junk',       2,  60, 'Blank/Junk (one pass)',                     TRUE),
    ('member_verify',    1,  70, 'Member Extraction',                         TRUE),
    ('page_subtype',     1,  75, 'Page Type + Encounter Model',               TRUE),
    ('dos_extract',      1,  80, 'Date of Service',                           TRUE),
    -- 2026-12-12 (overhaul): the low-confidence page types go to the LLM before continuity, which
    -- reads page types (replaces the one LLM stage, llm_assist, now seq 185 and retired).
    ('llm_page_type',    1,  85, 'LLM: Page Type (low confidence)',           TRUE),
    -- 2026-12-19 (user): page sequencing before continuity, which reads the pages in its order.
    ('page_sequencing',  1,  86, 'Page Sequencing',                           TRUE),
    ('continuity',       1,  87, 'Continuity + Encounter Type',               TRUE),
    -- 2026-12-12 (overhaul 6a): duplicates in their own stage, after continuity.
    ('duplicates',       1,  90, 'Duplicates',                                TRUE),
    ('imaging_final',    1, 100, 'Final + Chart Quality',                     TRUE),
    -- 2026-12-12 (overhaul stages 8-9): Final (LLM) -- one call per page in doubt, then one text
    -- call per chart for page types that break their encounter.
    ('llm_final',        1, 105, 'LLM: Final checks (Final (LLM))',           TRUE),
    ('llm_encounter',    1, 110, 'LLM: Encounter consistency',                TRUE),
    ('member_decision',  1, 117, 'Member Decision (on Final (LLM))',          TRUE);
-- rejection_logic (seq 120, is_phase1 = FALSE) is registered in Part 2 (seq is UNIQUE: member_decision is 117).

-- ---------------------------------------------------------------------
-- MASTER + REFERENCE TABLES
-- ---------------------------------------------------------------------

-- review-ui sign-in (2026-10-19). Passwords are stored only as a salted PBKDF2-SHA256
-- hash ("pbkdf2_sha256$<iterations>$<salt>$<hash>"); utilities/create_user.py writes them.
-- last_login_* is the latest sign-in; user_login keeps every one.
CREATE TABLE users (
    id                    BIGSERIAL PRIMARY KEY,
    username              VARCHAR(100) NOT NULL,
    name                  VARCHAR(150) NOT NULL,
    email                 VARCHAR(255) UNIQUE,
    role                  VARCHAR(20) NOT NULL DEFAULT 'reviewer' CHECK (role IN ('reviewer','admin','viewer')),
    password_hash         TEXT NOT NULL,
    is_active             BOOLEAN NOT NULL DEFAULT TRUE,
    last_login_at         TIMESTAMPTZ,
    last_login_ip         VARCHAR(64),
    last_login_user_agent TEXT,
    login_count           INT NOT NULL DEFAULT 0,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TRIGGER trg_users_updated_at
    BEFORE UPDATE ON users
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- One account per username (the same unique index migrations/2026-10-19.sql creates).
CREATE UNIQUE INDEX idx_users_username ON users(username);

-- One row per successful review-ui sign-in: who, from where, when (created_at).
CREATE TABLE user_login (
    id          BIGSERIAL PRIMARY KEY,
    user_id     BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    ip_address  VARCHAR(64),
    user_agent  TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_user_login_user_id ON user_login(user_id);

CREATE TRIGGER trg_user_login_updated_at
    BEFORE UPDATE ON user_login
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Every chart an admin deleted in review-ui (DELETE /api/folders/{id}): which chart, who,
-- when (created_at). The chart_list row and its results are gone; this row is kept.
CREATE TABLE chart_deletion (
    id           BIGSERIAL PRIMARY KEY,
    chart_name   VARCHAR(150) NOT NULL,
    page_count   INT,
    run_id       VARCHAR(50),
    batch_id     VARCHAR(50),
    user_id      BIGINT REFERENCES users(id) ON DELETE SET NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_chart_deletion_chart_name ON chart_deletion(chart_name);

CREATE TRIGGER trg_chart_deletion_updated_at
    BEFORE UPDATE ON chart_deletion
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE chart_list (
    id                  BIGSERIAL PRIMARY KEY,
    chart_name          VARCHAR(150) NOT NULL,
    page_count          INT,

    -- Lifecycle only. Where the chart *is* lives in current_stage.
    status              VARCHAR(20) NOT NULL DEFAULT 'received'
                        CHECK (status IN (
                            'received','downloading','processing',
                            'completed','failed','needs_review','rejected'
                        )),
    current_stage       VARCHAR(50),
    current_pass        SMALLINT,

    -- How this row came to exist. 'manifest' rows are placeholders created by
    -- the manifest sweeper for charts that may never be ingested; the UI
    -- filters them out until pages arrive.
    source              VARCHAR(20) NOT NULL DEFAULT 'blob'
                        CHECK (source IN ('blob','local','manifest')),

    blob_container      VARCHAR(150),
    blob_path           TEXT,
    -- Derived Processed/… destination for this chart (see derive_output_path).
    -- Example: Raw_Input/Run1/Batch1/DEID_PNGs/<chart>
    --       →  Processed/Run1/Batch1/<chart>
    output_path         TEXT,
    run_id              VARCHAR(50),
    batch_id            VARCHAR(50),
    -- Free-text tags (2026-11-07), a JSON array of strings, set with utilities/tag_chart.py;
    -- review-ui's History and Accuracy filter on them. Setting them leaves updated_at (the
    -- chart's Last Run At) alone.
    tags                JSONB NOT NULL DEFAULT '[]'::jsonb,
    -- 2026-12-17 (user): the chart's language -- spanish / mixed / english / unknown -- written by
    -- utilities/spanish_check.py (NULL: not checked); used only to filter -- review-ui's Accuracy leaves
    -- Spanish charts out. Each page's own language is page_list.language.
    language            VARCHAR(20),
    -- 2026-11-15: the chart's segment from chart-clustering (C01, C02 ... or Others);
    -- written by `python -m chart_clustering ... --write-db`, filtered on in review-ui.
    chart_cluster       VARCHAR(100),
    -- 2026-12-06 (Overview stage 13): chart quality, a share and not a confidence -- readable pages /
    -- pages with a readability answer (Not Applicable left out; the LLM's Q1 answer counts), written by
    -- imaging_final. Detail: {readable, answered, not_applicable, not_readable: [{page_number,
    -- page_name, rule, reason}]}.
    chart_quality        NUMERIC(5,4),
    chart_quality_detail JSONB,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- One row per chart name. v6 relied on SELECT ... ORDER BY id DESC LIMIT 1,
    -- which let two concurrent ingests create two charts with the same name.
    UNIQUE (chart_name)
);
CREATE INDEX idx_chart_list_status ON chart_list(status);
CREATE INDEX idx_chart_list_run_batch ON chart_list(run_id, batch_id);
CREATE INDEX idx_chart_list_source ON chart_list(source);

CREATE TRIGGER trg_chart_list_updated_at
    BEFORE UPDATE ON chart_list
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


CREATE TABLE page_list (
    id               BIGSERIAL PRIMARY KEY,
    chart_id         BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_name        VARCHAR(150) NOT NULL,
    page_number      INT,

    -- Image identity: image-level duplicate detection and download idempotency.
    image_sha256     CHAR(64),
    file_size_bytes  BIGINT,

    -- Which workspace image OCR/stages should read. Mirrors page_image_path():
    --   use_corrected=false → image_path = pages/<page_name>     (Raw_Input ingest)
    --   use_corrected=true  → image_path = corrected-pages/<file> (stage 1 wrote one)
    -- Not the same as ocr_quality_results.rotation_applied: a TIFF→JPG copy can
    -- set use_corrected without a geometric rotation having been applied.
    use_corrected    BOOLEAN NOT NULL DEFAULT FALSE,
    image_path       TEXT,
    -- 2026-12-17 (user): the page's language -- spanish / mixed / english / unknown -- written by
    -- the section_headers stage (2026-12-19) and utilities/spanish_check.py (NULL: not checked). spanish only
    -- on very strong evidence (2026-12-19: over 80% of the function words Spanish, 20+ Spanish words).
    language         VARCHAR(20),
    -- 2026-12-19 (user): Spanish words / (Spanish + English function words), 0-1; over 0.80 lifts the page's
    -- LLM budget to 100%.
    spanish_share    NUMERIC(5,4),

    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (chart_id, page_name)
);
CREATE INDEX idx_page_list_chart_id ON page_list(chart_id);
CREATE INDEX idx_page_list_chart_page_number ON page_list(chart_id, page_number);
CREATE INDEX idx_page_list_image_sha256 ON page_list(image_sha256)
    WHERE image_sha256 IS NOT NULL;

CREATE TRIGGER trg_page_list_updated_at
    BEFORE UPDATE ON page_list
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Per-page, per-stage, per-pass progress. Replaces v6's 11 status columns.

-- Per-page, per-stage, per-pass progress. Replaces v6's 11 status columns.
CREATE TABLE page_stage_status (
    id             BIGSERIAL PRIMARY KEY,
    chart_id       BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_id        BIGINT NOT NULL REFERENCES page_list(id) ON DELETE CASCADE,
    stage_name     VARCHAR(50) NOT NULL,
    pass_no        SMALLINT NOT NULL DEFAULT 1,
    status         VARCHAR(20) NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending','processing','completed','failed','skipped')),
    attempt        INT NOT NULL DEFAULT 0,
    skip_reason    VARCHAR(50),
    error_message  TEXT,
    started_at     TIMESTAMPTZ,
    completed_at   TIMESTAMPTZ,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (page_id, stage_name, pass_no)
);
CREATE INDEX idx_page_stage_status_chart_stage_pass ON page_stage_status(chart_id, stage_name, pass_no);
CREATE INDEX idx_page_stage_status_chart_status ON page_stage_status(chart_id, status);

CREATE TRIGGER trg_page_stage_status_updated_at
    BEFORE UPDATE ON page_stage_status
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ---------------------------------------------------------------------
-- MANIFEST (client-provided member roster)
-- ---------------------------------------------------------------------
-- A manifest batch (metadata_R1_B1.csv) lists the members expected in a set of
-- charts, keyed by the client's RecordId.
--
-- record_id IS the chart name: chart_list.chart_name holds the same RecordId,
-- and the chart folder on disk is named after it. There is deliberately no
-- chart_id column — it would be a second spelling of the same fact, NULL until
-- ingest and needing a backfill. Join instead:
--
--     JOIN chart_list c ON c.chart_name = m.record_id
--
-- That also keeps a manifest loadable before its charts are ingested, which is
-- the normal case: the roster usually arrives first.
--
-- Name parts are stored separately because the verification rules match
-- first / middle / last independently — a single "member_name" string cannot
-- drive classify_two_word_name / classify_three_word_name.

CREATE TABLE manifest_member_list (
    id                  BIGSERIAL PRIMARY KEY,
    -- The client's RecordId, which is also chart_list.chart_name and the chart
    -- folder name. This is the only identity the table needs.
    record_id           VARCHAR(150) NOT NULL,

    member_name         VARCHAR(255) NOT NULL,
    first_name          VARCHAR(100),
    middle_name         VARCHAR(100),
    last_name           VARCHAR(100),
    member_dob          DATE,
    external_member_id  VARCHAR(100),
    -- Chart metadata from the client's sheet (ClientID, ProjectID, Project Scope,
    -- SourceName, RR Method, Measure, ServiceNote). Carried along; nothing decides on
    -- them yet (review-ui filters on Scope, Source, Measure and Retrieval).
    client_id           VARCHAR(100),
    project_id          VARCHAR(100),
    project_scope       VARCHAR(255),
    source_name         VARCHAR(255),
    rr_method           VARCHAR(100),
    measure             VARCHAR(255),
    service_note        TEXT,

    run_id              VARCHAR(50),
    batch_id            VARCHAR(50),
    source_file         VARCHAR(255),
    -- Where this row came from: a blob path, or a local filesystem path when
    -- the manifest was loaded with --local or picked up by import-folder.
    -- Named source_blob_path in v7, which was wrong for the local case.
    source_path         TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_manifest_member_list_record_id ON manifest_member_list(record_id);
CREATE INDEX idx_manifest_member_list_run_batch ON manifest_member_list(run_id, batch_id);

-- Upsert key 1: MemberID present.
CREATE UNIQUE INDEX idx_manifest_member_list_upsert_id
    ON manifest_member_list (record_id, external_member_id)
    WHERE external_member_id IS NOT NULL AND external_member_id <> '';

-- Upsert key 2: no MemberID — fall back to name + DOB. v6 documented this key
-- but never indexed it, so the fallback path was a seq scan and racy.
CREATE UNIQUE INDEX idx_manifest_member_list_upsert_name
    ON manifest_member_list (record_id, lower(member_name), COALESCE(member_dob, 'epoch'::date))
    WHERE external_member_id IS NULL OR external_member_id = '';

CREATE TRIGGER trg_manifest_member_list_updated_at
    BEFORE UPDATE ON manifest_member_list
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- Client page-level labels (the imaging spreadsheet). Keyed on chart folder
-- name + page file stem, not chart_id, so a load can precede ingest.
-- Id 1 matches 1.jpg / 1.png / 1.tif. Values stay as the client wrote them
-- ("Yes", "07/17/2025", "Accept") — the review UI compares them.
-- member_name, member_dob, and member_id are only Yes or No: whether that
-- value is on the page. The extracted string stays on the pipeline result.
-- printed_or_handwritten, handwritten_pct, quality, tilt, mirrored,
-- is_duplicate, page_subtype, and provider_credentials are the review-screen
-- fields that had no column. They stay NULL until a label is entered.
CREATE TABLE page_ground_truth (
    id                      BIGSERIAL PRIMARY KEY,
    chart_name              VARCHAR(150) NOT NULL,
    page_number             INT NOT NULL,
    source_page_id          VARCHAR(50),
    member_name             TEXT,
    member_dob              TEXT,
    member_id               TEXT,
    dos_from                TEXT,
    dos_to                  TEXT,
    -- The client sheet's Encounter Type column holds the page type; the page's real
    -- encounter type (Outpatient (F2F), Inpatient, ...) is encounter_label.
    encounter_type          TEXT,
    encounter_label         TEXT,
    page_type               TEXT,
    page_subtype            TEXT,
    codeable                TEXT,
    blank_page              TEXT,
    junk_page               TEXT,
    is_invoice              TEXT,
    is_duplicate            TEXT,
    page_sequence           TEXT,
    rotation                TEXT,
    tilt                    TEXT,
    mirrored                TEXT,
    is_visible              TEXT,
    -- 2026-11-28 (user, Readability v2): the reviewer's Is Readable (Yes / No); is_visible is the fallback.
    is_readable             TEXT,
    quality                 TEXT,
    printed_or_handwritten  TEXT,
    handwritten_pct         TEXT,
    -- 2026-12-06 (user; Overview step 11): the reviewer's Progress Note section: Note / Additional /
    -- Signature (the note-end page).
    note_section            TEXT,
    rendering_provider      TEXT,
    provider_specialty      TEXT,
    provider_credentials    TEXT,
    provider_signature      TEXT,
    deleted_level           TEXT,
    source_path             TEXT,
    -- Who saved the latest values in review-ui; NULL for a spreadsheet load.
    user_id                 BIGINT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_page_ground_truth_chart_page UNIQUE (chart_name, page_number)
);
CREATE INDEX idx_page_ground_truth_chart_name ON page_ground_truth(chart_name);

CREATE TRIGGER trg_page_ground_truth_updated_at
    BEFORE UPDATE ON page_ground_truth
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Every ground-truth write, appended: a spreadsheet load (bulk_upload) or a
-- save in review-ui (manual_entry). page_ground_truth keeps the latest
-- values; this keeps where they came from, so review-ui can show each page's
-- latest bulk upload with manual edits hidden. labels holds only the
-- page_ground_truth columns that write set, keyed by column name.
-- Rows are never updated. review-ui seeds one entry for a page written before
-- this table existed: bulk_upload when it has a source_path, else manual_entry.
CREATE TABLE page_ground_truth_entry (
    id                      BIGSERIAL PRIMARY KEY,
    page_ground_truth_id    BIGINT NOT NULL REFERENCES page_ground_truth(id) ON DELETE CASCADE,
    entry_mode              VARCHAR(20) NOT NULL
                            CHECK (entry_mode IN ('bulk_upload', 'manual_entry')),
    labels                  JSONB NOT NULL DEFAULT '{}'::jsonb,
    source_path             TEXT,
    -- The signed-in review-ui user of a manual_entry; NULL for a bulk_upload.
    user_id                 BIGINT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_page_ground_truth_entry_page_ground_truth_id_entry_mode
    ON page_ground_truth_entry(page_ground_truth_id, entry_mode);

CREATE TRIGGER trg_page_ground_truth_entry_updated_at
    BEFORE UPDATE ON page_ground_truth_entry
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- A reviewer's encounters for a chart, edited on review-ui's Encounter tab: page
-- ranges with their page type, encounter type and DOS. Not ground truth and not
-- pipeline output; a save replaces the chart's rows. Keyed by chart name like
-- page_ground_truth, so it outlives a chart's results being cleared.
CREATE TABLE encounter_review (
    id                      BIGSERIAL PRIMARY KEY,
    chart_name              VARCHAR(150) NOT NULL,
    seq                     INT NOT NULL,
    start_page              INT NOT NULL CHECK (start_page >= 1),
    end_page                INT NOT NULL,
    page_type               TEXT,
    encounter_type          TEXT,
    dos_from                TEXT,
    dos_to                  TEXT,
    user_id                 BIGINT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_encounter_review_chart_name_seq UNIQUE (chart_name, seq),
    CHECK (end_page >= start_page)
);
CREATE INDEX idx_encounter_review_chart_name ON encounter_review(chart_name);

CREATE TRIGGER trg_encounter_review_updated_at
    BEFORE UPDATE ON encounter_review
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- The reviewer's chart-level ground truth (2026-10-28): the member decision, Accept or
-- Reject, from review-ui's Rejection Rules tab. Keyed by chart name, like page ground truth,
-- so a re-run (which re-creates the chart's rows) keeps it.
CREATE TABLE chart_ground_truth (
    id                      BIGSERIAL PRIMARY KEY,
    chart_name              VARCHAR(150) NOT NULL,
    member_decision         VARCHAR(10) CHECK (member_decision IS NULL OR
                                               member_decision IN ('accept','reject')),
    member_decision_reason  TEXT,
    user_id                 BIGINT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_chart_ground_truth_chart_name UNIQUE (chart_name)
);

CREATE TRIGGER trg_chart_ground_truth_updated_at
    BEFORE UPDATE ON chart_ground_truth
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- A chart marked Reviewed in review-ui's History (2026-10-28). While the row exists the
-- chart's ground truth is frozen: review-ui refuses page labels, page sequence, encounters
-- and the member decision until an admin clears the mark (deletes the row). Keyed by chart
-- name, like page ground truth, so a re-run keeps it.
CREATE TABLE chart_review (
    id                      BIGSERIAL PRIMARY KEY,
    chart_name              VARCHAR(150) NOT NULL,
    user_id                 BIGINT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_chart_review_chart_name UNIQUE (chart_name)
);

CREATE TRIGGER trg_chart_review_updated_at
    BEFORE UPDATE ON chart_review
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Every chart-level review action, append-only (review-ui's Review Log, 2026-10-28): a
-- chart marked Reviewed ('reviewed') and the mark cleared ('review_cleared'), a member
-- decision saved ('member_decision'), the encounters saved ('encounters'). ``fields`` holds
-- what changed, [{"field", "before", "after"}]. Page saves are in page_ground_truth_entry.
CREATE TABLE chart_review_entry (
    id                      BIGSERIAL PRIMARY KEY,
    chart_name              VARCHAR(150) NOT NULL,
    action                  VARCHAR(30) NOT NULL
                            CHECK (action IN ('reviewed', 'review_cleared',
                                              'member_decision', 'encounters')),
    fields                  JSONB NOT NULL DEFAULT '[]'::jsonb,
    user_id                 BIGINT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_chart_review_entry_chart_name ON chart_review_entry(chart_name);
CREATE INDEX idx_chart_review_entry_user_id ON chart_review_entry(user_id);

CREATE TRIGGER trg_chart_review_entry_updated_at
    BEFORE UPDATE ON chart_review_entry
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- The review log reads one user's saves (review-ui's Review Log, 2026-10-28).
CREATE INDEX idx_page_ground_truth_entry_user_id_entry_mode
    ON page_ground_truth_entry(user_id, entry_mode);


-- ---------------------------------------------------------------------
-- PAGE-LEVEL RESULT TABLES
-- ---------------------------------------------------------------------

CREATE TABLE ocr_results (
    id           BIGSERIAL PRIMARY KEY,
    chart_id     BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_id      BIGINT NOT NULL REFERENCES page_list(id) ON DELETE CASCADE,
    ocr_type     VARCHAR(30) NOT NULL CHECK (ocr_type IN ('tesseract','docling','azuredocintel')),
    raw_text     TEXT,
    char_count   INT,
    text_sha256  CHAR(64),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (page_id, ocr_type)
);
CREATE INDEX idx_ocr_results_chart_id ON ocr_results(chart_id);
CREATE INDEX idx_ocr_results_page_id ON ocr_results(page_id);

CREATE TRIGGER trg_ocr_results_updated_at
    BEFORE UPDATE ON ocr_results
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


CREATE TABLE ocr_quality_results (
    id                      BIGSERIAL PRIMARY KEY,
    chart_id                BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_id                 BIGINT NOT NULL REFERENCES page_list(id) ON DELETE CASCADE,
    -- PAGE QUALITY GRADE — measured by quality_analyzer (0–10 → stored [0,1]).
    -- Tag thresholds: high ≥ 0.70, medium ≥ 0.40, else low.
    quality_tag             VARCHAR(10) CHECK (quality_tag IS NULL OR
                                               quality_tag IN ('high','medium','low')),
    quality_score           NUMERIC(5,4),
    -- Submetrics (0–10 scale) + warnings from the analyzer. Empty object when
    -- the analyzer did not run.
    quality_detail          JSONB NOT NULL DEFAULT '{}'::jsonb
                            CHECK (jsonb_typeof(quality_detail) = 'object'),
    input_dpi               NUMERIC(8,2),

    -- ConvNeXt / RF handwriting classifier. 'uncertain' = model abstained.
    printed_or_handwritten  VARCHAR(20) CHECK (printed_or_handwritten IN
                            ('printed','handwritten','mixed','uncertain')),
    hw_method               VARCHAR(30),
    hw_confidence           NUMERIC(5,4),

    -- Page type. The page-tag checkpoint gives all six; the two-class model
    -- gives printed / handwritten / uncertain, and the ink check gives blank.
    -- is_visible and handwritten_area_pct come from the page-tag model only.
    document_type           VARCHAR(20) CHECK (document_type IS NULL OR document_type IN
                            ('printed','handwritten','form','visual','blank','uncertain')),
    handwritten_probability NUMERIC(5,4),
    is_visible              BOOLEAN,
    -- Readability (2026-11-28, user): set by Final OCR 2's routing (modules/ocr/readability.py).
    -- NULL on rows routed before it: readers show is_visible.
    is_readable             BOOLEAN,
    -- Readability v2 (2026-11-28, user; docs/specials/READABILITY_V2_LOGIC.md): the 0-1 score, how
    -- sure the Yes / No is, the rule (R0-R5; R0 = Not Applicable, a blank page) and the review band.
    readability_score       NUMERIC(5,4),
    readability_confidence  NUMERIC(5,4),
    readability_rule        VARCHAR(8),
    readability_review_required BOOLEAN,
    handwritten_area_pct    NUMERIC(5,2) CHECK (handwritten_area_pct IS NULL OR
                            handwritten_area_pct BETWEEN 0 AND 100),
    -- Low quality (not on a blank page), uncertain type, or not visible.
    review_required         BOOLEAN,

    -- Text orientation as scanned: degrees clockwise the text sits from upright
    -- (0/90/180/270). The correction applied is 360 minus this.
    orientation_angle       NUMERIC(6,2),
    tilt_angle              NUMERIC(6,2),
    mirrored                BOOLEAN,
    rotation_applied        BOOLEAN NOT NULL DEFAULT FALSE,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (page_id)
);
CREATE INDEX idx_ocr_quality_results_chart_id ON ocr_quality_results(chart_id);
CREATE INDEX idx_ocr_quality_results_page_id ON ocr_quality_results(page_id);
-- Also marks the database as already on the counter-clockwise convention, so
-- schema/migrations/2026-10-16.sql does not flip its angles.
COMMENT ON COLUMN ocr_quality_results.orientation_angle
    IS 'Text orientation, degrees counter-clockwise';

CREATE TRIGGER trg_ocr_quality_results_updated_at
    BEFORE UPDATE ON ocr_quality_results
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- A database created before the page-type columns gets them in place
-- (stage 1 writes them, so run this before deploying that code):
--
--   ALTER TABLE ocr_quality_results
--     ADD COLUMN IF NOT EXISTS document_type VARCHAR(20) CHECK (document_type IS NULL OR
--         document_type IN ('printed','handwritten','form','visual','blank','uncertain')),
--     ADD COLUMN IF NOT EXISTS handwritten_probability NUMERIC(5,4),
--     ADD COLUMN IF NOT EXISTS is_visible BOOLEAN,
--     ADD COLUMN IF NOT EXISTS handwritten_area_pct NUMERIC(5,2) CHECK (handwritten_area_pct IS NULL
--         OR handwritten_area_pct BETWEEN 0 AND 100),
--     ADD COLUMN IF NOT EXISTS review_required BOOLEAN;

-- One row per page per pass. Exactly one row per page carries is_final, so
-- downstream stages never have to guess which pass won.

-- One row per page per pass. Exactly one row per page carries is_final, so
-- downstream stages never have to guess which pass won.
CREATE TABLE blank_junk_classification (
    id                BIGSERIAL PRIMARY KEY,
    chart_id          BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_id           BIGINT NOT NULL REFERENCES page_list(id) ON DELETE CASCADE,
    pass_no           SMALLINT NOT NULL DEFAULT 1,
    blank_junk_flag   VARCHAR(20) CHECK (blank_junk_flag IN (
                          'blank','junk','duplicate','not_blank_junk'
                      )),
    -- Constrained to the label set review-ui renders (imaging_overlays.py).
    junk_subtype      VARCHAR(50) CHECK (junk_subtype IS NULL OR junk_subtype IN (
                          'Invoice','Cover Page','Record Request/Transmittal',
                          'Instructions','Letter/Fax','Others','Cards'
                      )),
    duplicate_of_page_id BIGINT REFERENCES page_list(id) ON DELETE SET NULL,
    ocr_source        VARCHAR(30) NOT NULL DEFAULT 'tesseract'
                      CHECK (ocr_source IN ('tesseract','docling','azuredocintel')),
    is_final          BOOLEAN NOT NULL DEFAULT FALSE,
    confidence        NUMERIC(5,4),
    reason            TEXT,
    -- The page's highest duplicate similarity against its neighbors, whatever its
    -- verdict (2026-10-22): review-ui turns it into the Duplicate confidence.
    -- NULL when the page was never compared (blank, or under 300 characters).
    duplicate_confidence NUMERIC(5,4),
    -- The duplicate check's matches on its pass-3 row (2026-12-22, user: "store encounter level match and page level
    -- match"): the page's best page-to-page match, and its encounter's best match to another encounter (NULL: none).
    page_match_score      NUMERIC(5,4),
    encounter_match_score NUMERIC(5,4),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (page_id, pass_no)
);
CREATE INDEX idx_blank_junk_classification_chart_id ON blank_junk_classification(chart_id);
CREATE INDEX idx_blank_junk_classification_page_id ON blank_junk_classification(page_id);
-- Deleting a page checks this reference: without the index, every page delete reads the table.
CREATE INDEX idx_blank_junk_classification_duplicate_of_page_id
    ON blank_junk_classification(duplicate_of_page_id);
CREATE UNIQUE INDEX idx_blank_junk_classification_one_final
    ON blank_junk_classification (page_id) WHERE is_final;

CREATE TRIGGER trg_blank_junk_classification_updated_at
    BEFORE UPDATE ON blank_junk_classification
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


CREATE OR REPLACE VIEW v_page_blank_junk_final AS
SELECT chart_id, page_id, blank_junk_flag, junk_subtype, duplicate_of_page_id,
       ocr_source, pass_no, confidence, reason, updated_at,
       -- Appended (a replaced view keeps its earlier columns in order).
       duplicate_confidence
FROM blank_junk_classification
WHERE is_final;


-- ONE table for date of service. The page-level and document-level values are
-- single-valued columns; every date the page carries lives in the multi-valued
-- `dates` field. v7 split this across dos_extraction_results +
-- dos_extraction_dates, which cost a DELETE plus one INSERT per date on every
-- page, and nothing ever read the child table back.
CREATE TABLE dos_extraction_results (
    id                              BIGSERIAL PRIMARY KEY,
    chart_id                        BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_id                         BIGINT NOT NULL REFERENCES page_list(id) ON DELETE CASCADE,

    -- PAGE LEVEL — single value. The best/primary DOS for this page.
    date_of_service_from            DATE,
    date_of_service_to              DATE,

    -- DOCUMENT LEVEL — single value. The chart-wide DOS this page rolled into.
    date_of_service_from_doclevel   DATE,
    date_of_service_to_doclevel     DATE,

    -- MULTI-VALUED — every date found on the page, in the order found.
    -- A JSON array of objects whose keys mirror the column names above:
    --   [{"seq": 1,
    --     "date_of_service_from": "2024-03-15",
    --     "date_of_service_to":   "2024-03-15",
    --     "source_keyword":       "Date of Service",
    --     "confidence":           0.95}, ...]
    -- Empty array when the page carries none — never NULL.
    dates                           JSONB NOT NULL DEFAULT '[]'::jsonb
                                    CHECK (jsonb_typeof(dates) = 'array'),
    -- Derived, so it can never drift from `dates`.
    date_count                      INT GENERATED ALWAYS AS
                                    (jsonb_array_length(dates)) STORED,

    extraction_method               VARCHAR(20)
                                    -- 'kv': a date the key/value ranker supplied.
                                    CHECK (extraction_method IS NULL OR extraction_method IN
                                          ('rules','llm','rules+llm','kv')),
    confidence                      NUMERIC(5,4),
    created_at                      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (page_id)
);
CREATE INDEX idx_dos_extraction_results_chart_id ON dos_extraction_results(chart_id);
CREATE INDEX idx_dos_extraction_results_page_id ON dos_extraction_results(page_id);

CREATE TRIGGER trg_dos_extraction_results_updated_at
    BEFORE UPDATE ON dos_extraction_results
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- Page classification, per page (page_subtype stage): the Extracted answer.
-- page_type / page_subtype / model_type are names from page_taxonomy.json;
-- decided_by is the arbitration ladder step; bert_* and keyword_* are each
-- model's raw output. classification_category is the page type's codability
-- (codeable / non_codeable / discharge_summary). The Final answer, after the
-- continuation rules, is in imaging_final.
CREATE TABLE page_classification (
    id                        BIGSERIAL PRIMARY KEY,
    chart_id                  BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_id                   BIGINT NOT NULL REFERENCES page_list(id) ON DELETE CASCADE,
    page_type                 VARCHAR(100),
    model_type                VARCHAR(100),
    decided_by                VARCHAR(30),
    needs_review              BOOLEAN NOT NULL DEFAULT FALSE,
    bert_model_type           VARCHAR(100),
    bert_confidence           NUMERIC(5,4),
    keyword_page_subtype      VARCHAR(200),
    keyword_score             NUMERIC(6,2),
    keyword_margin            NUMERIC(6,2),
    keyword_title_hit         BOOLEAN,
    page_subtype              VARCHAR(200),
    classification_category   VARCHAR(20) NOT NULL CHECK (classification_category IN (
                                  'codeable','non_codeable','discharge_summary'
                              )),
    duplicate_flag            BOOLEAN NOT NULL DEFAULT FALSE,
    confidence                NUMERIC(5,4),
    confidence_level          VARCHAR(10) CHECK (confidence_level IS NULL OR confidence_level IN (
                                  'high','medium','low'
                              )),
    -- The v24 page axes behind page_type / page_subtype (page_classify/axes.py):
    -- route, l1/l2/l3, specialty, codeability (each + _confidence), sources
    -- (model/canon/- per level), canon_page_type, and the model's raw
    -- prediction. NULL for blank / junk / duplicate pages.
    axes                      JSONB,
    created_at                TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (page_id)
);
CREATE INDEX idx_page_classification_chart_id ON page_classification(chart_id);
CREATE INDEX idx_page_classification_page_id ON page_classification(page_id);

CREATE TRIGGER trg_page_classification_updated_at
    BEFORE UPDATE ON page_classification
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- Encounter type: one label for all pages that share a page-level DOS.
CREATE TABLE encounter_type_results (
    id                BIGSERIAL PRIMARY KEY,
    chart_id          BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_id           BIGINT NOT NULL REFERENCES page_list(id) ON DELETE CASCADE,
    encounter_type    VARCHAR(30) NOT NULL CHECK (encounter_type IN (
                          'outpatient_f2f',
                          'outpatient_tele',
                          'inpatient',
                          'home',
                          -- not a Progress Note / Discharge Summary encounter (2026-10-20)
                          'not_applicable'
                      )),
    confidence        NUMERIC(5,4),
    matched_keyword   VARCHAR(200),
    -- The encounter the page belongs to and how its setting was decided (2026-10-25):
    -- every page of an encounter carries the same values, so review-ui's Doc Summary
    -- groups the pages by encounter_seq (the encounter log in staging/continuity.json).
    encounter_seq     INT,
    decided_by        VARCHAR(40),
    reason            TEXT,
    conflict          BOOLEAN NOT NULL DEFAULT FALSE,
    contenders        JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (page_id)
);
CREATE INDEX idx_encounter_type_results_chart_id ON encounter_type_results(chart_id);
CREATE INDEX idx_encounter_type_results_page_id ON encounter_type_results(page_id);

CREATE TRIGGER trg_encounter_type_results_updated_at
    BEFORE UPDATE ON encounter_type_results
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- Suggested page order (does not reorder files on disk). Ported from
-- advantmed-document-processing sequencing (markers → streams → headers → CE).
CREATE TABLE page_sequencing_results (
    id                     BIGSERIAL PRIMARY KEY,
    chart_id               BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_id                BIGINT NOT NULL REFERENCES page_list(id) ON DELETE CASCADE,
    original_page_number   INT,
    seq                    INT,
    confidence             NUMERIC(5,4),
    sequence_method        VARCHAR(64),
    review_flag            BOOLEAN NOT NULL DEFAULT FALSE,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (page_id)
);
CREATE INDEX idx_page_sequencing_results_chart_id ON page_sequencing_results(chart_id);
CREATE INDEX idx_page_sequencing_results_page_id ON page_sequencing_results(page_id);

CREATE TRIGGER trg_page_sequencing_results_updated_at
    BEFORE UPDATE ON page_sequencing_results
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- 2026-12-19 (user: "Chart level sequencing - add or averaged ... another table please"): the page_sequencing
-- stage's chart summary, one row per chart, upserted each run. chart_name repeats chart_list's for easy reading.
-- sequence_method v9 / scan (the model did not run: the numbers are NULL); confidence = the average of the Main
-- pages' page_sequencing_results.confidence, min_confidence the lowest (v9's page confidence: a ranking, not
-- calibrated); p_out_of_order = v9's estimate that the scan order is wrong (its gate); pages_moved = Main pages
-- v9 placed away from their scan slot; main_pages = the Main pages ordered.
CREATE TABLE chart_sequencing_results (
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

CREATE INDEX idx_chart_sequencing_results_chart_name ON chart_sequencing_results(chart_name);

CREATE TRIGGER trg_chart_sequencing_results_updated_at
    BEFORE UPDATE ON chart_sequencing_results
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- The page's provider signature, one row per page (stage kv_extract, the same values as
-- imaging/<chart>_provider_signature.csv). signature_present = an
-- accepted electronic signature. provider_name is the first signer's name without
-- credentials, provider_credentials theirs, signers every accepted signer (the selected one
-- first: [{"name", "credentials", "signature_date"}]). provider_version: 2 = this rule;
-- 1 / NULL = a row from before it (name with credentials, one provider).
CREATE TABLE provider_signature_results (
    id                    BIGSERIAL PRIMARY KEY,
    chart_id              BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_id               BIGINT NOT NULL REFERENCES page_list(id) ON DELETE CASCADE,
    signature_present     BOOLEAN NOT NULL DEFAULT FALSE,
    signature_key         VARCHAR(200),
    region                VARCHAR(50),
    scale                 VARCHAR(50),
    sentence              TEXT,
    ner_text              TEXT,
    provider_name         TEXT,
    provider_credentials  TEXT,
    signers               JSONB,
    provider_version      SMALLINT,
    signature_date        DATE,
    confidence            NUMERIC(5,4),
    source                VARCHAR(20),
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (page_id)
);
CREATE INDEX idx_provider_signature_results_chart_id ON provider_signature_results(chart_id);
CREATE INDEX idx_provider_signature_results_page_id ON provider_signature_results(page_id);

CREATE TRIGGER trg_provider_signature_results_updated_at
    BEFORE UPDATE ON provider_signature_results
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- Printed page number plus the page's section headers. The headers are the
-- same JSON array stored on the OCR page (text, level, bbox, norm).
CREATE TABLE additional_page_details (
    id                      BIGSERIAL PRIMARY KEY,
    chart_id                BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_id                 BIGINT NOT NULL REFERENCES page_list(id) ON DELETE CASCADE,
    page_number_key         VARCHAR(200),
    page_number_region      VARCHAR(50),
    page_number_sentence    TEXT,
    page_number_value       TEXT,
    printed_page_no         VARCHAR(20),
    printed_page_total      VARCHAR(20),
    confidence              NUMERIC(5,4),
    source                  VARCHAR(20),
    section_headers         JSONB NOT NULL DEFAULT '[]'::jsonb,
    -- Every heading row the detector found, accepted or not, with the page size:
    -- {"width", "height", "fields": {"heading_heron": [...]}} (2026-10-21). review-ui's
    -- Production Mode draws headings and the lighter candidates from it.
    heading_candidates      JSONB NOT NULL DEFAULT '{}'::jsonb,
    -- Every field the extraction staged for the page (member, DOS, provider, signature,
    -- page number, headings), as in staging/extraction.json: {"width", "height",
    -- "model_version", "fields": {...}} (2026-10-25). review-ui's Production Mode builds
    -- the Extraction tab from it.
    extraction_fields       JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (page_id)
);
CREATE INDEX idx_additional_page_details_chart_id ON additional_page_details(chart_id);
CREATE INDEX idx_additional_page_details_page_id ON additional_page_details(page_id);

CREATE TRIGGER trg_additional_page_details_updated_at
    BEFORE UPDATE ON additional_page_details
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- Which document each page belongs to (continuity stage). The values carried
-- from a document's first page are in imaging_final.
-- Blank, junk and duplicate pages belong to no document and have no row.
-- The printed page number and section headers it reads are stored per page
-- in additional_page_details.
CREATE TABLE page_continuity_results (
    id                   BIGSERIAL PRIMARY KEY,
    chart_id             BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_id              BIGINT NOT NULL REFERENCES page_list(id) ON DELETE CASCADE,
    -- Documents and junk groups share one numbering (the gap scorer, 2026-10-20). Every
    -- score and signal is in <chart>/staging/continuity.json; score is the Break Before.
    document_seq         INT NOT NULL,
    seq                  INT NOT NULL,
    position             VARCHAR(10) NOT NULL CHECK (position IN ('single','first','continue','last')),
    relation             VARCHAR(20) NOT NULL CHECK (relation IN ('new_document','continue','unknown')),
    decided_by           VARCHAR(20) NOT NULL CHECK (decided_by IN (
                             -- the gap scorer (2026-10-20)
                             'chart_start','decisive','decisive_conflict','sum','tie',
                             'conflict_a','conflict_b','final_pass','attached',
                             -- the ML mode (CONTINUITY_MODE=ml, 2026-11-22)
                             'model','visual_continues',
                             -- the continuity LLM on the least sure calls (LLM_CONTINUITY, 2026-12-12)
                             'llm',
                             -- earlier engines; old rows
                             'first_page','blank_junk','same_dos','new_dos','pagination',
                             'signature','page_number_end','weighted',
                             'first_page_marker','page_type','page_end','continue_page','progress_note'
                         )),
    confidence_level     VARCHAR(10) CHECK (confidence_level IS NULL OR confidence_level IN (
                             'high','medium','low'
                         )),
    score                NUMERIC(6,2),
    -- How sure the scorer is of this page's Break Before decision, 0-1 (|2p - 1| on the
    -- logistic curve; 1 on the chart's first page; NULL on attached blank/duplicate pages).
    confidence           NUMERIC(5,4) CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1),
    review_required      BOOLEAN NOT NULL DEFAULT FALSE,
    link_strength        VARCHAR(10) CHECK (link_strength IS NULL OR link_strength IN ('strong','weak')),
    start_confirmed      BOOLEAN NOT NULL DEFAULT FALSE,
    in_progress_note     BOOLEAN NOT NULL DEFAULT FALSE,
    evidence             TEXT,
    -- The page's continuity as shown ('Continue? (Doc 3)', 'New (Junk 4)'), the engine's
    -- own label (2026-10-25); review-ui rebuilds it from position when NULL.
    label                VARCHAR(60),
    -- 2026-12-05 (user): a Progress Note document's pages are its Note (first page through the
    -- page the provider signs it on) or Additional (pages after the signature, same encounter);
    -- NULL for every other document (shown "Not Applicable"). is_note_end marks the signed page
    -- (modules/continuity/pn_sections.py): note_end_reason the rule that found it
    -- (signature_after_plan ... fallback_last_page) and note_end_confidence its 0-1 score.
    pn_section           VARCHAR(12) CHECK (pn_section IS NULL OR pn_section IN ('note','additional')),
    is_note_end          BOOLEAN NOT NULL DEFAULT FALSE,
    note_end_reason      VARCHAR(40),
    note_end_confidence  NUMERIC(5,4) CHECK (note_end_confidence IS NULL OR note_end_confidence BETWEEN 0 AND 1),
    -- 2026-12-09 (user): a new note starts partway down this page (modules/continuity/note_start.py):
    -- the page starts its document and also ends the previous one (the two encounters overlap on it;
    -- its signature, above the start, is the previous encounter's).
    is_shared_start      BOOLEAN NOT NULL DEFAULT FALSE,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (page_id)
);
CREATE INDEX idx_page_continuity_results_chart_id ON page_continuity_results(chart_id);
CREATE INDEX idx_page_continuity_results_page_id ON page_continuity_results(page_id);

CREATE TRIGGER trg_page_continuity_results_updated_at
    BEFORE UPDATE ON page_continuity_results
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- The reviewer-facing Final value of every field, one row per page, written
-- by the last stage (imaging_final) from every stage's stored output. Most
-- Finals are the page's own value. Page type follows the continuation rules
-- (page_arbitration.json level 3, on page_continuity_results' documents):
-- page_type_source = page | continuation | embedded | progress_note (a
-- signed document that opens like a progress note). DOS is the document's
-- first dated page's (dos_source = document) or the page's own. A duplicate
-- page (skipped after blank/junk) copies its content fields from the page it
-- duplicates: page_type_source = dos_source = 'duplicate', and
-- duplicate_of_page_id names that page. specialty is the page's own (the page
-- axes' specialty in page_classification.axes), 'Unknown' on a classified page
-- without one; no ground truth exists for it.
CREATE TABLE imaging_final (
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
    -- The signer's credentials (MD, DNP): the signature's designation, else read from
    -- its sentence, else the page's accepted credentials.
    provider_credentials     TEXT,
    -- Every accepted signer, the selected one first:
    --   [{"name", "credentials", "signature_date"}]
    signers                  JSONB,
    -- 2 = the provider-signature rule of 2026-10-18; 1 / NULL = older rows.
    provider_version         SMALLINT,
    -- The provider signature's confidence (provider_signature_results.confidence).
    provider_confidence      NUMERIC(5,4),
    -- 2026-10-25: each Final value's confidence on one scale (core-pipeline/modules/
    -- confidence.py: >= 0.80 good, 0.50-0.80 passable, < 0.50 review), e.g.
    --   {"page_type": 0.86, "codability": 0.86, "specialty": 0.57, "dos": 0.91,
    --    "encounter_type": 0.68, "member": 0.84, "provider": 0.76}
    -- and the names of those below the review line (["specialty"]); needs_review is set
    -- when any is.
    confidences              JSONB,
    review_fields            JSONB,
    is_readable              BOOLEAN,
    readability_confidence   NUMERIC(5,4),
    readability_rule         VARCHAR(8),
    signature_present        BOOLEAN,
    seq                      INT,
    duplicate_of_page_id     BIGINT REFERENCES page_list(id) ON DELETE SET NULL,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (page_id)
);
CREATE INDEX idx_imaging_final_chart_id ON imaging_final(chart_id);
CREATE INDEX idx_imaging_final_page_id ON imaging_final(page_id);
-- Deleting a page checks this reference: without the index, every page delete reads the table.
CREATE INDEX idx_imaging_final_duplicate_of_page_id ON imaging_final(duplicate_of_page_id);

CREATE TRIGGER trg_imaging_final_updated_at
    BEFORE UPDATE ON imaging_final
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- 2026-12-12 (user; overhaul doc stages 8-9): Final (LLM), the third value layer -- Extracted is the
-- stage tables, Final is imaging_final, Final (LLM) is this table. One row per page with imaging_final's
-- columns: llm_final copies each page's imaging_final row here, then writes the LLM's values where it
-- answered (member, signature, DOS); llm_encounter then its page-type changes. A page the LLM was not
-- asked about keeps Final's values. member_match: the LLM's member answer (NULL = not asked).
-- llm_detail: per field {method, model, prompt_version, confidence, reason, flags} (method llm /
-- rejected / not_sent / non_codable / not_found).
CREATE TABLE imaging_final_llm (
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
CREATE INDEX idx_imaging_final_llm_chart_id ON imaging_final_llm(chart_id);
CREATE INDEX idx_imaging_final_llm_page_id ON imaging_final_llm(page_id);
CREATE INDEX idx_imaging_final_llm_duplicate_of_page_id ON imaging_final_llm(duplicate_of_page_id);

CREATE TRIGGER trg_imaging_final_llm_updated_at
    BEFORE UPDATE ON imaging_final_llm
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- ---------------------------------------------------------------------
-- VERIFICATION & DECISION
-- ---------------------------------------------------------------------
-- Columns mirror the V1 Member_Verification contract so a ported run is
-- diffable against the reference implementation.

CREATE TABLE member_extraction_results (
    id                             BIGSERIAL PRIMARY KEY,
    chart_id                       BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_id                        BIGINT REFERENCES page_list(id) ON DELETE CASCADE,

    extracted_name                 VARCHAR(255),
    extracted_dob                  DATE,
    extracted_member_id            VARCHAR(100),

    -- How each field was found: rule pass, NER pass, or not at all.
    detection_source_name          VARCHAR(20)
                                   CHECK (detection_source_name IS NULL OR
                                          detection_source_name IN ('rule_based','ner','')),
    detection_source_dob           VARCHAR(20)
                                   CHECK (detection_source_dob IS NULL OR
                                          detection_source_dob IN ('rule_based','ner','')),
    detection_source_member_id     VARCHAR(20)
                                   CHECK (detection_source_member_id IS NULL OR
                                          detection_source_member_id IN ('rule_based','ner','')),
    -- Which key sentence the NER pass read the value out of ("Patient Name:").
    ner_key_source_name            VARCHAR(100),
    ner_key_source_dob             VARCHAR(100),
    ner_key_source_member_id       VARCHAR(100),

    -- The V1 per-page verdict. Without wrong_member there is no reject path.
    page_status                    VARCHAR(20)
                                   CHECK (page_status IS NULL OR page_status IN
                                          ('verified','wrong_member','not_verified')),
    page_verified                  BOOLEAN,
    -- The people the page names who are not the manifest member (the rejection table).
    other_names                    JSONB NOT NULL DEFAULT '[]'::jsonb,

    confidence                     NUMERIC(5,4),
    provided_name                  VARCHAR(255),
    provided_dob                   DATE,
    provided_external_member_id    VARCHAR(100),
    matched_member_list_id         BIGINT REFERENCES manifest_member_list(id) ON DELETE SET NULL,
    created_at                     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (page_id)
);
CREATE INDEX idx_member_extraction_results_chart_id ON member_extraction_results(chart_id);
CREATE INDEX idx_member_extraction_results_page_id ON member_extraction_results(page_id);
CREATE INDEX idx_member_extraction_results_matched ON member_extraction_results(matched_member_list_id);
CREATE INDEX idx_member_extraction_results_page_status ON member_extraction_results(chart_id, page_status);

CREATE TRIGGER trg_member_extraction_results_updated_at
    BEFORE UPDATE ON member_extraction_results
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


CREATE TABLE member_verification_summary (
    id                  BIGSERIAL PRIMARY KEY,
    chart_id            BIGINT NOT NULL UNIQUE REFERENCES chart_list(id) ON DELETE CASCADE,

    final_status        VARCHAR(20) NOT NULL
                        CHECK (final_status IN (
                            'verified','failed','needs_review','skipped','split'
                        )),
    -- Accept / Reject / Split from what_if_rules (2026-11-29, the client's workbook): reject at
    -- reject_threshold wrong-member pages (5 allowed at 50+ pages, else 10% rounded up), or no page
    -- naming the member; split when those pages all sit in the first / last 5 pages.
    document_decision   VARCHAR(10)
                        CHECK (document_decision IS NULL OR document_decision IN ('accept','reject','split')),

    matched_member_list_id BIGINT REFERENCES manifest_member_list(id) ON DELETE SET NULL,
    matched_name        VARCHAR(255),
    name_mode           VARCHAR(2) CHECK (name_mode IS NULL OR name_mode IN ('2','3','')),

    confidence          NUMERIC(5,4),
    pages_checked       INT,
    pages_matched       INT,
    wrong_member_pages  INT NOT NULL DEFAULT 0,
    reject_threshold    INT,

    decision_reason     VARCHAR(50),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TRIGGER trg_member_verification_summary_updated_at
    BEFORE UPDATE ON member_verification_summary
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- Audit log today; a work queue when a worker process lands. lease_expires_at
-- and heartbeat_at are what a claim/lease loop needs.
CREATE TABLE pipeline_jobs (
    id                BIGSERIAL PRIMARY KEY,
    chart_id          BIGINT REFERENCES chart_list(id) ON DELETE CASCADE,
    stage_name        VARCHAR(50) NOT NULL,
    pass_no           SMALLINT NOT NULL DEFAULT 1,
    status            VARCHAR(20) NOT NULL DEFAULT 'queued'
                      CHECK (status IN ('queued','running','completed','failed','retrying')),
    queue_name        VARCHAR(100),
    attempt           INT NOT NULL DEFAULT 1,
    worker_id         VARCHAR(100),
    lease_expires_at  TIMESTAMPTZ,
    heartbeat_at      TIMESTAMPTZ,
    pages_total       INT,
    pages_done        INT,
    pages_failed      INT,
    pages_skipped     INT,
    queued_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at        TIMESTAMPTZ,
    completed_at      TIMESTAMPTZ,
    duration_seconds  NUMERIC GENERATED ALWAYS AS (
                          EXTRACT(EPOCH FROM (completed_at - started_at))
                      ) STORED,
    error_message     TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TRIGGER trg_pipeline_jobs_updated_at
    BEFORE UPDATE ON pipeline_jobs
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE INDEX idx_pipeline_jobs_chart_id ON pipeline_jobs(chart_id);
CREATE INDEX idx_pipeline_jobs_stage_status ON pipeline_jobs(stage_name, status);
CREATE INDEX idx_pipeline_jobs_claim ON pipeline_jobs(status, queue_name, queued_at)
    WHERE status IN ('queued','retrying');


-- Monitoring (2026-11-07): one row per chart run: time, pages, Doc Intel pages and cost, LLM
-- tokens and cost. Written by core-pipeline when a run ends (core-pipeline/apps/worker/usage.py). Prices
-- come from core-pipeline resources/canon/price_canon.json (.env PRICE_* before 2026-12-06) and are stored with the row, so a later price change never
-- rewrites history. v_run_usage_daily / v_run_usage_hourly add them up.
-- Page Type / Codability confidence calibration (2026-11-24): one increasing curve per feature,
-- knots [[raw, measured accuracy], ...] fitted by review-ui's Confidence Analysis on the ground
-- truth and saved by an admin; review-ui maps the raw imaging_final confidences through it on read.
CREATE TABLE confidence_calibration (
    id          BIGSERIAL PRIMARY KEY,
    feature     VARCHAR(40) NOT NULL UNIQUE,
    knots       JSONB NOT NULL,
    pages       INT NOT NULL,
    user_id     BIGINT REFERENCES users(id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TRIGGER trg_confidence_calibration_updated_at
    BEFORE UPDATE ON confidence_calibration
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Archived chart tags (2026-12-16, user: "within users can the admin get option to archive ... hide certain
-- tags"): review-ui hides every chart carrying one of these tags (chart list, Accuracy, Playground) unless an
-- admin switches Show archived on. Written by review-ui's Users page; nothing is deleted.
CREATE TABLE archived_tag (
    id          BIGSERIAL PRIMARY KEY,
    tag         VARCHAR(60) NOT NULL UNIQUE,
    user_id     BIGINT REFERENCES users(id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TRIGGER trg_archived_tag_updated_at
    BEFORE UPDATE ON archived_tag
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- QA ground truth (2026-11-25, user): every QA Ground Truth file loaded in Manual Review, its
-- rows upserted by (chart_name, page_number) -- the latest load of a page wins. Columns are the
-- Manual Review fields as the file gave them (after its headers are read); labels keeps the whole
-- row as uploaded. Written and read by review-ui only (History shows which charts have QA).
CREATE TABLE qa_ground_truth (
    id                      BIGSERIAL PRIMARY KEY,
    chart_name              VARCHAR(150) NOT NULL,
    page_number             INT NOT NULL,
    member_name             TEXT,
    member_dob              TEXT,
    member_id               TEXT,
    printed_or_handwritten  TEXT,
    dos_from                TEXT,
    dos_to                  TEXT,
    is_blank_or_junk        TEXT,
    is_duplicate            TEXT,
    page_type               TEXT,
    page_subtype            TEXT,
    codeable                TEXT,
    provider_credentials    TEXT,
    current_sequence        TEXT,
    actual_sequence         TEXT,
    labels                  JSONB NOT NULL DEFAULT '{}'::jsonb,
    source_file             TEXT,
    user_id                 BIGINT REFERENCES users(id) ON DELETE SET NULL,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_qa_ground_truth_chart_page UNIQUE (chart_name, page_number)
);
CREATE INDEX idx_qa_ground_truth_chart_name ON qa_ground_truth(chart_name);

CREATE TRIGGER trg_qa_ground_truth_updated_at
    BEFORE UPDATE ON qa_ground_truth
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE run_usage (
    id                       BIGSERIAL PRIMARY KEY,
    chart_id                 BIGINT REFERENCES chart_list(id) ON DELETE SET NULL,
    chart_name               VARCHAR(255) NOT NULL,
    trigger_id               VARCHAR(40),
    trigger_kind             VARCHAR(20),
    status                   VARCHAR(20) NOT NULL,
    partial                  TEXT,
    started_at               TIMESTAMPTZ NOT NULL,
    completed_at             TIMESTAMPTZ NOT NULL,
    seconds                  NUMERIC(10,1) NOT NULL,
    pages                    INT NOT NULL DEFAULT 0,
    ocr_ran                  BOOLEAN NOT NULL DEFAULT FALSE,
    stage_seconds            JSONB NOT NULL DEFAULT '{}'::jsonb,
    docintel_pages           INT NOT NULL DEFAULT 0,
    docintel_price_per_1000  NUMERIC(10,4),
    docintel_cost            NUMERIC(12,4) NOT NULL DEFAULT 0,
    llm_prompt_tokens        BIGINT NOT NULL DEFAULT 0,
    llm_completion_tokens    BIGINT NOT NULL DEFAULT 0,
    llm_cost                 NUMERIC(12,4) NOT NULL DEFAULT 0,
    llm_usage                JSONB NOT NULL DEFAULT '{}'::jsonb,
    currency                 VARCHAR(3) NOT NULL DEFAULT 'USD',
    error_message            TEXT,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TRIGGER trg_run_usage_updated_at
    BEFORE UPDATE ON run_usage
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE INDEX idx_run_usage_started_at ON run_usage(started_at);
CREATE INDEX idx_run_usage_chart_id ON run_usage(chart_id);
CREATE INDEX idx_run_usage_trigger_id ON run_usage(trigger_id);


-- 2026-12-20 (user: "a table that can store chart level - last run and also llm cost by type and total ... chart_name
-- as row, types as columns"): one row per chart, rewritten at the end of every run from that run's LLM calls
-- (apps/worker/usage.py). A batched call's cost is split evenly over the types it answered; encounter = the chart's
-- page-type consistency check (llm_encounter); other = a call of no known type. llm_cost = the sum of the type
-- columns; total_cost = llm_cost + docintel_cost. run_usage keeps every run.
CREATE TABLE chart_llm_cost (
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

CREATE INDEX idx_chart_llm_cost_chart_name ON chart_llm_cost(chart_name);

CREATE TRIGGER trg_chart_llm_cost_updated_at
    BEFORE UPDATE ON chart_llm_cost
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- Cost per page (2026-12-06, user): one row per page that cost something in a run -- Azure Doc
-- Intel read it, or an LLM call was made for it -- under its run_usage row. run_usage's Doc Intel
-- and LLM totals are the sum of these (plus an LLM call made for no page). Prices from
-- core-pipeline resources/canon/price_canon.json, stored with the row. llm_cases: the case codes
-- that sent the page (D1, M2, P3 ...). Cached input tokens are part of input, reasoning part of
-- output. Written by core-pipeline/apps/worker/usage.py.
CREATE TABLE page_usage (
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

CREATE TRIGGER trg_page_usage_updated_at
    BEFORE UPDATE ON page_usage
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE INDEX idx_page_usage_run_usage_id ON page_usage(run_usage_id);
CREATE INDEX idx_page_usage_chart_id ON page_usage(chart_id);
CREATE INDEX idx_page_usage_page_id ON page_usage(page_id);


-- Daily and hourly totals of run_usage (by the hour a run started).
CREATE OR REPLACE VIEW v_run_usage_daily AS
SELECT date_trunc('day', started_at)::date               AS day,
       count(*)                                          AS runs,
       count(*) FILTER (WHERE status = 'failed')          AS failed,
       sum(pages)                                        AS pages,
       round(sum(seconds), 1)                            AS seconds,
       round(sum(seconds) / NULLIF(sum(pages), 0), 2)    AS seconds_per_page,
       sum(docintel_pages)                               AS docintel_pages,
       round(sum(docintel_cost), 2)                      AS docintel_cost,
       sum(llm_prompt_tokens)                            AS llm_prompt_tokens,
       sum(llm_completion_tokens)                        AS llm_completion_tokens,
       round(sum(llm_cost), 2)                           AS llm_cost,
       round(sum(docintel_cost + llm_cost), 2)           AS total_cost,
       min(currency)                                     AS currency
  FROM run_usage
 GROUP BY 1;

CREATE OR REPLACE VIEW v_run_usage_hourly AS
SELECT date_trunc('hour', started_at)                    AS hour,
       count(*)                                          AS runs,
       count(*) FILTER (WHERE status = 'failed')          AS failed,
       sum(pages)                                        AS pages,
       round(sum(seconds), 1)                            AS seconds,
       sum(docintel_pages)                               AS docintel_pages,
       round(sum(docintel_cost), 2)                      AS docintel_cost,
       sum(llm_prompt_tokens + llm_completion_tokens)    AS llm_tokens,
       round(sum(llm_cost), 2)                           AS llm_cost
  FROM run_usage
 GROUP BY 1;


-- ---------------------------------------------------------------------
-- DERIVED VIEWS
-- ---------------------------------------------------------------------

-- Per-chart, per-stage page rollup. The orchestrator's chart-status rule
-- ("earliest stage where not every page is completed|skipped") reads this.
CREATE OR REPLACE VIEW v_chart_stage_progress AS
SELECT
    c.id                                                       AS chart_id,
    s.stage_name,
    s.pass_no,
    s.seq,
    s.label,
    s.is_phase1,
    COUNT(pss.id)                                              AS rows_present,
    (SELECT COUNT(*) FROM page_list p WHERE p.chart_id = c.id) AS pages_total,
    COUNT(*) FILTER (WHERE pss.status = 'pending')             AS pending,
    COUNT(*) FILTER (WHERE pss.status = 'processing')          AS processing,
    COUNT(*) FILTER (WHERE pss.status = 'completed')           AS completed,
    COUNT(*) FILTER (WHERE pss.status = 'failed')              AS failed,
    COUNT(*) FILTER (WHERE pss.status = 'skipped')             AS skipped
FROM chart_list c
CROSS JOIN pipeline_stage s
LEFT JOIN page_stage_status pss
       ON pss.chart_id = c.id
      AND pss.stage_name = s.stage_name
      AND pss.pass_no = s.pass_no
GROUP BY c.id, s.stage_name, s.pass_no, s.seq, s.label, s.is_phase1;


-- One row per ground-truth page. The page file is the stem (1 = 1.jpg / 1.png).
-- Result tables hang off page_list.id. No new columns on the source tables.
CREATE OR REPLACE VIEW v_accuracy_page AS
SELECT
    g.chart_name,
    g.page_number,
    g.source_page_id,
    c.updated_at                                              AS chart_updated_at,
    g.member_name,
    g.member_dob,
    g.member_id,
    g.dos_from                                                AS gt_dos_from,
    g.dos_to                                                  AS gt_dos_to,
    g.encounter_type,
    g.page_type                                               AS gt_page_type,
    g.codeable                                                AS gt_codeable,
    g.blank_page,
    g.junk_page,
    g.is_invoice,
    g.page_sequence,
    g.rotation,
    g.is_visible,
    g.rendering_provider,
    g.provider_signature,
    pl.page_name,
    -- Extracted = Extracted (LLM assist) when llm_assist ran (2026-12-05), else the raw value.
    (CASE WHEN to_jsonb(m) ->> 'llm_method' IS NOT NULL THEN to_jsonb(m) ->> 'llm_name'
          ELSE m.extracted_name END)::VARCHAR(255)            AS extracted_name,
    (CASE WHEN to_jsonb(m) ->> 'llm_method' IS NOT NULL THEN (to_jsonb(m) ->> 'llm_dob')::date
          ELSE m.extracted_dob END)                           AS extracted_dob,
    m.extracted_member_id,
    (CASE WHEN to_jsonb(d) ->> 'llm_method' IS NOT NULL THEN (to_jsonb(d) ->> 'llm_dos_from')::date
          ELSE d.date_of_service_from END)                    AS date_of_service_from,
    (CASE WHEN to_jsonb(d) ->> 'llm_method' IS NOT NULL THEN (to_jsonb(d) ->> 'llm_dos_to')::date
          ELSE d.date_of_service_to END)                      AS date_of_service_to,
    -- Extracted = the LLM's blank / junk verdict when it answered (2026-12-08), else the stage's.
    (CASE WHEN to_jsonb(b) ->> 'llm_method' = 'llm' THEN to_jsonb(b) ->> 'llm_blank_junk_flag'
          ELSE b.blank_junk_flag END)::VARCHAR(20)            AS blank_junk_flag,
    (CASE WHEN to_jsonb(b) ->> 'llm_method' = 'llm' THEN to_jsonb(b) ->> 'llm_junk_subtype'
          ELSE b.junk_subtype END)::VARCHAR(50)               AS junk_subtype,
    -- "Page Type (Sub-type)", the shape review-ui shows; a pre-taxonomy row
    -- already holds that string in page_subtype.
    -- Extracted page type = the LLM's when it answered (2026-12-08, user), else the stage's.
    (CASE WHEN (CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_type' ELSE pc.page_type END) IS NOT NULL AND (CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_type' ELSE pc.page_type END) <> (CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_subtype' ELSE pc.page_subtype END)
          THEN (CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_type' ELSE pc.page_type END) || ' (' || (CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_subtype' ELSE pc.page_subtype END) || ')'
          ELSE COALESCE((CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_subtype' ELSE pc.page_subtype END), (CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_type' ELSE pc.page_type END)) END)::VARCHAR(200) AS page_subtype,
    (CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_classification_category'
          ELSE pc.classification_category END)::VARCHAR(20)  AS classification_category,
    (
        SELECT mm.external_member_id
          FROM manifest_member_list mm
         WHERE mm.record_id = g.chart_name
         ORDER BY mm.id
         LIMIT 1
    )                                                         AS external_member_id,
    (
        EXISTS (SELECT 1 FROM member_extraction_results mx WHERE mx.chart_id = c.id)
        OR EXISTS (SELECT 1 FROM member_verification_summary vx WHERE vx.chart_id = c.id)
    )                                                         AS member_known,
    EXISTS (SELECT 1 FROM dos_extraction_results dx WHERE dx.chart_id = c.id) AS dos_known,
    EXISTS (SELECT 1 FROM blank_junk_classification bx WHERE bx.chart_id = c.id) AS junk_known,
    EXISTS (SELECT 1 FROM page_classification px WHERE px.chart_id = c.id) AS codeable_known,
    g.updated_at                                              AS ground_truth_updated_at,
    -- Appended (a replaced view keeps its earlier columns in order): the
    -- stored text orientation, and the Final values the accuracy view scores
    -- ahead of the Extracted ones.
    q.orientation_angle,
    EXISTS (SELECT 1 FROM ocr_quality_results qx WHERE qx.chart_id = c.id) AS rotation_known,
    f.page_type                                               AS final_page_type,
    f.page_subtype                                            AS final_page_subtype,
    f.classification_category                                 AS final_category,
    f.dos_from                                                AS final_dos_from,
    f.dos_to                                                  AS final_dos_to,
    -- Provider Credentials ground truth (provider_signature is Yes / No).
    g.provider_credentials                                    AS gt_provider_credentials,
    -- The signature rows' provider and credentials, as review-ui shows them.
    f.provider_name                                           AS final_provider_name,
    to_jsonb(f) ->> 'provider_credentials'                    AS final_provider_credentials,
    to_jsonb(f) -> 'signers'                                  AS final_signers,
    to_jsonb(f) ->> 'provider_version'                        AS final_provider_version,
    -- Provider Signature accuracy: did the pipeline find a signature ('true' / 'false';
    -- NULL on a database whose imaging_final has no such column).
    to_jsonb(f) ->> 'signature_present'                       AS final_signature_present,
    -- Is Visible from the page-tag model (NULL = not measured), for Visibility Match %.
    q.is_visible                                              AS algo_is_visible,
    -- The reviewer's Is Duplicate (Yes / Partial / No), for Duplicate accuracy.
    g.is_duplicate                                            AS gt_is_duplicate,
    -- Each metric's Final confidence (2026-11-19): the page / chart confidence level.
    to_jsonb(f) -> 'confidences'                              AS final_confidences,
    -- Stage 1's measured confidences (orientation ...), 2026-11-19.
    q.quality_detail -> 'confidences'                          AS measured_confidences,
    -- The page classifier's model / keyword agreement (2026-11-24): its leaf, both rankings and
    -- the tier, for the Confidence Analysis' Agreement view.
    jsonb_build_object('tier', pc.axes #>> '{leaf,agreement,tier}', 'leaf', pc.axes #>> '{leaf,leaf}',
                       'model_source', pc.axes #>> '{leaf,model_source}',
                       'model_top', pc.axes #> '{leaf,model_top}', 'keyword_top', pc.axes #> '{leaf,keyword_top}')
                                                              AS classification_agreement,
    -- Readability v2 (2026-11-28): the pipeline's Is Readable (true / false; NULL = older run or
    -- Not Applicable) and its rule (R0 = blank page, Not Applicable: left out of accuracy).
    to_jsonb(q) -> 'is_readable'                              AS algo_is_readable,
    to_jsonb(f) ->> 'readability_rule'                        AS final_readability_rule,
    -- Extracted without the LLM assist (2026-12-05): review-ui's "No LLM" switch.
    m.extracted_name                                          AS raw_extracted_name,
    m.extracted_dob                                           AS raw_extracted_dob,
    d.date_of_service_from                                    AS raw_date_of_service_from,
    d.date_of_service_to                                      AS raw_date_of_service_to,
    -- 2026-12-08: blank / junk without the LLM assist (the stage's own verdict).
    b.blank_junk_flag                                         AS raw_blank_junk_flag,
    b.junk_subtype                                            AS raw_junk_subtype,
    -- the page type as the classifier left it (2026-12-08), for No LLM
    (CASE WHEN pc.page_type IS NOT NULL AND pc.page_type <> pc.page_subtype
          THEN pc.page_type || ' (' || pc.page_subtype || ')'
          ELSE COALESCE(pc.page_subtype, pc.page_type) END)::VARCHAR(200) AS raw_page_subtype,
    pc.classification_category                                AS raw_classification_category
FROM page_ground_truth g
LEFT JOIN chart_list c
       ON c.chart_name = g.chart_name
LEFT JOIN LATERAL (
    SELECT p.id, p.page_name
      FROM page_list p
     WHERE p.chart_id = c.id
       AND (
            p.page_name = g.source_page_id
         OR split_part(p.page_name, '.', 1) = g.page_number::text
       )
     ORDER BY (p.page_name IS NOT DISTINCT FROM g.source_page_id) DESC, p.id
     LIMIT 1
) pl ON TRUE
LEFT JOIN member_extraction_results m ON m.page_id = pl.id
LEFT JOIN dos_extraction_results d ON d.page_id = pl.id
-- The table, not v_page_blank_junk_final: its llm_* columns (2026-12-08) are not in the view.
LEFT JOIN blank_junk_classification b ON b.page_id = pl.id AND b.is_final
LEFT JOIN page_classification pc ON pc.page_id = pl.id
LEFT JOIN ocr_quality_results q ON q.page_id = pl.id
LEFT JOIN imaging_final f ON f.page_id = pl.id;


-- #####################################################################
-- #####################################################################
-- ##                                                                 ##
-- ##   PART 2 — NOT IMPLEMENTED YET (proposals)                      ##
-- ##   Nothing reads or writes these. Written to be re-runnable:     ##
-- ##   migrations/2026-11-07.sql creates the same on an existing DB. ##
-- ##                                                                 ##
-- #####################################################################
-- #####################################################################


-- ---------------------------------------------------------------------
-- STAGE REGISTRY — unorchestrated stages only
-- ---------------------------------------------------------------------
-- rejection_logic stays out of the chain (is_phase1 = FALSE), so registering it
-- cannot stall a chart.

INSERT INTO pipeline_stage (stage_name, pass_no, seq, label, is_phase1) VALUES
    ('rejection_logic',  1, 120, 'Rejection Logic',              FALSE)
ON CONFLICT (stage_name, pass_no) DO NOTHING;

-- ---------------------------------------------------------------------
-- PAGE-LEVEL RESULT TABLES
-- ---------------------------------------------------------------------
-- page_classification lives in Part 1 (codeable / non-codable / discharge).

CREATE TABLE IF NOT EXISTS chunk_results (
    id           BIGSERIAL PRIMARY KEY,
    chart_id     BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_id      BIGINT NOT NULL REFERENCES page_list(id) ON DELETE CASCADE,
    seq          INT NOT NULL,
    chunk_text   TEXT NOT NULL,
    char_start   INT,
    char_end     INT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (page_id, seq)
);

DROP TRIGGER IF EXISTS trg_chunk_results_updated_at ON chunk_results;
CREATE TRIGGER trg_chunk_results_updated_at
    BEFORE UPDATE ON chunk_results
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE INDEX IF NOT EXISTS idx_chunk_results_chart_id ON chunk_results(chart_id);
CREATE INDEX IF NOT EXISTS idx_chunk_results_page_id ON chunk_results(page_id);

-- encounter_type_results + page_sequencing_results live in Part 1 now.

-- ---------------------------------------------------------------------
-- VERIFICATION & DECISION
-- ---------------------------------------------------------------------
-- Columns mirror the Part 1 Member_Verification contract so a ported run is
-- diffable against the reference implementation.


CREATE TABLE IF NOT EXISTS rejection_results (
    id            BIGSERIAL PRIMARY KEY,
    chart_id      BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    decision      VARCHAR(10) NOT NULL CHECK (decision IN ('accept','reject','flag')),
    reason        TEXT,
    user_id       BIGINT REFERENCES users(id),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_rejection_results_updated_at ON rejection_results;
CREATE TRIGGER trg_rejection_results_updated_at
    BEFORE UPDATE ON rejection_results
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE INDEX IF NOT EXISTS idx_rejection_results_chart_id ON rejection_results(chart_id);




CREATE TABLE IF NOT EXISTS invoice_matching_results (
    id                  BIGSERIAL PRIMARY KEY,
    chart_id            BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    invoice_reference   VARCHAR(100),
    match_status        VARCHAR(30),
    confidence          NUMERIC(5,4),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_invoice_matching_results_updated_at ON invoice_matching_results;
CREATE TRIGGER trg_invoice_matching_results_updated_at
    BEFORE UPDATE ON invoice_matching_results
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE INDEX IF NOT EXISTS idx_invoice_matching_results_chart_id ON invoice_matching_results(chart_id);


CREATE TABLE IF NOT EXISTS ground_truth_csv (
    id              BIGSERIAL PRIMARY KEY,
    chart_id        BIGINT REFERENCES chart_list(id) ON DELETE CASCADE,
    csv_file_name   VARCHAR(255) NOT NULL,
    row_number      INT,
    labeled_fields  JSONB NOT NULL,
    user_id         BIGINT REFERENCES users(id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_ground_truth_csv_updated_at ON ground_truth_csv;
CREATE TRIGGER trg_ground_truth_csv_updated_at
    BEFORE UPDATE ON ground_truth_csv
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE INDEX IF NOT EXISTS idx_ground_truth_csv_chart_id ON ground_truth_csv(chart_id);

-- ---------------------------------------------------------------------
-- OPERATIONAL
-- ---------------------------------------------------------------------


-- ---------------------------------------------------------------------
-- OPERATIONAL
-- ---------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS model_registry (
    id                 BIGSERIAL PRIMARY KEY,
    model_name         VARCHAR(100) NOT NULL,
    model_type         VARCHAR(20) NOT NULL CHECK (model_type IN ('classification','ner','llm','ocr')),
    model_algorithm    VARCHAR(50),
    version            VARCHAR(30) NOT NULL,
    storage_type       VARCHAR(10) NOT NULL CHECK (storage_type IN ('blob','docker')),
    storage_location   TEXT NOT NULL,
    training_metrics   JSONB,
    trained_at         TIMESTAMPTZ,
    is_active          BOOLEAN NOT NULL DEFAULT FALSE,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (model_name, version)
);

DROP TRIGGER IF EXISTS trg_model_registry_updated_at ON model_registry;
CREATE TRIGGER trg_model_registry_updated_at
    BEFORE UPDATE ON model_registry
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE INDEX IF NOT EXISTS idx_model_registry_name_active ON model_registry(model_name, is_active);

-- Audit log today; a work queue when a worker process lands. lease_expires_at
-- and heartbeat_at are what a claim/lease loop needs.

CREATE OR REPLACE VIEW pipeline_stage_performance AS
SELECT
    stage_name,
    COUNT(*)                                                             AS total_jobs,
    COUNT(*) FILTER (WHERE status = 'completed')                         AS completed_jobs,
    COUNT(*) FILTER (WHERE status = 'failed')                            AS failed_jobs,
    ROUND(AVG(duration_seconds) FILTER (WHERE status = 'completed'), 2)  AS avg_duration_seconds,
    ROUND(100.0 * COUNT(*) FILTER (WHERE status = 'completed') / NULLIF(COUNT(*), 0), 2) AS success_rate_pct
FROM pipeline_jobs
GROUP BY stage_name;


CREATE TABLE IF NOT EXISTS field_accuracy_log (
    id                BIGSERIAL PRIMARY KEY,
    chart_id          BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    model_id          BIGINT REFERENCES model_registry(id),
    field_name        VARCHAR(100) NOT NULL,
    predicted_value   TEXT,
    actual_value      TEXT,
    is_correct        BOOLEAN,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_field_accuracy_log_updated_at ON field_accuracy_log;
CREATE TRIGGER trg_field_accuracy_log_updated_at
    BEFORE UPDATE ON field_accuracy_log
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE INDEX IF NOT EXISTS idx_field_accuracy_log_chart_id ON field_accuracy_log(chart_id);
CREATE INDEX IF NOT EXISTS idx_field_accuracy_log_model_id ON field_accuracy_log(model_id);


CREATE TABLE IF NOT EXISTS model_accuracy_snapshots (
    id                BIGSERIAL PRIMARY KEY,
    model_id          BIGINT NOT NULL REFERENCES model_registry(id) ON DELETE CASCADE,
    evaluation_batch  VARCHAR(100),
    metric_name       VARCHAR(50) NOT NULL,
    metric_value      NUMERIC(7,4) NOT NULL,
    sample_size       INT,
    notes             TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_model_accuracy_snapshots_updated_at ON model_accuracy_snapshots;
CREATE TRIGGER trg_model_accuracy_snapshots_updated_at
    BEFORE UPDATE ON model_accuracy_snapshots
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE INDEX IF NOT EXISTS idx_model_accuracy_snapshots_model_id ON model_accuracy_snapshots(model_id);


CREATE OR REPLACE VIEW model_accuracy_latest AS
SELECT DISTINCT ON (mr.id, s.metric_name)
    mr.id AS model_id, mr.model_name, mr.version, mr.storage_type,
    s.metric_name, s.metric_value, s.sample_size, s.created_at
FROM model_registry mr
JOIN model_accuracy_snapshots s ON s.model_id = mr.id
ORDER BY mr.id, s.metric_name, s.created_at DESC;


CREATE TABLE IF NOT EXISTS manual_review (
    id                BIGSERIAL PRIMARY KEY,
    chart_id          BIGINT NOT NULL REFERENCES chart_list(id) ON DELETE CASCADE,
    page_id           BIGINT REFERENCES page_list(id) ON DELETE CASCADE,
    user_id           BIGINT REFERENCES users(id),
    module_type       VARCHAR(50) NOT NULL,
    actual_value      TEXT,
    feedback          TEXT,
    suggested_value   TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_manual_review_chart_id ON manual_review(chart_id);
CREATE INDEX IF NOT EXISTS idx_manual_review_page_id ON manual_review(page_id);
CREATE INDEX IF NOT EXISTS idx_manual_review_user_id ON manual_review(user_id);
CREATE INDEX IF NOT EXISTS idx_manual_review_module_type ON manual_review(module_type);

DROP TRIGGER IF EXISTS trg_manual_review_updated_at ON manual_review;
CREATE TRIGGER trg_manual_review_updated_at
    BEFORE UPDATE ON manual_review
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


CREATE TABLE IF NOT EXISTS audit_log (
    id          BIGSERIAL PRIMARY KEY,
    chart_id    BIGINT REFERENCES chart_list(id) ON DELETE SET NULL,
    user_id     BIGINT REFERENCES users(id),
    action      VARCHAR(50) NOT NULL,
    details     JSONB,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_audit_log_updated_at ON audit_log;
CREATE TRIGGER trg_audit_log_updated_at
    BEFORE UPDATE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE INDEX IF NOT EXISTS idx_audit_log_chart_id ON audit_log(chart_id);

-- ---------------------------------------------------------------------
-- DERIVED VIEWS
-- ---------------------------------------------------------------------

-- Per-chart, per-stage page rollup. The orchestrator's chart-status rule
-- ("earliest stage where not every page is completed|skipped") reads this.

CREATE OR REPLACE VIEW consolidated_chart_results AS
SELECT
    c.id                          AS chart_id,
    c.chart_name,
    c.blob_container,
    c.blob_path,
    c.page_count,
    c.status                      AS chart_status,
    c.current_stage,
    c.run_id,
    c.batch_id,

    mv.final_status               AS verification_status,
    mv.document_decision          AS verification_decision,
    mv.matched_name               AS verified_name,
    mv.confidence                 AS verification_confidence,
    mv.wrong_member_pages,
    mv.reject_threshold,

    rj.decision                   AS rejection_decision,
    rj.reason                     AS rejection_reason,

    bj.blank_count,
    bj.junk_count,
    bj.duplicate_count            AS bj_duplicate_count,
    pc.codeable_count,
    pc.non_codeable_count,
    pc.discharge_summary_count,
    pc.duplicate_count,

    seq.sequenced_page_count,
    enc.encounter_count,
    dos.earliest_dos,
    dos.latest_dos,

    COALESCE(sig.any_signature_present, false) AS signature_present,
    im.match_status                AS invoice_match_status,
    (gt.row_count > 0)             AS has_ground_truth,

    c.created_at,
    c.updated_at

FROM chart_list c

LEFT JOIN member_verification_summary mv ON mv.chart_id = c.id

LEFT JOIN LATERAL (
    SELECT * FROM rejection_results r
    WHERE r.chart_id = c.id ORDER BY r.created_at DESC LIMIT 1
) rj ON true

LEFT JOIN LATERAL (
    SELECT
        COUNT(*) FILTER (WHERE blank_junk_flag = 'blank') AS blank_count,
        COUNT(*) FILTER (WHERE blank_junk_flag = 'junk')  AS junk_count,
        COUNT(*) FILTER (WHERE blank_junk_flag = 'duplicate') AS duplicate_count
    FROM v_page_blank_junk_final b WHERE b.chart_id = c.id
) bj ON true

LEFT JOIN LATERAL (
    SELECT
        COUNT(*) FILTER (WHERE classification_category = 'codeable')         AS codeable_count,
        COUNT(*) FILTER (WHERE classification_category = 'non_codeable')     AS non_codeable_count,
        COUNT(*) FILTER (WHERE classification_category = 'discharge_summary') AS discharge_summary_count,
        COUNT(*) FILTER (WHERE duplicate_flag)                                AS duplicate_count
    FROM page_classification p WHERE p.chart_id = c.id
) pc ON true

LEFT JOIN LATERAL (
    SELECT COUNT(*) AS sequenced_page_count FROM page_sequencing_results s WHERE s.chart_id = c.id
) seq ON true

LEFT JOIN LATERAL (
    SELECT COUNT(DISTINCT encounter_type) AS encounter_count FROM encounter_type_results e WHERE e.chart_id = c.id
) enc ON true

LEFT JOIN LATERAL (
    SELECT MIN(date_of_service_from) AS earliest_dos, MAX(date_of_service_to) AS latest_dos
    FROM dos_extraction_results d WHERE d.chart_id = c.id
) dos ON true

LEFT JOIN LATERAL (
    SELECT bool_or(signature_present) AS any_signature_present
    FROM provider_signature_results p WHERE p.chart_id = c.id
) sig ON true

LEFT JOIN LATERAL (
    SELECT * FROM invoice_matching_results i WHERE i.chart_id = c.id ORDER BY i.created_at DESC LIMIT 1
) im ON true

LEFT JOIN LATERAL (
    SELECT COUNT(*) AS row_count FROM ground_truth_csv g WHERE g.chart_id = c.id
) gt ON true;

-- =====================================================================
-- End of schema
-- =====================================================================
