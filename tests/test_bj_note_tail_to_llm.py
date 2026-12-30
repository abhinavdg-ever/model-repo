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


def test_prompts_keep_a_carried_over_line():
    from modules.llm_assist import scenarios as sc

    assert "even one line" in sc.group_system_prompt(3)


def test_continues_note_never_decides():
    """2026-12-30 (user): only the verdict sets main / junk / blank; continues_note true does not unjunk."""
    from modules.blank_junk.llm_cases import checked

    junk = {"verdict": "junk", "junk_subtype": "Cover Page", "continues_note": True, "confidence": 0.92}
    for task in ("bj_low_confidence", "bj_overturned", "bj_spill_over", "bj_short_kept", "bj_unsure"):
        assert checked(task, junk, "main")["flag"] == "junk"
    assert checked("bj_card", {"verdict": "card_front", "continues_note": True}, "main")["flag"] == "junk"


def test_every_continuation_question_asks_continues_note():
    from modules.llm_assist import scenarios as sc

    assert "continues_note" in sc.group_system_prompt(3)
