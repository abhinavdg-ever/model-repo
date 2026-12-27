-- 2026-12-27 (user): the Part 2 proposal tables and views are removed. Nothing ever read or wrote them; invoices,
-- rejection and review come from page classification, member verification and the review-ui tables, and the audit
-- trail is user_login, chart_deletion and the ground-truth / review entries. Re-runnable.
BEGIN;

DROP VIEW IF EXISTS consolidated_chart_results;
DROP VIEW IF EXISTS model_accuracy_latest;
DROP VIEW IF EXISTS pipeline_stage_performance;

DROP TABLE IF EXISTS audit_log;
DROP TABLE IF EXISTS manual_review;
DROP TABLE IF EXISTS model_accuracy_snapshots;
DROP TABLE IF EXISTS field_accuracy_log;
DROP TABLE IF EXISTS model_registry;
DROP TABLE IF EXISTS ground_truth_csv;
DROP TABLE IF EXISTS invoice_matching_results;
DROP TABLE IF EXISTS rejection_results;
DROP TABLE IF EXISTS chunk_results;

DELETE FROM page_stage_status WHERE stage_name = 'rejection_logic';
DELETE FROM pipeline_stage WHERE stage_name = 'rejection_logic';

COMMIT;
