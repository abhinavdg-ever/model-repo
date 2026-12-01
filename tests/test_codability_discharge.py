"""Codability matching (2026-11-30, user): pipeline Codable vs ground truth Codable, pipeline Discharge
vs ground truth Codable, pipeline Non-Codable vs ground truth Non-Codable match; anything else is a
mismatch (a ground-truth Discharge too). Was (2026-11-28): Discharge read as Codable on both sides."""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "review-ui" / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.services.excel_compare.field_comparator import codable_match  # noqa: E402


def test_pipeline_discharge_matches_only_a_codable_ground_truth():
    assert codable_match("Codable", "Discharge")
    assert not codable_match("Non-Codable", "Discharge")
    assert not codable_match("Discharge", "Codable") and not codable_match("Discharge", "Discharge")


def test_frontend_rule_is_in_place():
    src = (Path(__file__).resolve().parents[1] / "review-ui" / "frontend" / "src" / "accuracy.ts").read_text(encoding="utf-8")
    assert '(gtCodable === "codable" && (side === "codable" || side === "discharge"))' in src
    assert '(gtCodable === "non_codable" && side === "non_codable")' in src


def test_non_visit_dos_is_the_page_date_or_not_found():
    """2026-12-01 (user): no 2222-02-22 -- the page's own date or Not Found; a ground truth of
    2222-02-22 (entered before) matches either."""
    from app.services.excel_compare.database_system import _final_date
    from app.services.excel_compare.field_comparator import compare_fields

    assert _final_date("2222-02-22", "2026-08-05") == "2026-08-05"
    assert _final_date("2222-02-22", "") == ""
    assert compare_fields({"DOS From": "2222-02-22"}, {"DOS From": "2026-08-05"}, ["DOS From"])["DOS From"]["match"]
    assert compare_fields({"DOS From": "2222-02-22"}, {"DOS From": "Not Found"}, ["DOS From"])["DOS From"]["match"]
    assert not compare_fields({"DOS From": "2026-05-08"}, {"DOS From": "2026-08-05"}, ["DOS From"])["DOS From"]["match"]


def test_page_confidence_penalty_and_not_found():
    """2026-12-01 (user): 5 points off for each feature below 75%; a DOS not found reads 90%."""
    from app.services.chart_confidence import page_level

    level, score, _ = page_level({"page_type": 0.9, "codability": 0.7, "blank_junk": 0.99, "orientation": 0.6,
                                  "member_name": 0.9, "member_dob": 0.9, "provider": 0.99}, False)
    # dos missing -> 0.90; average of 0.9, 0.9, 0.99, 0.9, 0.7, 0.99, 0.6 less 2 x 5 points.
    assert score == round((0.9 + 0.9 + 0.99 + 0.9 + 0.7 + 0.99 + 0.6) / 7 - 0.10, 4)
