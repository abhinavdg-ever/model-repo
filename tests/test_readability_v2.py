"""Readability bands (2026-12-06, user; Overview stage 5; replace R1-R6 of 2026-11-29): Sure No,
Yes at the top, Yes by margin, Q1 for the LLM, Not Applicable for a Blank page. Made-up text only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "core-pipeline"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from modules.ocr import readability as r  # noqa: E402

GOOD = ("Patient seen today for follow up of hypertension and diabetes. Blood pressure is well controlled "
        "on current medications. Continue metformin and lisinopril. Return to clinic in three months for labs.")
NOISE = " ".join(["Xqr", "llIl", "wmrnp", "tbqz", "rnnm", "qkkz", "Hhhx", "zzpt", "vvwq", "bcdfg"] * 3)


def prof(**kw):
    base = dict(texts={"docling": GOOD, "tesseract": GOOD}, azure_raw=None, is_visible=True, visibility_conf=0.95,
                final_quality="high", match_rate=0.9, handwritten_pct=0.0)
    base.update(kw)
    return r.profile(**base)


def decide(**measures):
    """The bands on a bare profile: match, gibberish, tokens, p_not_visible, sharpness, contrast, ink."""
    p = {"ocr_agreement": measures.get("match"), "gibberish_rate": measures.get("gib"),
         "tokens": measures.get("tokens", 40), "p_not_visible": measures.get("pnv"),
         "sharpness": measures.get("sharp"), "contrast": measures.get("contrast"), "ink_pct": measures.get("ink")}
    return r.decide_v2(p)


def test_r0_blank_is_not_applicable():
    out = r.decide_v2(prof(), blank=True, blank_confidence=1.0)
    assert out["is_readable"] is None and out["rule"] == "R0" and out["confidence"] == 1.0


def test_the_profile_carries_the_best_engines_gibberish_rate():
    p = prof(texts={"azuredocintel": GOOD, "docling": GOOD, "tesseract": NOISE})
    assert p["best_engine"] == "azuredocintel" and p["gibberish_rate"] == 0.0 and p["tokens"] >= 20
    assert prof(texts={"docling": "a few words"})["gibberish_rate"] is None


def test_sure_no_bands():
    for out, rule in ((decide(match=0.20, gib=0.10), "R1"), (decide(match=0.70, gib=0.65), "R4"),
                      (decide(match=None, gib=None, tokens=5, pnv=0.95), "R3"),
                      (decide(match=None, gib=None, tokens=5, sharp=12, contrast=80, ink=2.0), "R5")):
        assert (out["is_readable"], out["rule"], out["band"], out["review"]) == (False, rule, "sure_no", True)
        assert 0.90 <= out["confidence"] <= 0.99
    assert decide(match=0.0, gib=0.1)["confidence"] == 0.99  # the furthest past the cut: at most 0.99


def test_tesseract_gibberish_alone_never_decides():
    out = r.decide_v2(prof(texts={"azuredocintel": GOOD, "docling": GOOD, "tesseract": NOISE}))
    assert out["is_readable"] is True


def test_a_borderline_number_is_never_no():
    assert decide(match=0.26, gib=0.59)["is_readable"] is True
    assert decide(match=None, gib=None, tokens=5, pnv=0.89)["is_readable"] is True
    assert decide(match=None, gib=None, tokens=5, sharp=12, contrast=80, ink=0)["is_readable"] is True  # no ink


def test_yes_at_the_top_and_by_margin():
    top = decide(match=0.95, gib=0.05)
    assert (top["rule"], top["review"]) == ("R2", False) and 0.90 <= top["confidence"] <= 0.99
    good = decide(match=0.78, gib=0.16)
    weak = decide(match=0.30, gib=0.55)
    assert good["rule"] == weak["rule"] == "R6" and 0.70 < good["confidence"] < 0.90
    assert weak["confidence"] < 0.70 and weak["review"]
    nothing = decide(match=None, gib=None, tokens=3)
    assert (nothing["is_readable"], nothing["rule"], nothing["confidence"], nothing["review"]) == (True, "R6", 0.5, True)


def test_q1_flags_the_very_bad_unsure_pages_only(monkeypatch):
    from common import llm_flags

    monkeypatch.setattr(llm_flags, "canon", lambda: {"flags": {}})
    bad = {"ocr_agreement": 0.40, "gibberish_rate": 0.45, "tokens": 40}
    assert r.llm_flag(bad, r.decide_v2(bad))["code"] == "Q1"
    sure = {"ocr_agreement": 0.20, "gibberish_rate": 0.45, "tokens": 40}
    assert r.llm_flag(sure, r.decide_v2(sure)) is None  # a Sure No is sure
    # 2026-12-10 (user: "25-50% any also send"): any gibberish in the 25-50% match band, a Sure No too.
    assert r.llm_flag({"ocr_agreement": 0.40, "gibberish_rate": 0.10, "tokens": 40}, {"rule": "R6"})["code"] == "Q1"
    noisy = {"ocr_agreement": 0.40, "gibberish_rate": 0.80, "tokens": 40}
    assert r.llm_flag(noisy, r.decide_v2(noisy))["code"] == "Q1"
    assert r.llm_flag({"ocr_agreement": 0.60, "gibberish_rate": 0.10, "tokens": 40}, {"rule": "R6"}) is None


def test_azure_word_confidence_and_agreement_pair():
    raw = json.dumps({"content": GOOD, "pagesMeta": [{"words": [{"content": "a", "confidence": 0.9},
                                                                {"content": "b", "confidence": 0.7}]}]})
    p = prof(texts={"azuredocintel": GOOD, "docling": GOOD, "tesseract": NOISE}, azure_raw=raw)
    assert p["best_engine"] == "azuredocintel" and p["azure_word_conf"] == 0.8
    assert p["agreement_pair"].startswith("all engines") and p["ocr_agreement"] < 1.0
