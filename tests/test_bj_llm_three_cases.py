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
    assert detect(row("junk", "Cards", card={"type": "insurance"})).task == "bj_card"  # junked too (2026-12-20)


def test_a_short_page_junked_for_continuation_goes():
    for rule in lc.CONTINUATION_RULES:
        assert detect(row("junk", "Cover Page", is_short=True, short_rule=rule)).task == "bj_spill_over", rule
    assert detect(row("junk", "Continuation", is_short=True, short_rule="S20")).task == "bj_spill_over"


def test_nothing_else_goes():
    assert detect(row("not_blank_junk", is_short=True, short_rule="S7", p_junk=0.5, confidence=0.3)) is None
    assert detect(row("junk", "Others", confidence=0.6, p_junk=0.2)) is None  # long, 50%+ sure
    assert detect(row("blank", stats={"visual": True})) is None
    assert detect(row("not_blank_junk", confidence=0.6, p_junk=0.9)) is None
    # 2026-12-29 (user): under 50% sure goes (bj_unsure).
    assert detect(row("junk", "Others", confidence=0.3, p_junk=0.2)).task == "bj_unsure"


def test_a_page_over_half_handwritten_never_goes():
    assert detect(row("junk", "Others", stats={"visual": True, "handwritten_area_pct": 60.0})) is None


def test_a_kept_page_with_an_empty_middle_is_not_sent():
    """2026-12-16 (user: "please remove that middle page condition"). Made up."""
    banner = ("y=0.05 [text] Hospital letterhead\ny=0.25 [text] Patient: Placeholder MRN 000\n"
              "y=0.32 [section_header] Office Notes\ny=0.93 [text] Lab legend Page 1 of 9")
    assert lc.detect(row("not_blank_junk"), text="x", layout=banner, previous_row=None, previous_layout=None,
                     next_row=None, headers=()) is None


def test_a_signed_page_with_an_empty_middle_is_not_sent():
    """2026-12-16 (user: "why is this going to LLM"; a note's last page, header on top, a provider signature line at
    the bottom). Made up."""
    layout = ("y=0.05 [text] Clinic Patient Progress Note\ny=0.07 [text] Patient Name: Placeholder\n"
              "y=0.85 [text] Provider Signature: Placeholder MD 01/01/2020 00:00")
    text = "Clinic Patient Progress Note\nPatient Name: Placeholder\nProvider Signature: Placeholder MD 01/01/2020 00:00"
    assert lc.detect(row("not_blank_junk"), text=text, layout=layout, previous_row=None, previous_layout=None,
                     next_row=None, headers=()) is None
    assert lc.detect(row("not_blank_junk", stats={"signed": True}), text="x", layout=layout, previous_row=None,
                     previous_layout=None, next_row=None, headers=()) is None
    assert lc.provider_signed(text) and not lc.provider_signed("Signature of patient required")


