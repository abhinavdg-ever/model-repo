-- 2026-12-09 (user): Provider Signature on the Accuracy page showed no Algo signature or credentials on
-- a database whose imaging_final lacked the provider columns: the Final stage writes only the columns
-- the table has, so the values were dropped without an error. Additive and re-runnable.

ALTER TABLE imaging_final ADD COLUMN IF NOT EXISTS provider_name        TEXT;
ALTER TABLE imaging_final ADD COLUMN IF NOT EXISTS provider_credentials TEXT;
ALTER TABLE imaging_final ADD COLUMN IF NOT EXISTS signers              JSONB;
ALTER TABLE imaging_final ADD COLUMN IF NOT EXISTS provider_version     SMALLINT;
ALTER TABLE imaging_final ADD COLUMN IF NOT EXISTS provider_confidence  NUMERIC(5,4);
ALTER TABLE imaging_final ADD COLUMN IF NOT EXISTS signature_present    BOOLEAN;

-- The LLM assist's provider answer (2026-12-05), read by Final.
ALTER TABLE provider_signature_results ADD COLUMN IF NOT EXISTS llm_signature_present    BOOLEAN;
ALTER TABLE provider_signature_results ADD COLUMN IF NOT EXISTS llm_provider_name        TEXT;
ALTER TABLE provider_signature_results ADD COLUMN IF NOT EXISTS llm_provider_credentials TEXT;
ALTER TABLE provider_signature_results ADD COLUMN IF NOT EXISTS llm_confidence           NUMERIC(5,4);
ALTER TABLE provider_signature_results ADD COLUMN IF NOT EXISTS llm_method               VARCHAR(20);
ALTER TABLE provider_signature_results ADD COLUMN IF NOT EXISTS llm_detail               JSONB;

-- A page on which a new note starts partway down: it starts its document and ends the previous one
-- (the encounters overlap on it; modules/continuity/note_start.py).
ALTER TABLE page_continuity_results ADD COLUMN IF NOT EXISTS is_shared_start BOOLEAN NOT NULL DEFAULT FALSE;
