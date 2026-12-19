"""Text cut at the page edge (2026-12-05, user): E1 beside the readability rules R1-R6."""
from __future__ import annotations

import json
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "core-pipeline"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from modules.ocr import edge_cut as ec  # noqa: E402
from modules.ocr import readability as r  # noqa: E402

W, H = 1700.0, 2200.0
FULL = ["The patient was shown a detailed consent form today.", "Risks and benefits were discussed with the patient.",
        "The patient agreed and signed the consent form.", "Time out was taken to identify the correct site."]
# The screenshot's paragraph (70086373 page 10): its right side cut by the scan.
CUT = ["junctions of the superior articulating process were lo", "The skin at each of these levels was anesthetized with1",
       "Then a 22 gauge spinal needle was advanced at each of the 1e", "fluoroscopic guidance utilizing AP oblique and lateral pro",
       "position was confirmed by contrast dye at this point a mixtu", "level without incident and the patient tolerated it well"]


def _layout(lines, right_of=lambda i, t: 1400.0):
    rows = [(t, 100.0, 200.0 + 60 * i, right_of(i, t), 230.0 + 60 * i) for i, t in enumerate(lines)]
    return {"lines": rows, "width": W, "height": H, "source": "test"}


def _cut_page():
    lines = FULL + CUT + FULL
    return _layout(lines, lambda i, t: W - 4 if t in CUT else 1300.0)


def test_strong_right_cut_is_found():
    out = ec.measure(_cut_page(), cfg=ec.DEFAULTS)
    assert out["measured"] and out["strength"] == "strong" and out["side"] == "right"
    assert out["touching"] == 6 and out["broken"] == 4  # "lo", "with1", "1e", "mixtu" ("pro" ok, "well" whole)


def test_a_normal_page_and_a_tight_margin_with_whole_words_are_not_cut():
    assert ec.measure(_layout(FULL * 3), cfg=ec.DEFAULTS)["strength"] == "none"
    # Lines reach the edge but every edge word is whole: not cut.
    tight = _layout(FULL * 3, lambda i, t: W - 2)
    assert ec.measure(tight, cfg=ec.DEFAULTS)["strength"] == "none"


def test_common_short_words_are_not_stubs():
    assert not ec.broken_word("of", "right") and ec.broken_word("lo", "right")
    assert not ec.broken_word("well.", "right") and not ec.broken_word("2024-03-01", "right")
    assert ec.broken_word("with1", "right") and ec.broken_word("1e", "right")


def test_a_short_page_is_not_judged():
    out = ec.measure(_layout(CUT[:3], lambda i, t: W - 3), cfg=ec.DEFAULTS)
    assert out["measured"] is False and out["strength"] == "none"


def test_left_cut_reads_the_first_word():
    lines = FULL + ["tient was seen today for pain", "ollow up of the lumbar injection", "nt reported relief of the pain",
                    "ssment and plan were reviewed", "dication list was reconciled"] + FULL
    lay = _layout(lines)
    lay["lines"] = [(t, 3.0 if i in range(4, 9) else 100.0, a, b, c) for i, (t, _l, a, b, c) in enumerate(lay["lines"])]
    out = ec.measure(lay, cfg=ec.DEFAULTS)
    assert out["side"] == "left" and out["strength"] == "strong"


def test_a_blank_image_edge_turns_strong_into_review(tmp_path):
    from PIL import Image

    path = tmp_path / "p.png"
    Image.new("L", (850, 1100), 255).save(path)  # no ink at the edge
    assert ec.measure(_cut_page(), path, cfg=ec.DEFAULTS)["strength"] == "weak"
    img = Image.new("L", (850, 1100), 255)
    for y in range(1100):
        for x in range(842, 850):
            img.putpixel((x, y), 0)
    img.save(path)
    out = ec.measure(_cut_page(), path, cfg=ec.DEFAULTS)
    assert out["strength"] == "strong" and out["image_confirmed"] == 1.0


def test_docling_words_are_grouped_into_rows_and_azure_lines_are_read():
    from modules.extraction.ocr_input import words_from_line

    words = words_from_line("one two three", 100, 50, 400, 70) + words_from_line("four five six", 900, 52, 1690, 71)
    words += words_from_line("seven eight nine", 100, 120, 600, 140)
    rows = ec.word_rows(words)
    assert len(rows) == 2 and rows[0][0] == "one two three four five six" and rows[0][3] == 1690
    raw = json.dumps({"words": words, "width": W, "height": H})
    assert ec.docling_lines(raw)["source"] == "docling"
    azure = {"pagesMeta": [{"width": W, "height": H, "lines": [
        {"content": "a b c", "polygon": [10, 10, 1695, 10, 1695, 30, 10, 30]}]}]}
    got = ec.azure_lines(json.dumps(azure))
    assert got["lines"][0][3] == 1695 and ec.azure_lines(None) is None


GOOD = ("Patient seen today for follow up of hypertension and diabetes. Blood pressure is well controlled "
        "on current medications. Continue metformin and lisinopril. Return to clinic in three months for labs.")


def _prof(edge):
    return r.profile(texts={"docling": GOOD, "tesseract": GOOD}, azure_raw=None, is_visible=True, visibility_conf=0.95,
                     final_quality="high", match_rate=0.9, handwritten_pct=0.0, edge_cut=edge)


