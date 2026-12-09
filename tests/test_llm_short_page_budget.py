"""Every blank / junk page goes to the LLM over and above the limit (2026-12-08, user; was short pages only),
and so does every readability page (2026-12-09, user)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist import stage  # noqa: E402

ON = {m: True for m in stage.MODULES}


def test_blank_junk_pages_go_over_the_limit():
    flagged = {
        1: {"blank_junk": [{"code": "B1", "confidence": 0.5, "short": True}]},
        2: {"blank_junk": [{"code": "B1", "confidence": 0.5, "short": True}]},
        3: {"dos": [{"code": "D1", "confidence": 0.6}]},
        4: {"dos": [{"code": "D1", "confidence": 0.7}]},
        5: {"blank_junk": [{"code": "B2", "confidence": 0.4, "short": False}]},
    }
    chosen = stage.plan(flagged, ON, total_pages=4, budget_pct=25)  # limit 1
    assert chosen["budget"] == 1
    assert set(chosen["send"]) == {1, 2, 5, 3}  # every blank / junk page + the worst other page
    assert set(chosen["over_budget"]) == {4}


def test_short_page_with_blank_junk_off_waits():
    flagged = {1: {"blank_junk": [{"code": "B1", "confidence": 0.5, "short": True}]}}
    chosen = stage.plan(flagged, {**ON, "blank_junk": False}, total_pages=4, budget_pct=25)
    assert chosen["send"] == {} and 1 in chosen["off"]


def test_readability_pages_go_over_the_limit():
    flagged = {
        1: {"readability": [{"code": "Q1", "confidence": 0.4}]},
        2: {"dos": [{"code": "D1", "confidence": 0.6}]},
        3: {"dos": [{"code": "D1", "confidence": 0.7}]},
    }
    chosen = stage.plan(flagged, ON, total_pages=4, budget_pct=25)  # limit 1
    assert set(chosen["send"]) == {1, 2} and set(chosen["over_budget"]) == {3}


def test_very_low_confidence_pages_go_over_the_limit():
    flagged = {
        1: {"dos": [{"code": "D1", "confidence": 0.3}]},
        2: {"dos": [{"code": "D1", "confidence": 0.5}]},
        3: {"dos": [{"code": "D2", "confidence": 0.55}]},
        4: {"dos": [{"code": "D2", "confidence": 0.6}]},
        5: {"member": [{"code": "M1", "confidence": 0.2}]},
    }
    chosen = stage.plan(flagged, ON, total_pages=4, budget_pct=25)  # limit 1
    # 2026-12-09 (user): a page type / DOS / member / provider flag at or under 50% always goes; the
    # limit takes the worst of the rest
    assert set(chosen["send"]) == {1, 2, 5, 3} and set(chosen["over_budget"]) == {4}
