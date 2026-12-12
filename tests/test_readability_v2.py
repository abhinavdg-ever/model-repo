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
    for out, rule in ((decide(match=0.15, gib=0.10), "R1"), (decide(match=0.70, gib=0.65), "R4"),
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


def test_the_readability_llm_takes_20_to_50_percent_and_broken_edges(monkeypatch):
    # 2026-12-12 (user; overhaul doc stage 2): asked in the OCR stage, no budget.
    from common import llm_flags
    from modules.ocr import readability_llm as rl

    monkeypatch.setattr(llm_flags, "canon", lambda: {"flags": {}})
    bad = {"ocr_agreement": 0.40, "gibberish_rate": 0.45, "tokens": 40}
    assert rl.needs_llm(bad, r.decide_v2(bad))["code"] == "Q1"
    low = {"ocr_agreement": 0.22, "gibberish_rate": 0.10, "tokens": 40}
    assert rl.needs_llm(low, r.decide_v2(low))["code"] == "Q1"  # 20-25%: was Sure No, now asked
    sure = {"ocr_agreement": 0.15, "gibberish_rate": 0.45, "tokens": 40}
    assert r.decide_v2(sure)["rule"] == "R1" and rl.needs_llm(sure, r.decide_v2(sure)) is None  # under 20%: sure
    noisy = {"ocr_agreement": 0.40, "gibberish_rate": 0.80, "tokens": 40}
    assert rl.needs_llm(noisy, r.decide_v2(noisy))["code"] == "Q1"
    good = {"ocr_agreement": 0.90, "gibberish_rate": 0.05, "tokens": 40}
    assert rl.needs_llm(good, {"rule": "R2"}) is None
    # 2026-12-12 (user: never a rule that sends every page): a broken edge on a well-read page is not
    # asked; only under 70% match; a weak side cut never counts.
    assert rl.needs_llm(good, {"rule": "R2"}, {"top": "missing", "bottom": "match"}) is None
    fair = {"ocr_agreement": 0.60, "gibberish_rate": 0.05, "tokens": 40}
    edge = rl.needs_llm(fair, {"rule": "R2"}, {"top": "missing", "bottom": "match"})
    assert edge["code"] == "Q1" and "first line" in edge["edge"]
    assert rl.needs_llm({**fair, "edge_cut": {"strength": "weak", "side": "right"}}, {"rule": "R2"}) is None
    assert rl.needs_llm(good, {"rule": "R0"}, {"top": "missing"}) is None  # blank: never


def test_the_readability_llm_answer_is_capped_at_90():
    from modules.ocr import readability_llm as rl

    yes = rl.checked({"readable": True, "unreadable_part": "none", "cut_at_edge": False, "confidence": 0.99})
    assert (yes["is_readable"], yes["confidence"], yes["method"], yes["review"]) == (True, 0.9, "llm", False)
    no = rl.checked({"readable": False, "unreadable_part": "bottom", "confidence": 0.7})
    assert (no["is_readable"], no["cause"], no["confidence"], no["review"]) == (False, "bottom", 0.7, True)
    cut = rl.checked({"readable": True, "cut_at_edge": True, "cut_matters": True, "confidence": 0.8})
    assert cut["review"] is True and cut["is_readable"] is True
    assert rl.checked({"readable": "yes"}) is None


def test_azure_word_confidence_and_agreement_pair():
    raw = json.dumps({"content": GOOD, "pagesMeta": [{"words": [{"content": "a", "confidence": 0.9},
                                                                {"content": "b", "confidence": 0.7}]}]})
    p = prof(texts={"azuredocintel": GOOD, "docling": GOOD, "tesseract": NOISE}, azure_raw=raw)
    assert p["best_engine"] == "azuredocintel" and p["azure_word_conf"] == 0.8
    assert p["agreement_pair"].startswith("all engines") and p["ocr_agreement"] < 1.0
