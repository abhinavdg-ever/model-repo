"""2026-12-16 (user: "In Blank junk LLM - only send for following: 1) Visual page marked Junk. 2) Card keywords
not decided as junk 3) Short pages marked junk for continuation. Short pages not marked junk dont do.")."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.blank_junk import llm_cases as lc  # noqa: E402


def row(flag="not_blank_junk", subtype=None, confidence=0.9, **votes):
    return {"flag": flag, "subtype": subtype, "confidence": confidence, "reason": "r", "votes": votes}


def detect(r, prev=None):
    return lc.detect(r, text="Some page text here", layout=None, previous_row=prev, previous_layout=None,
                     next_row=None, headers=())


def test_a_visual_page_marked_junk_goes():
    assert detect(row("junk", "Others", stats={"visual": True})).task == "bj_low_confidence"
    assert detect(row("junk", "Cards", stats={"visual": True}, card={"type": "insurance"})).task == "bj_card"
    assert detect(row("not_blank_junk", stats={"visual": True})) is None


def test_card_words_not_junked_go():
    assert detect(row("not_blank_junk", card={"type": "insurance"})).task == "bj_card"
    assert detect(row("junk", "Cards", card={"type": "insurance"})) is None  # decided as junk


def test_a_short_page_junked_for_continuation_goes():
    for rule in lc.CONTINUATION_RULES:
        assert detect(row("junk", "Cover Page", is_short=True, short_rule=rule)).task == "bj_spill_over", rule
    assert detect(row("junk", "Continuation", is_short=True, short_rule="S20")).task == "bj_spill_over"


def test_nothing_else_goes():
    assert detect(row("not_blank_junk", is_short=True, short_rule="S7", p_junk=0.5, confidence=0.3)) is None
    assert detect(row("junk", "Letter/Fax", is_short=True, short_rule="S10")) is None
    assert detect(row("junk", "Others", confidence=0.3, p_junk=0.2)) is None  # long, low confidence
    assert detect(row("blank", stats={"visual": True})) is None
    assert detect(row("not_blank_junk", confidence=0.2, p_junk=0.9)) is None


def test_a_page_over_half_handwritten_never_goes():
    assert detect(row("junk", "Others", stats={"visual": True, "handwritten_area_pct": 60.0})) is None
