# Schema changelog

Newest first. Before 2026-11-07 the schema was two files: `v1.sql` (implemented) and `v2.sql`
(proposals). Both are now `schema.sql`, Part 1 and Part 2. Older entries keep the old names.

## 2027-01-01 -- Lead role, chart_allocation

`users.role` also takes `lead` (a reviewer who can allocate). `chart_allocation` (chart_name unique, user_id, seq): who
a chart is allocated to, from History's Allocation upload. `migrations/2027-01-01.sql`.

## 2026-12-31 -- schema/pending merged into migrations

The `pending/` files were merged by date (user: "consolidate by date and add"): `migrations/2026-12-27.sql`
(spanish_share, pipeline_stage cleanup, Part 2 tables, unused columns + page_usage, confidence_calibration) and
`migrations/2026-12-30.sql` (continuity evidence / score, other_dobs), both run by `migrate.sql`. `schema.sql` no longer
defines the dropped columns, `page_usage` or `confidence_calibration`. `2026-12-27.sql` is the one migration that drops.

## 2026-12-30 -- member_extraction_results.other_dobs

`other_dobs JSONB NOT NULL DEFAULT '[]'`: the page's other DOBs read above the Extracted cut, shown beside its DOB (user: "Same as member name same logic"). Now in `migrations/2026-12-30.sql`; the pipeline writes it only when the column exists.

