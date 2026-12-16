"""2026-12-17 (user): a page both sides call a Duplicate (Yes) is not scored -- every field matches."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))

from app.services.excel_compare.field_comparator import compare_fields, mutual_duplicate  # noqa: E402


def _row(**values):
    return pd.Series(values)


def test_duplicate_on_both_sides_matches_every_field():
    gt = _row(**{"Duplicate": "Yes", "Page Type": "Progress Note", "Member Name": "Yes"})
    algo = _row(**{"Duplicate": "Yes (to page 3)", "Page Type": "Lab Report", "Member Name": ""})
    assert mutual_duplicate(gt, algo)
    results = compare_fields(gt, algo, ["Page Type", "Member Name"])
    assert all(r["match"] for r in results.values())


def test_duplicate_on_one_side_is_compared():
    gt = _row(**{"Duplicate": "No", "Page Type": "Progress Note"})
    algo = _row(**{"Duplicate": "Yes", "Page Type": "Lab Report"})
    assert not mutual_duplicate(gt, algo)
    assert not compare_fields(gt, algo, ["Page Type"])["Page Type"]["match"]
