-- Bring an existing imaging-pipeline database up to schema/schema.sql.
--
-- Runs every file in schema/migrations/ in date order. Each file only adds or replaces
-- (ADD COLUMN IF NOT EXISTS, CREATE ... IF NOT EXISTS, CREATE OR REPLACE VIEW,
-- ON CONFLICT DO NOTHING), so this is safe to run on any database built from schema.sql, at
-- any age, as often as you like. Stops at the first error.
-- A NEW database does not need this: apply schema.sql alone.
--
--   Ubuntu VM / macOS:   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f schema/migrate.sql
--   Windows PowerShell:  psql $env:DATABASE_URL -v ON_ERROR_STOP=1 -f schema\migrate.sql
--
-- Run it as the owner of the tables (the DATABASE_URL user). \ir resolves each file
-- next to this one, so it works from any folder.
-- When you add a migration: a new dated file in migrations/, a new line below, the same
-- change in schema.sql, and a line at the top of schema/CHANGELOG.md.

\set ON_ERROR_STOP on
SET client_min_messages TO WARNING;

\echo '2026-10-16  ground truth Member ID, kv_extract stage, page-tag columns, accuracy view'
\ir migrations/2026-10-16.sql
\echo '2026-10-19  provider signature v2, continuity gap scorer, manifest metadata, users, encounter type'
\ir migrations/2026-10-19.sql
\echo '2026-10-21  encounter review, project scope, heading candidates'
\ir migrations/2026-10-21.sql
\echo '2026-10-22  duplicate confidence'
\ir migrations/2026-10-22.sql
\echo '2026-10-25  imaging_final confidences, Production Mode columns'
\ir migrations/2026-10-25.sql
\echo '2026-10-27  ground-truth encounter label, member other_names'
\ir migrations/2026-10-27.sql
\echo '2026-10-28  chart_review'
\ir migrations/2026-10-28.sql
\echo '2026-10-31  junk subtype Cards'
\ir migrations/2026-10-31.sql
\echo '2026-11-07  chart tags, stage label, accuracy view, run_usage monitoring'
\ir migrations/2026-11-07.sql
\echo '2026-11-12  accuracy view: the pipeline''s Is Visible'
\ir migrations/2026-11-12.sql
\echo '2026-11-13  accuracy view: the ground truth''s Is Duplicate'
\ir migrations/2026-11-13.sql
\echo '2026-11-15  chart_list.chart_cluster (chart-clustering)'
\ir migrations/2026-11-15.sql
\echo '2026-11-19  accuracy view: each metric''s Final confidence'
\ir migrations/2026-11-19.sql
\echo '2026-11-23  continuity decided_by: the ML mode''s model / visual_continues'
\ir migrations/2026-11-23.sql
\echo '2026-11-24  confidence_calibration (Page Type / Codability curves)'
\ir migrations/2026-11-24.sql
\echo '2026-11-25  qa_ground_truth (Manual Review QA Ground Truth rows)'
\ir migrations/2026-11-25.sql
\echo '2026-11-28  is_readable on ocr_quality_results and imaging_final'
\ir migrations/2026-11-28.sql
\echo '2026-11-29  member_verification_summary: split'
\ir migrations/2026-11-29.sql
\echo '2026-12-05/06  LLM assist: llm_* columns, llm_assist stage, v_accuracy_page Extracted; Progress Note sections;'
\echo '              page_usage (cost per page); chart_list.chart_quality; rotation stage; Final OCR 1 first; blank / junk one pass; 14-stage chain'
\ir migrations/2026-12-06.sql
\echo '2026-12-08  blank / junk raw / llm / final: llm_* columns on blank_junk_classification'
\ir migrations/2026-12-08.sql
\echo '2026-12-09  imaging_final provider / signature columns; provider_signature_results llm_* columns'
\ir migrations/2026-12-09.sql
\echo '2026-12-12  overhaul: an LLM check inside each stage; llm_page_type replaces llm_assist'
\ir migrations/2026-12-12.sql
\echo '2026-12-16  archived_tag: review-ui hides charts with an archived tag'
\ir migrations/2026-12-16.sql
\echo '2026-12-17  chart_list.language + page_list.language: the Spanish check writes them; Accuracy leaves Spanish charts out'
\ir migrations/2026-12-17.sql
\echo '2026-12-19  page_list.spanish_share; page sequencing before continuity (seq 86); chart_sequencing_results'
\ir migrations/2026-12-19.sql
\echo '2026-12-20  chart_llm_cost: last run per chart, LLM cost by type and total'
\ir migrations/2026-12-20.sql
\echo '2026-12-22  blank_junk_classification.page_match_score + encounter_match_score'
\ir migrations/2026-12-22.sql
\echo '2026-12-27  chart_list.spanish_share; old pipeline_stage rows, Part 2 tables, unused columns, page_usage and confidence_calibration dropped'
\ir migrations/2026-12-27.sql
\echo '2026-12-30  page_continuity_results.evidence + score; member_extraction_results.other_dobs'
\ir migrations/2026-12-30.sql
\echo '2027-01-01  users.role lead; chart_allocation'
\ir migrations/2027-01-01.sql
\echo 'Done: the database matches schema/schema.sql.'
