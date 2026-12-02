"""2026-12-02 (user): a weak footer / header date the rules accepted at 0.8+ counts even when
the model scored it under weak_min_score; its confidence stays low."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.dos.dos_logic import kv_page_date  # noqa: E402


def _row(region="footer", rule=0.8, model=0.0409, accepted=True):
    return {"iso": "2025-02-14", "iso_to": "", "raw": "2-14-25", "sentence": "Date: 2-14-25", "tier": "weak",
            "keyword": "Date", "confidence": model, "model_scored": True, "rule_score": rule,
            "kv_confidence": model, "selected": True, "rule_accepted": accepted, "region": region}


def test_footer_date_rules_accepted_counts_with_low_confidence():
    found = kv_page_date([_row()], "other")
    assert found is not None and found.dos_from == "2025-02-14"
    assert found.confidence < 0.5


def test_body_date_or_weak_rule_still_dropped():
    assert kv_page_date([_row(region="body")], "other") is None
    assert kv_page_date([_row(rule=0.5)], "other") is None
    assert kv_page_date([_row(accepted=False)], "other") is None


def test_well_scored_weak_date_beats_the_edge_one():
    good = {**_row(region="body", model=0.9), "iso": "2025-03-01", "raw": "3-1-25"}
    assert kv_page_date([_row(), good], "other").dos_from == "2025-03-01"
