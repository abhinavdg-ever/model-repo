-- 2026-11-29: member verification follows the client's workbook. A chart over the wrong-member
-- limit whose other-member pages all sit in its first or last 5 pages is 'split' (the order goes to
-- the splitting queue): member_verification_summary.final_status and document_decision allow it.
-- Re-runnable.

ALTER TABLE member_verification_summary DROP CONSTRAINT IF EXISTS member_verification_summary_final_status_check;
ALTER TABLE member_verification_summary ADD CONSTRAINT member_verification_summary_final_status_check
    CHECK (final_status IN ('verified','failed','needs_review','skipped','split'));

ALTER TABLE member_verification_summary DROP CONSTRAINT IF EXISTS member_verification_summary_document_decision_check;
ALTER TABLE member_verification_summary ADD CONSTRAINT member_verification_summary_document_decision_check
    CHECK (document_decision IS NULL OR document_decision IN ('accept','reject','split'));
