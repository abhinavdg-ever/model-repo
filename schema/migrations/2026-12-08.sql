-- 2026-12-08 (user): raw / llm / final for blank / junk, as DOS and member. blank_junk_classification's
-- own columns stay the blank / junk stage's verdict; the LLM assist's goes to llm_*. Additive, re-runnable.

ALTER TABLE blank_junk_classification
    ADD COLUMN IF NOT EXISTS duplicate_confidence NUMERIC(5,4),
    ADD COLUMN IF NOT EXISTS llm_blank_junk_flag VARCHAR(20),
    ADD COLUMN IF NOT EXISTS llm_junk_subtype VARCHAR(50),
    ADD COLUMN IF NOT EXISTS llm_confidence NUMERIC(5,4),
    ADD COLUMN IF NOT EXISTS llm_method VARCHAR(20);

CREATE OR REPLACE VIEW v_page_blank_junk_final AS
SELECT chart_id, page_id, blank_junk_flag, junk_subtype, duplicate_of_page_id,
       ocr_source, pass_no, confidence, reason, updated_at,
       duplicate_confidence,
       llm_blank_junk_flag, llm_junk_subtype, llm_confidence, llm_method
FROM blank_junk_classification
WHERE is_final;

-- v_accuracy_page: Extracted blank / junk = the LLM's verdict when it answered.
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
    (CASE WHEN pc.page_type IS NOT NULL AND pc.page_type <> pc.page_subtype
          THEN pc.page_type || ' (' || pc.page_subtype || ')'
          ELSE COALESCE(pc.page_subtype, pc.page_type) END)::VARCHAR(200) AS page_subtype,
    pc.classification_category,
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
