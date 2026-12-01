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


def test_non_visit_dos_matches_its_own_date_or_the_placeholder():
    """2026-12-01 (user): "<date> (P: 2222-02-22)" -- either value matches; "Not Found (P: ...)" the placeholder."""
    from app.services.excel_compare.database_system import _final_date
    from app.services.excel_compare.field_comparator import _values_match, normalize_field_value

    shown = _final_date("2222-02-22", "2026-08-05")
    assert shown == "2026-08-05 (P: 2222-02-22)"
    assert _final_date("2222-02-22", "") == "Not Found (P: 2222-02-22)"

    def match(gt, system):
        return _values_match("DOS From", gt, system, normalize_field_value("DOS From", gt),
                             normalize_field_value("DOS From", system))

    assert match("2026-08-05", shown) and match("2222-02-22", shown)
    assert not match("2026-05-08", shown)
    assert match("2222-02-22", "Not Found (P: 2222-02-22)")
