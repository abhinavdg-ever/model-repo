"""2026-12-02 (user): a weak date KV Extract accepted and selected, rules score 0.8+, counts at
any model score (under weak_min_score too); its confidence stays low."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.dos.dos_logic import kv_page_date  # noqa: E402


def _row(region="footer", rule=0.8, model=0.0409, selected=True):
    return {"iso": "2025-02-14", "iso_to": "", "raw": "2-14-25", "sentence": "Date: 2-14-25", "tier": "weak",
            "keyword": "Date", "confidence": model, "model_scored": True, "rule_score": rule,
            "kv_confidence": model, "selected": selected, "region": region}


def test_footer_date_rules_accepted_counts_with_low_confidence():
    found = kv_page_date([_row()], "other")
    assert found is not None and found.dos_from == "2025-02-14"
    assert found.confidence <= 0.3 and found.reported <= 0.3


def test_any_region_counts():
    assert kv_page_date([_row(region="body", model=0.001)], "other").dos_from == "2025-02-14"


def test_low_rule_score_or_not_selected_still_dropped():
    assert kv_page_date([_row(rule=0.5)], "other") is None
    assert kv_page_date([_row(selected=False)], "other") is None


def test_well_scored_weak_date_beats_the_edge_one():
    good = {**_row(region="body", model=0.9), "iso": "2025-03-01", "raw": "3-1-25"}
    assert kv_page_date([_row(), good], "other").dos_from == "2025-03-01"
