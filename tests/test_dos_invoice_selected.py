"""2026-12-03 (user): a page tagged Invoice takes Key/Value Extract's selected date at any model
score. Made-up values."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))
pytest.importorskip("psycopg", reason="the DOS stage imports the db layer")
from modules.dos.stage import invoice_dates  # noqa: E402


def test_invoice_takes_the_selected_date():
    kv = {"9.png": [
        {"iso": "2026-05-31", "iso_to": "", "raw": "05/31/2026", "keyword": "Date", "selected": False, "kv_confidence": 0.2},
        {"iso": "2026-05-01", "iso_to": "", "raw": "05/01/2026", "keyword": "Date", "selected": True, "kv_confidence": 0.2},
    ]}
    hits = [{"page_name": "8.png", "dos_from_iso": "2026-01-01"}, {"page_name": "9.png", "dos_from_iso": ""}]
    out = {h["page_name"]: h for h in invoice_dates(hits, kv, {"9.png"})}
    assert out["8.png"]["dos_from_iso"] == "2026-01-01"            # not an invoice: untouched
    assert out["9.png"]["dos_from_iso"] == out["9.png"]["dos_to_iso"] == "2026-05-01"
    assert out["9.png"]["confidence"] == 0.2 and out["9.png"]["page_source"] == "kv"


def test_invoice_without_a_selected_date_keeps_the_rules():
    hits = [{"page_name": "9.png", "dos_from_iso": "2026-02-02"}]
    out = invoice_dates(hits, {"9.png": [{"iso": "2026-05-01", "selected": False}]}, {"9.png"})
    assert out == hits


def test_kv_date_confidence_is_the_model_score_alone():
    """2026-12-04 (user): a Key/Value Extract date's confidence is its model score, not rule x model;
    a rules-only row keeps the rules' 0.60."""
    from modules.dos.stage import _kv_items

    rows = [{"value": "05/01/2026", "score": 0.5, "model_score": 0.8, "accepted": True, "selected": True},
            {"value": "06/01/2026", "score": 0.9, "accepted": True}]
    items = {it["iso"]: it for it in _kv_items(rows)}
    assert items["2026-05-01"]["kv_confidence"] == 0.8
    assert items["2026-06-01"]["kv_confidence"] == 0.6


def test_kv_date_confidence_is_at_least_30_percent():
    from modules.dos.stage import _kv_items

    (item,) = _kv_items([{"value": "04/15/2026", "score": 0.9, "model_score": 0.017, "accepted": True}])
    assert item["kv_confidence"] == 0.3
