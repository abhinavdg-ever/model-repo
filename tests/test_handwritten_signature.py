"""Handwritten signatures (2026-12-05, ported from the standalone Extraction tool)."""
from __future__ import annotations

import pandas as pd

from modules.extraction.electronic_signature import handwritten as hw
from modules.extraction.util.geometry import Box, Word


def test_a_page_the_version_left_unsigned_takes_the_handwritten_signer():
    log = pd.DataFrame([
        {"record_id": "r", "file_name": "1.png", "page_number": 1, "field": "electronic_signature",
         "rule_source": "handwritten", "rule_selected": "1", "model_selected": "0", "model_accepted": "0"},
        {"record_id": "r", "file_name": "2.png", "page_number": 2, "field": "electronic_signature",
         "rule_source": "handwritten", "rule_selected": "1", "model_selected": "1", "model_accepted": "1"},
        {"record_id": "r", "file_name": "2.png", "page_number": 2, "field": "electronic_signature",
         "rule_source": "ner", "rule_selected": "0", "model_selected": "1", "model_accepted": "1"},
    ])
    out = hw.fill_after_model(log)
    # Page 1: no pick by the version -> the handwritten signer. Page 2: the version's printed pick
    # stands, and it never selects a handwritten row itself.
    assert list(out["model_selected"]) == ["1", "0", "1"]


def test_signatures_are_looked_for_only_where_the_text_ends():
    words = [Word(index=i, content="text", box=Box(100, 100 + 40 * i, 300, 120 + 40 * i)) for i in range(20)]
    region = hw.text_end(words, 1000, 1400)
    assert region is not None and region.top > 400 and region.bottom > 880


def test_without_the_detector_nothing_changes(monkeypatch):
    monkeypatch.setattr(hw, "available", lambda: False)

    class Result:
        words = [Word(index=0, content="x", box=Box(0, 0, 1, 1))]
        rows: dict = {}

    result = Result()
    hw.add_handwritten("r", result)
    assert result.rows == {}
