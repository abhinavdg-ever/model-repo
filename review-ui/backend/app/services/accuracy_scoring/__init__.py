"""review-ui's accuracy scoring on the backend: a Python port of frontend/src/accuracy.ts scoreChart
(and what it reads: groundTruth.ts, memberMatch.ts, sequencing.ts, finalView.ts, confidenceLevel.ts).

Kept to the TypeScript's exact output (tests/test_accuracy_scoring_parity.py): change a rule in both.
"""
from .score import MODES, page_values, report_input, score_chart

__all__ = ["MODES", "page_values", "report_input", "score_chart"]