```
 * page_continuity_results.evidence / score back (2026-12-30, user: 'add the column back'): the Break Before's
   signals and score for review-ui's Debug tab; pending/2026-12-30_continuity_evidence.sql adds them to a database
   that ran 2026-12-27_drop_unused_columns.sql (which no longer drops them).
 * confidence_calibration dropped (2026-12-27, user): review-ui no longer reads or writes it;
   schema/pending/2026-12-27_drop_confidence_calibration.sql drops it from an existing database.
 * Pruned (2026-12-27, user): Part 2 removed from schema.sql (chunks, rejection, invoice matching, ground_truth_csv,
   model registry, accuracy logs, manual_review, audit_log, their views, the rejection_logic stage); existing
   databases: pending/2026-12-27_drop_part2.sql. Columns nothing read stopped being written and are dropped by
   pending/2026-12-27_drop_unused_columns.sql (with page_usage); the code runs with or without it.
 * schema/pending/ (2026-12-27, user): new database changes kept apart from schema.sql / migrations; applied by hand. First two: chart_list.spanish_share (every page word-weighted) and a pipeline_stage clean-up (rows the chain no longer runs, with their page_stage_status rows).
 * blank_junk_classification.page_match_score + encounter_match_score (2026-12-22, user; migrations/2026-12-22.sql):
   the duplicate check's best page-to-page match and the page's encounter's best match to another encounter, on
   its pass-3 row (0-1, NULL when none).
 * chart_llm_cost (2026-12-20, user; migrations/2026-12-20.sql): one row per chart, rewritten at the end of every
   run -- last run's times, status, pages, LLM calls, LLM cost by type (rotation, readability, blank_junk,
   page_type, member, signature, dos, encounter, duplicates, other), llm_cost, docintel_cost, total_cost.
 * chart_sequencing_results (2026-12-19, user; migrations/2026-12-19.sql): the page_sequencing stage's chart
   summary, one row per chart (method v9 / scan, average and lowest page confidence, p_out_of_order, pages moved,
   Main pages; chart_name repeated). Shown in review-ui's Page Sequencing.
 * pipeline_stage: page_sequencing seq 86 (was 115), before continuity (2026-12-19, user; migrations/2026-12-19.sql).
 * page_list.spanish_share (2026-12-19, user; migrations/2026-12-19.sql): the page's Spanish share, 0-1, written
   with page_list.language by the section_headers stage (every run) and utilities/spanish_check.py; language is
   spanish only on very strong evidence (over 80%, 20+ Spanish words). Over 0.80 lifts the page's LLM budget.
 * chart_list.language + page_list.language (2026-12-17, user; migrations/2026-12-17.sql): spanish / mixed /
   english / unknown, written by utilities/spanish_check.py (NULL: not checked). The chart's is only a filter
   (review-ui's Accuracy View leaves Spanish charts out); each page carries its own.
 * archived_tag (2026-12-16, user; migrations/2026-12-16.sql): review-ui's Users page archives chart tags; a chart
   carrying one is hidden in the chart list, Accuracy and the Playground unless an admin turns Show archived on.
 * page_continuity_results.decided_by (2026-12-12, migrations/2026-12-12.sql): the CHECK allows 'llm' (the
   continuity LLM, LLM_CONTINUITY); continuity failed on its first LLM answer.
 * Three value layers (2026-12-12, user; migrations/2026-12-12.sql): Extracted = the stage tables, Final =
   imaging_final (no LLM answer), Final (LLM) = the new imaging_final_llm (imaging_final's columns +
   member_match, llm_detail; llm_final copies Final, then writes the LLM's values). imaging_final.final_llm_*
   is gone. pipeline_stage: page_sequencing moves to seq 115 and member_decision (120) is new, both after
   llm_encounter, on Final (LLM); imaging_final is 'Final + Chart Quality'. The stage tables' llm_*
   columns (dos / member / provider / blank_junk / page_classification) are no longer written and left
   out of schema.sql and the older migrations; schema/tools/drop_stage_llm_columns.sql drops them by hand.
 * Overhaul (2026-12-12, migrations/2026-12-12.sql): pipeline_stage llm_page_type (seq 85, the
   low-confidence page types) replaces llm_assist (kept, retired: is_phase1 FALSE, seq 185);
   duplicates (seq 90) after continuity, now 'Continuity + Encounter Type'; llm_final (105) and
   llm_encounter (110) after imaging_final; imaging_final.final_llm_* (Final (LLM), the third value
   layer: page type, DOS, signature, provider, member match, final_llm_detail).
 * Shared pages (2026-12-09, migrations/2026-12-09.sql): page_continuity_results.is_shared_start -- a new
   note starts partway down the page; it starts its document and also ends the previous one (the
   Encounter tab shows the two encounters overlapping on it; Final's one-signature rule reads it as
   the previous encounter's last page).
 * Provider signature columns (2026-12-09, migrations/2026-12-09.sql): imaging_final's provider_name,
   provider_credentials, signers, provider_version, provider_confidence, signature_present and
   provider_signature_results' llm_* columns ensured (a database without them lost Final's signature
   silently; Accuracy showed no Algo signature). tools/check_signature.sql checks a chart (DBeaver).
 * Page type raw / llm / final (2026-12-08, migrations/2026-12-08.sql): page_classification gains llm_page_type,
   llm_page_subtype, llm_classification_category, llm_confidence, llm_method, llm_detail (the LLM assist's page
   type; the classifier's stays, Final in imaging_final). v_accuracy_page's page_subtype / classification_category
   read the LLM's when it answered; raw_page_subtype / raw_classification_category appended.
 * Blank / junk raw / llm / final (2026-12-08, migrations/2026-12-08.sql): blank_junk_classification gains
   llm_blank_junk_flag, llm_junk_subtype, llm_confidence, llm_method (the LLM assist's verdict; the stage's stays in
   the plain columns, Final in imaging_final). v_page_blank_junk_final is unchanged (readers of llm_* use the
   table WHERE is_final); v_accuracy_page's blank_junk_flag / junk_subtype read the LLM's when it answered, raw_blank_junk_flag /
   raw_junk_subtype appended.
 * Note section ground truth (2026-12-06, migrations/2026-12-06.sql): page_ground_truth gains note_section TEXT
   (Note / Additional / Signature = the note-end page), entered in review-ui's Page Classification.
 * The 14-stage chain (2026-12-06, migrations/2026-12-06.sql): pipeline_stage ('encounter_type', 1) is no longer
   phase 1 (row kept; continuity decides the encounter type). Phase-1 labels follow the 14-stage flow (OCR:
   Tesseract / OCR: Docling, Azure DocIntel + Readability, Member Extraction, Page Type + Encounter Model,
   LLM (flagged pages), Continuity + Duplicates + Encounter Type, Final + Member Decision + Chart Quality).
   Fifteen phase-1 rows. No column change.
 * Blank / junk in one pass (2026-12-06, migrations/2026-12-06.sql): pipeline_stage ('blank_junk', 1) is no
   longer phase 1 (label 'Blank/Junk pass 1 (removed 2026-12-06)'; the row is kept); ('blank_junk', 2) is
   'Blank/Junk (one pass)'. A run deletes the chart's earlier pass-1 blank_junk_classification rows.
   staging/blank_junk.json: passes_run [2], no pass_1 entries. No column change.
 * One OCR step (2026-12-06, migrations/2026-12-06.sql): pipeline_stage ocr_final1 seq 40 -> 25, before
   blank_junk pass 1. ocr_quality_results.quality_detail.routing: rows are the Azure rule's 0-4 (was the
   routing table's 1-12), plus gibberish_rate {tesseract, docling}, lines_match and why. The Docling JSON
   gains spacing_fixed (lines given Tesseract's spacing). Section headers are kept on both engines' JSON
   (no mirroring). No column change.
 * Rotation its own stage (2026-12-06, migrations/2026-12-06.sql): pipeline_stage gains ('rotation', 1, seq 5,
   'Rotation'), before ocr_quality (label now 'Quality + Page Kind'). Both write ocr_quality_results: rotation
   the turn / tilt / mirrored / rotation_applied columns, quality_detail.confidences (orientation, mirrored, tilt)
   and quality_detail.rotation ({method, osd_confidence, cv_rotation, tilt_applied, r1: the rotation LLM's
   candidates and answer}); the quality stage keeps them. quality_detail.raw_quality_score: the analyzer's
   score when a grade flip capped quality_score into the new band. No column change.
 * Member verification and chart quality at the end (2026-12-06, migrations/2026-12-06.sql): chart_list gains
   chart_quality NUMERIC(5,4) (readable pages / pages with a readability answer) and chart_quality_detail JSONB
   (every No with its rule and reason), written by imaging_final. imaging_final also rewrites
   member_verification_summary from the Final member values of Main pages (decision_reason may be
   'ambiguous_member_pages'); no column change there.
 * The one LLM stage (2026-12-06, no migration): ocr_quality_results.quality_detail gains the key
   readability_llm ({is_readable, cause, confidence, method, reason, review}); llm_method on the DOS / member /
   provider-signature rows also takes 'rejected', 'ambiguous' and 'dropped' (VARCHAR(20), unchanged).
 * page_usage (2026-12-06, migrations/2026-12-06.sql): one row per page that cost something in a run
   (Doc Intel read it, or an LLM call was made for it), under its run_usage row (run_usage_id): docintel_used /
   docintel_cost, llm_used + llm_<module>_used, llm_cases, llm_calls, llm_model, input / cached input / output /
   reasoning tokens, llm_cost, total_cost, currency. run_usage's totals are their sum. Prices move from .env
   (PRICE_*) to core-pipeline resources/canon/price_canon.json; Doc Intel $0.60 per 1,000 pages (client).
 * Progress Note sections (2026-12-05, migrations/2026-12-06.sql): page_continuity_results.pn_section
   ('note' | 'additional', NULL outside Progress Notes), is_note_end, note_end_reason, note_end_confidence
   (modules/continuity/pn_sections.py). Duplicates found after continuity (DUPLICATE_CHECK_AT=continuity,
   the default) are blank_junk_classification rows with pass_no 3 (no column change; the blank / junk
   passes and continuity delete a chart's pass-3 rows before they run).
 * LLM assist (2026-12-05, migrations/2026-12-06.sql): dos_extraction_results llm_dos_from / llm_dos_to /
   llm_confidence / llm_method / llm_detail and member_extraction_results llm_name / llm_dob /
   llm_confidence / llm_method / llm_detail and provider_signature_results llm_signature_present /
   llm_provider_name / llm_provider_credentials / llm_confidence / llm_method / llm_detail
   -- Extracted (LLM assist), written by the new stage
   llm_assist (pipeline_stage seq 85: after dos_extract, before continuity, which reads its answers); upsert_dos / upsert_member_extraction
   clear llm_method (stale). v_accuracy_page's extracted_name / extracted_dob / date_of_service_from /
   _to read the llm_* value when llm_method is set.
 * Member verification Split (2026-11-29, migrations/2026-11-29.sql): member_verification_summary.final_status
   and document_decision allow 'split' (wrong-member pages over the limit, all in the first / last 5 pages).
 * Readability v2 (2026-11-28, migrations/2026-11-28.sql): ocr_quality_results.readability_score /
   readability_confidence / readability_rule (R0-R5) / readability_review_required; imaging_final
   is_readable, readability_confidence, readability_rule moved / added at the end; page_ground_truth.is_readable
   (copied from is_visible).
 * is_readable (2026-11-28, migrations/2026-11-28.sql): ocr_quality_results.is_readable and
   imaging_final.is_readable (BOOLEAN) -- Readability (was Visibility), set by Final OCR 2's
   routing. NULL on older rows; review-ui shows is_visible (Visible / Not visible) for them.
 * qa_ground_truth (2026-11-25, migrations/2026-11-25.sql): new Part 1 table, one row per
   (chart_name, page_number) of the QA Ground Truth files loaded in review-ui's Manual Review
   (upserted, latest load wins): the Manual Review fields, labels JSONB (the row as uploaded),
   source_file, user_id. review-ui writes it and reads which charts have it (History).
 * confidence_calibration (2026-11-24, migrations/2026-11-24.sql): new Part 1 table, one row per
   calibrated feature (page_type, codability): knots JSONB, pages, user_id. review-ui writes and reads it.
 * page_continuity_results.decided_by (2026-11-23, migrations/2026-11-23.sql): the CHECK allows
   the ML continuity mode's 'model' and 'visual_continues'; the insert failed without them.
 * v_accuracy_page (2026-11-19, migrations/2026-11-19.sql): new last columns final_confidences
   (imaging_final.confidences) and measured_confidences (ocr_quality_results.quality_detail ->
   'confidences': orientation) for the Accuracy View's page / chart confidence.
 * chart_list.chart_cluster VARCHAR(100) (2026-11-15, migrations/2026-11-15.sql): the chart's
   segment from chart-clustering (--write-db); review-ui's History and Accuracy View filter on it.
 * v_accuracy_page (2026-11-13, migrations/2026-11-13.sql): new last column gt_is_duplicate
   (page_ground_truth.is_duplicate) for the Accuracy View's Duplicate accuracy.
 * v_accuracy_page (2026-11-12, migrations/2026-11-12.sql): new last column algo_is_visible
   (ocr_quality_results.is_visible) for the Accuracy View's Visibility Match %.
 * migrations/2026-11-07.sql (2026-11-09): no longer creates Part 2's proposal tables
   (chunk_results, rejection_results, invoice_matching_results, ground_truth_csv,
   model_registry, field_accuracy_log, model_accuracy_snapshots, manual_review, audit_log)
   or their two views: no running code uses them. schema.sql still defines them for a new
   database; a database that already ran the file keeps them, empty.
 * run_usage + v_run_usage_daily / v_run_usage_hourly (Part 1, 2026-11-07): monitoring, one
   row per chart run with time, stage seconds, Doc Intel pages and cost, LLM tokens and cost
   (migrations/2026-11-07.sql).
 * schema/ layout (2026-11-07): the dated changes_*.sql files and temp_changes_to_db.sql
   are now schema/migrations/<date>.sql, run in order by schema/migrate.sql (safe to
   re-run on any v1 database). clear_*.sql moved to schema/tools/. v1.sql no longer
   creates the unused pgcrypto extension. migrations/2026-11-07.sql also brings
   v_accuracy_page, the page_subtype stage label and users NOT NULL in line with v1.sql.
 * chart_list.tags (v1.sql, 2026-11-07): free-text tags on a chart (JSON array), set with
   utilities/tag_chart.py, for review-ui's Tag filter on History and Accuracy
   (migrations/2026-11-07.sql).
 * blank_junk_classification.junk_subtype (v1.sql, 2026-10-31): 'Cards' added to the
   CHECK, for ID / insurance cards found by the blank / junk rule R3C
   (migrations/2026-10-31.sql).
 * chart_review_entry (v1.sql, 2026-10-28): every chart-level review action, append-only
   -- Reviewed marked and cleared, member decision, encounters -- for the Review Log
   (migrations/2026-10-28.sql).
 * chart_review, idx_page_ground_truth_entry_user_id_entry_mode (v1.sql, 2026-10-28): a
   chart marked Reviewed freezes its ground truth; the per-user Review Log
   (migrations/2026-10-28.sql).
 * idx_blank_junk_classification_duplicate_of_page_id, idx_imaging_final_duplicate_of_page_id
   (v1.sql, 2026-10-28): page deletes no longer scan those tables (migrations/2026-10-27.sql).
 * chart_ground_truth (v1.sql, 2026-10-28): the reviewer's member Accept / Reject per chart
   (migrations/2026-10-27.sql).
 * member_extraction_results.other_names (v1.sql, 2026-10-27): the people a page names
   who are not the manifest member (migrations/2026-10-27.sql).
 * page_ground_truth.encounter_label (v1.sql, 2026-10-27): the page's encounter type as
   entered in review-ui; encounter_type keeps the client sheet's page type
   (migrations/2026-10-27.sql).
 * imaging_final.confidences / review_fields (v1.sql, 2026-10-25): every Final value's
   confidence on one scale and the values below the review line (migrations/2026-10-25.sql).
 * Production Mode from Postgres only (v1.sql, 2026-10-25): encounter_type_results gains
   encounter_seq / decided_by / reason / conflict / contenders (the encounter grouping),
   additional_page_details.extraction_fields (the Extraction tab),
   page_continuity_results.label (the continuity label as shown).
 * blank_junk_classification.duplicate_confidence (v1.sql, 2026-10-22): each page's
   highest duplicate similarity, appended to v_page_blank_junk_final
   (migrations/2026-10-22.sql).
 * encounter_review (v1.sql, 2026-10-21): a reviewer's encounters (page ranges with
   page type, encounter type, DOS) from review-ui's Encounter tab; not ground truth
   (migrations/2026-10-21.sql).
 * encounter_type_results (v1.sql, 2026-10-20): encounter_type allows 'not_applicable'
   (encounters that are not Progress Note / Discharge Summary; section 10).
 * page_continuity_results.confidence (v1.sql, 2026-10-20): the 0-1 confidence of each
   page's Break Before decision, beside score (migrations/2026-10-19.sql section 9).
 * page_continuity_results (v1.sql, 2026-10-20): decided_by gains the gap scorer's reasons;
   its scores go to <chart>/staging/continuity.json.
 * chart_deletion (v1.sql, 2026-10-20): charts an admin deleted in review-ui.
 * users moved to v1.sql (review-ui sign-in: username, password_hash, last_login_*,
   login_count; email optional), with user_login (every sign-in).
   page_ground_truth and page_ground_truth_entry gain user_id (who saved it).
   Existing databases: schema/migrations/2026-10-19.sql.
 * manifest_member_list (v1.sql) gains project_scope (2026-10-21; the client's "Project
   Scope", review-ui's Scope filter). Existing databases: schema/migrations/2026-10-21.sql
   (core-pipeline also adds it on the first manifest load).
 * additional_page_details (v1.sql) gains heading_candidates (2026-10-21): every heading
   row the key/value detector found, accepted or not, for review-ui's Production Mode.
 * manifest_member_list (v1.sql) gains client_id, project_id, source_name, rr_method,
   measure and service_note (TEXT): the client's chart metadata. Existing
   databases: schema/migrations/2026-10-19.sql (which also holds the 2026-10-18 changes).
 * provider_signature_results moved to v1.sql (2026-10-18): kv_extract writes it
   and imaging_final reads it, with provider_credentials, signers (every
   accepted signer) and provider_version. imaging_final gains
   provider_credentials, signers and provider_version. Existing databases:
   schema/migrations/2026-10-16.sql.
 * imaging_final.specialty (v1.sql): the page's own specialty from the page
   axes. Existing databases:
     ALTER TABLE imaging_final ADD COLUMN IF NOT EXISTS specialty VARCHAR(100);
 * dos_extraction_results.extraction_method also allows 'kv' (a date the
   key/value ranker supplied). In v1.sql since 2026-10-27; widened below for older databases.
 * pipeline_stage gains kv_extract (seq 56), after section_headers.
 * provider_signature_results follows the electronic-signature extractor
   (key, region, scale, sentence, ner text, provider name, signature date
   converted from the printed form to a DATE, confidence, source).
 * additional_page_details (printed page number + section_headers JSON)
   moved to v1.sql: the key/value stage writes it.
 * page_continuity_results (v1.sql) and the continuity stage (seq 87): each
   page's document, and the Final page type / DOS carried from the
   document's first page. Replaces the DOS progress-note span and the
   page-type span; nothing existing changes shape.
 * imaging_final (v1.sql) and the imaging_final stage (seq 100): the Final
   value of every reviewer field, one row per page. A duplicate page copies
   the page it duplicates: source 'duplicate' + duplicate_of_page_id.
 * page_continuity_results.in_progress_note: the document opens like a
   progress note and ends signed; imaging_final makes each page Progress
   Note with its own type as the sub-type (source 'progress_note').
 * page_list.use_corrected + image_path (workspace image source).
 * page_classification lives in v1.sql (page_subtype writes it).
 * encounter_type_results + page_sequencing_results live in v1.sql.
 * member_verification_summary.final_status also allows 'skipped'
   (all-blank/junk charts). Defined in v1.sql.
 * v_accuracy_page (v1.sql) appends orientation_angle, rotation_known and
   the Final page type / sub-type / category / DOS from imaging_final, so
   the accuracy view can score Orientation and Final ahead of Extracted.
 * ocr_quality_results.orientation_angle holds the text's orientation as
   scanned (degrees clockwise), not the correction applied.
 * ocr_quality_results gains document_type, handwritten_probability,
   is_visible, handwritten_area_pct and review_required (page-tag
   model). Defined in v1.sql, with the ALTER for an existing database.
 * v_accuracy_page (v1.sql) appends gt_provider_credentials. Review UI saves
   Provider Credentials to page_ground_truth.provider_credentials and
   Provider Signature (Yes / No) to provider_signature; older rows with
   credentials in provider_signature are read as both.
 * page_classification (v1.sql) gains axes JSONB: the v24 page axes
   (L1/L2/L3, specialty, codeability, who decided each, the model's raw
   answer). page_type / page_subtype now hold the v24 names built from them.
   ALTER TABLE page_classification ADD COLUMN IF NOT EXISTS axes JSONB;

WHAT CHANGED IN v8 (applies to both files)
---------------------------------------------------------------------
 * schema/migrations/ and the duplicate v6 copy deleted. The schema is
   these two files; a pre-v8 database is recreated, not upgraded.
 * Column names normalised to the conventions above:
     chart_list.blob_container_name        -> blob_container
     chart_list.path                       -> blob_path
     ocr_quality_results.confidence        -> hw_confidence
     ocr_quality_results.quality_tag       -> hw_method (it held the
                                              classifier's method, not a
                                              quality grade)
     page_classification.confidence_score  -> confidence
     invoice_matching_results.similarity_score -> confidence
     chunk_results.chunk_index             -> seq
     page_sequencing_results.sequence_no   -> seq
     member_verification_summary.matched_member_id -> matched_member_list_id
     member_verification_summary.decided_at        -> created_at/updated_at
     rejection_results.reviewed_by         -> user_id
     ground_truth_csv.imported_by/_at      -> user_id/created_at
     field_accuracy_log.compared_at        -> created_at
     model_accuracy_snapshots.evaluated_at -> created_at
     manual_review.review_id               -> user_id
     pipeline_jobs.attempt_number          -> attempt
     manifest_member_list.source_blob_path -> source_path (it also holds
                                              local paths, not just blob)
 * created_at + updated_at + trigger on every table.
 * dos_extraction_dates MERGED into dos_extraction_results as the
   multi-valued `dates` JSONB column. One row per page.
 * ocr_quality_results gained quality_tag / quality_score (a documented
   placeholder) and hw_method / hw_confidence (the real classifier output).
 * member_extraction_results.page_name dropped; join page_list.
 * v_chart_status_legacy dropped — no v6 consumer remains.
```