def test_a_title_box_over_a_blank_page_is_junk_and_sent():
    """2026-12-16 (user: "headerbox with Operative Note or Office Note and header and then blank. Marked as Junk ->
    Sent for test"). Made up."""
    from modules.blank_junk import stage

    lines = ["Placeholder Hospital", "Patient: Placeholder DOB: 01/01/1900", "Office Note", "Print Date: 01/01/2025"]
    assert stage.title_box_page(lines, lines, "\n".join(lines), signed=False) == "Office Note"
    assert stage.title_box_page(lines, lines, "\n".join(lines), signed=True) is None
    billing = ["Placeholder Hospital", "Infusion Billing Report", "No Results Qualified."]
    assert stage.title_box_page(billing, billing, "\n".join(billing), signed=False) is None
    signed = lines + ["Provider Signature: Placeholder MD 01/01/2020"]
    assert stage.title_box_page(signed, signed, "\n".join(signed), signed=False) is None
    assert stage.title_box_page(["Patient: Placeholder", "Assessment: stable"], ["Assessment: stable"],
                                "Assessment: stable", signed=False) is None
    # 2026-12-16 (user: "Note should end with the header and nothing below it except footer"): a line under the title
    # that is not footer -> not this rule; a footer under it is fine.
    under = ["Patient: Placeholder", "Office Note", "Seen today for follow up"]
    assert stage.title_box_page(under, under, "\n".join(under), signed=False) is None
    footed = ["Patient: Placeholder", "Operative Note", "Printed 01/01/2025 page 1 of 2"]
    where = {"Printed 01/01/2025 page 1 of 2": 0.95, "Operative Note": 0.10, "Patient: Placeholder": 0.05}
    assert stage.title_box_page(footed, footed, "\n".join(footed), signed=False, position=where.get) == "Operative Note"
    case = lc.detect(row("junk", short_rule="S21", is_short=True), text="x", layout=None, previous_row=None,
                     previous_layout=None, next_row=None, headers=())
    assert case.task == "bj_title_cover" and case.images == ("this",)
    assert lc.checked("bj_title_cover", {"verdict": "cover", "confidence": 0.95})["junk_subtype"] == "Cover Page"
    assert lc.checked("bj_title_cover", {"verdict": "not_cover", "confidence": 0.95})["flag"] == "not_blank_junk"


def test_a_contents_page_the_model_kept_is_checked_for_contents():
    """2026-12-16 (user: "R4d will junk but p(keep) > 99% ... check for contents"). Made up."""
    case = lc.detect(row("not_blank_junk", vetoed_by_model="INDEX", index_page="'Chart Contents:' and 12 lines"),
                     text="x", layout=None, previous_row=None, previous_layout=None, next_row=None, headers=())
    assert case.task == "bj_contents" and case.images == ("this",)
    assert lc.checked("bj_contents", {"verdict": "contents", "confidence": 0.95})["junk_subtype"] == "Others"
    assert lc.checked("bj_contents", {"verdict": "not_contents", "confidence": 0.95})["flag"] == "not_blank_junk"
    assert lc.detect(row("not_blank_junk", vetoed_by_model="R4e"), text="x", layout=None, previous_row=None,
                     previous_layout=None, next_row=None, headers=()) is None


def test_every_short_page_junked_goes():
    """2026-12-20 (user: "All short pages junked go to LLM please! I thought that was rule")."""
    for rule in ("S10", "S14", "S15", "S5"):
        got = detect(row("junk", "Others", is_short=True, short_rule=rule))
        assert got is not None and got.task == "bj_spill_over", rule


def test_a_page_junked_as_a_card_goes_visual_or_not():
    """2026-12-20 (user: "another junked card not gone to LLM")."""
    got = detect(row("junk", "Cards"))
    assert got is not None and got.task == "bj_card"


def test_an_emr_document_cover_goes_for_the_cover_check():
    """2026-12-20 (user: "Can the EMR cover sheet be sent to LLM also?")."""
    got = detect(row("junk", "Cover Page", emr_document_cover="a 'Scanned Documents' bar"))
    assert got is not None and got.task == "bj_title_cover" and got.images == ("this",)


def test_a_visual_page_kept_or_blank_under_50_percent_goes():
    # 2026-12-22 (user: "Visual Low probability Blank Junk also take to LLM - new use case"; "confidence < 50%").
    assert detect(row("not_blank_junk", confidence=0.45, stats={"visual": True})).task == "bj_visual_unsure"
    assert detect(row("blank", confidence=0.3, stats={"visual": True})).task == "bj_visual_unsure"
    assert detect(row("not_blank_junk", confidence=0.5, stats={"visual": True})) is None
    assert detect(row("not_blank_junk", confidence=0.3)).task == "bj_unsure"  # not visual: the general question
    case = detect(row("not_blank_junk", confidence=0.4, stats={"visual": True}))
    sid, facts, images = lc.scenario_facts(case, row("not_blank_junk", confidence=0.4, stats={"visual": True}), None, None)
    assert sid == "bj.visual_unsure" and facts["confidence"] == 0.4 and images == ("this",)