def test_strong_cut_turns_a_readable_page_into_e1_no():
    edge = ec.measure(_cut_page(), cfg=ec.DEFAULTS)
    out = r.decide_v2(_prof(edge))
    assert out["is_readable"] is False and out["rule"] == "E1" and out["review"]
    assert "R2 Yes" in out["reason"] and out["rules"]["E1"] == "fired" and 0.90 <= out["confidence"] <= 0.99


def test_weak_cut_only_reviews_and_no_cut_changes_nothing():
    weak = {"measured": True, "strength": "weak", "reason": "2 of 12 lines run into the right edge, 1 end in a broken word"}
    out = r.decide_v2(_prof(weak))
    assert out["is_readable"] is True and out["rule"] == "R2" and out["review"] and "possible text cut" in out["reason"]
    clean = r.decide_v2(_prof({"measured": True, "strength": "none"}))
    assert clean["rule"] == "R2" and clean["rules"]["E1"] == "no"
    assert r.decide_v2(_prof(None))["rules"]["E1"] == "not measured"
    assert r.decide_v2(_prof(None), blank=True)["rules"]["E1"] == "not applicable"


def test_staging_feature_names_the_cut():
    assert r._edge_words({"measured": True, "strength": "strong", "reason": "x"}) == "Yes (x)"
    assert r._edge_words({"measured": True, "strength": "none"}) == "No"
    assert r._edge_words({"measured": False}) is None


# 2026-12-19 edge detector overhaul (user; LLM design read.edge_cut)

def test_one_broken_word_is_no_cut_two_are():
    one = _layout(FULL + [CUT[0], CUT[5]] + FULL, lambda i, t: W - 4 if t in CUT else 1300.0)
    assert ec.measure(one, cfg=ec.DEFAULTS)["strength"] == "none"  # "lo" broken, "well" whole: 1 cut line
    two = _layout(FULL + CUT[:2] + FULL, lambda i, t: W - 4 if t in CUT else 1300.0)
    out = ec.measure(two, cfg=ec.DEFAULTS)
    assert out["strength"] == "weak" and out["e1"] and out["broken"] == 2


def test_a_hyphen_at_the_right_edge_is_hyphenation():
    assert not ec.broken_word("medi-", "right") and not ec.broken_word("hyperten-", "right")
    assert ec.broken_word("hyperten", "right")


def test_a_short_page_of_four_lines_is_judged_and_the_zone_is_named():
    lay = _layout(CUT[:4], lambda i, t: W - 3)
    out = ec.measure(lay, cfg=ec.DEFAULTS)
    assert out["measured"] and out["e1"] and out["zone"] == "top" and len(out["cut_rows"]) == out["broken"]
    assert ec.zone_of([0.1, 0.9]) == "spread" and ec.zone_of([0.8]) == "bottom" and ec.zone_of([]) is None


def test_a_weak_cut_with_no_ink_at_the_edge_is_no_cut(tmp_path):
    from PIL import Image

    path = tmp_path / "p.png"
    Image.new("L", (850, 1100), 255).save(path)
    two = _layout(FULL + CUT[:2] + FULL, lambda i, t: W - 4 if t in CUT else 1300.0)
    assert ec.measure(two, path, cfg=ec.DEFAULTS)["strength"] == "none"


def test_any_cut_sends_the_page_to_the_readability_llm_as_q2():
    from modules.ocr import readability_llm as rl

    cut = {"measured": True, "strength": "weak", "side": "right", "touching": 3, "broken": 2, "zone": "bottom"}
    prof = {"ocr_agreement": 0.92, "gibberish_rate": 0.02, "tokens": 300, "edge_cut": cut}
    found = rl.needs_llm(prof, {"rule": "R2", "confidence": 0.9})
    assert found["code"] == "Q2" and found["side"] == "right" and found["zone"] == "bottom"
    assert "side-cut rule E1 says weak on the right" in rl.edge_note(prof, None)
    assert rl.needs_llm({**prof, "edge_cut": {"measured": True, "strength": "none"}}, {"rule": "R2"}) is None
    assert rl.needs_llm({**prof, "ocr_agreement": 0.05}, {"rule": "R1"}) is None  # Sure No: never asked


def test_readability_scenarios_one_reason_per_page():
    """2026-12-19 (user; LLM design stage 4): Q2 side cut first, then a Handwritten page (Q3, any match), then Q1."""
    from modules.ocr import readability_llm as rl

    decided = {"rule": "R2", "confidence": 0.5}
    cut = {"edge_cut": {"measured": True, "strength": "weak", "side": "left", "touching": 3, "broken": 2}}
    assert rl.needs_llm({"ocr_agreement": 0.6, **cut}, decided, None, 40)["code"] == "Q2"
    assert rl.needs_llm({"ocr_agreement": 0.05}, decided, None, 40)["code"] == "Q3"  # handwritten: any match
    assert rl.needs_llm({"ocr_agreement": 0.05}, decided, None, 10) is None  # printed under the Sure No line
    assert rl.needs_llm({"ocr_agreement": 0.3}, decided, None, 10)["code"] == "Q1"
    sid, facts = rl.scenario_facts({"code": "Q3", "hw_pct": 40, "match": 0.3}, {})
    assert sid == "read.handwritten_low" and facts == {"hw_pct": 40, "match_rate": 30}
    got = rl.checked({"readable": True, "blank": False, "what_is_cut": "frame", "cut_at_edge": True,
                      "confidence": 0.8, "reason": "x"})
    assert got["cut_matters"] is False and got["blank"] is False
