"""2026-12-31 (user; Blank Junk target logic V3 / V6): a visual page under 20 words with picture content (a tracing,
measurements, a test report title) is Main and not asked; any other kept visual page is Main and asked
bj.visual_unsure. B16 (bj.placeholder) is Skip: never sent."""
from __future__ import annotations

from modules.blank_junk import llm_cases, method


def _decide(text):
    return method.decide(method.PageInputs(text=text, pass_no=2, document_type="visual",
                                           bert={"p_keep": 0.6, "p_junk": 0.4, "p_blank": 0.0}))


def test_picture_content_is_v3_main():
    for text in ("ECG 25 mm/s 10 mm/mV lead II", "Abdominal ultrasound", "LV 4.2 cm RV 2.9 cm"):
        v = _decide(text)
        assert (v.code, v.rule) == (method.CODE_MAIN, "V3"), (text, v.reason)


def test_anything_else_is_v6_main():
    v = _decide("scanned picture label")
    assert (v.code, v.rule) == (method.CODE_MAIN, "V6")
    assert method.visual_picture_content("LV 4.2 cm") is None  # one measurement is not enough


def _row(rule, confidence=0.9):
    return {"flag": "not_blank_junk", "subtype": None, "confidence": confidence, "reason": "",
            "votes": {"rule": rule, "stats": {"document_type": "visual", "visual": True}}}


def _case(rule, confidence=0.9):
    return llm_cases.detect(_row(rule, confidence), text="some words here", layout=None, previous_row=None,
                            previous_layout=None, next_row=None, headers=())


def test_v6_is_asked_and_v3_is_not():
    assert _case("V6").task == "bj_visual_unsure"
    got = _case("V3", confidence=0.3)
    assert got is None or got.task != "bj_visual_unsure"


def test_placeholder_case_is_not_sent():
    assert not llm_cases._sendable(llm_cases.Case("bj_placeholder", ("this",)))
    assert llm_cases._sendable(llm_cases.Case("bj_short_kept", ("this",)))
