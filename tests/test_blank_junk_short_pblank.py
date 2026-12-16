"""2026-12-16 (user: "pblank = 100% not taken care of"): a short page the model calls blank (p(blank) over
low_content.model_blank_above) is Blank (over 99.5%), a provider's name on it notwithstanding; a signed page is not. Made up."""
from __future__ import annotations

import modules.blank_junk.stage as stage
from modules.blank_junk import method


def _verdict(p_blank: float, signed: set[int]):
    texts = {19: "Clinic\nProgress Note\nHistory and exam today in detail", 20: "Placeholder Jane\nDr Placeholder MD",
             21: "Clinic\nProgress Note\nAssessment and plan today in detail"}
    inputs = {i: method.PageInputs(text="", pass_no=2) for i in texts}
    inputs[19].content_bottom = inputs[21].content_bottom = 0.9
    inputs[20].content_bottom, inputs[20].body_ink = 0.2, False
    inputs[20].bert = {"p_keep": 0.0, "p_junk": 1.0 - p_blank, "p_blank": p_blank}
    return stage.short_verdict(20, texts=texts, inputs=inputs, around={20: (19, 21)}, headers={},
                               signed=signed, repeated=False, words=None, engine_texts={})


def test_model_blank_decides_a_short_page():
    out = _verdict(1.0, set())
    assert out["rule"] == "RB" and out["code"] == stage.CODE_BLANK, out


def test_not_when_signed_or_unsure():
    assert _verdict(1.0, {20})["rule"] != "RB"
    assert _verdict(0.5, set())["rule"] != "RB"
    assert _verdict(0.99, set())["rule"] != "RB"  # over 98% but not 99.5%: the short page's own rules


def test_a_long_page_is_blank_over_99_5_only_unsigned():
    for signed, blank in ((False, True), (True, False)):
        inputs = method.PageInputs(text="Clinic\n" + "Some line of text here\n" * 30, pass_no=2, signed=signed)
        inputs.bert = {"p_keep": 0.0, "p_junk": 0.0, "p_blank": 1.0}
        assert (method.decide(inputs).code == stage.CODE_BLANK) is blank, signed
