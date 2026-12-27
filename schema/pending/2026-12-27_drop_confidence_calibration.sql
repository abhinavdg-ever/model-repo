-- 2026-12-27 (user): confidence calibration removed. review-ui no longer reads or writes the Page Type /
-- Codability curves; High / Medium / Low come from the fixed cut-offs on the stored confidence.
-- Re-runnable.
DROP TABLE IF EXISTS confidence_calibration;
