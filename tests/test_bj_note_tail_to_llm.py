"""2026-12-13 (user; 65242907_55368110 page 52 "Care Timeline", 65240069_55025546 page 10 "Flu-like
symptoms"): a short page junked by S6 / S16 after a Main page is asked the continuation question,
and the prompts say a carried-over box or list line is main."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core-pipeline"))

from modules.blank_junk.llm_cases import detect  # noqa: E402


def _row(flag, rule, **extra):
    return {"flag": flag, "subtype": "Others" if flag == "junk" else None, "confidence": 0.97,
            "reason": "1 word(s) of its own", "votes": {"short_rule": rule, "is_short": True, "p_junk": 0.9}, **extra}


def _detect(row, previous):
    return detect(row, text="Flu-like symptoms", layout=None, previous_row=previous, previous_layout=None,
                  next_row=None, headers=())


def test_s6_after_a_main_page_goes_to_the_continuation_question():
    case = _detect(_row("junk", "S6"), {"flag": "not_blank_junk"})
    assert case is not None and case.task == "bj_spill_over" and "reason" in case.values


def test_s6_after_a_junk_page_does_not():
    case = _detect(_row("junk", "S6"), {"flag": "junk"})
    assert case is None or case.task != "bj_spill_over"


def test_prompts_keep_a_carried_over_line():
    prompts = json.loads((ROOT / "core-pipeline/resources/canon/llm_prompts.json").read_text(encoding="utf-8"))
    assert "Care Timeline" in prompts["blocks"]["blank_junk"]
    assert "cut at the page break" in prompts["blocks"]["blank_junk"]
    assert "{reason}" in prompts["tasks"]["bj_spill_over"]
    for task in ("bj_low_confidence", "bj_overturned"):
        assert "even one line" in prompts["tasks"][task]


def test_no_question_sets_aside_a_body_line_seen_on_the_previous_page():
    prompts = json.loads((ROOT / "core-pipeline/resources/canon/llm_prompts.json").read_text(encoding="utf-8"))
    for task in ("bj_overturned", "bj_low_confidence", "bj_blank_with_text"):
        assert "lines repeated from the\n  previous page)" not in prompts["tasks"][task]
        assert "cut at the page break" in prompts["tasks"][task]


def test_continues_note_after_a_main_page_makes_it_main():
    from modules.blank_junk.llm_cases import checked

    junk = {"verdict": "junk", "junk_subtype": "Cover Page", "continues_note": True, "confidence": 0.92}
    for task in ("bj_low_confidence", "bj_overturned", "bj_spill_over"):
        assert checked(task, junk, "main")["flag"] == "not_blank_junk"
    # 2026-12-15 (user: "Blank page unjunked"): a blank page does not carry a note on.
    assert checked("bj_blank_with_text", junk, "main")["flag"] == "junk"
    assert checked("bj_low_confidence", junk, "junk")["flag"] == "junk"          # previous page not Main
    assert checked("bj_low_confidence", {**junk, "continues_note": False}, "main")["flag"] == "junk"
    assert checked("bj_card", {"verdict": "card_front", "continues_note": True}, "main")["flag"] == "junk"


def test_every_continuation_question_asks_continues_note():
    prompts = json.loads((ROOT / "core-pipeline/resources/canon/llm_prompts.json").read_text(encoding="utf-8"))
    for task in ("bj_low_confidence", "bj_overturned", "bj_spill_over", "bj_blank_with_text"):
        assert '"continues_note": true | false' in prompts["tasks"][task]
        assert "no record of its\n  own -> \"junk\"" not in prompts["tasks"][task]
