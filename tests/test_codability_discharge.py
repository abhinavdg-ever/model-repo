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
