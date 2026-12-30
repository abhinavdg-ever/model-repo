"""The six blank / junk LLM cases, asked inside the blank / junk stage (2026-12-12, user; overhaul doc
stage 3). Made-up text only; no LLM call."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.blank_junk import llm_cases as lc  # noqa: E402


def row(flag="not_blank_junk", subtype=None, confidence=0.9, **votes):
    return {"page_id": 1, "flag": flag, "subtype": subtype, "confidence": confidence, "reason": "rule", "votes": votes}


def detect(r, text="", layout=None, previous_layout=None, prev=None, nxt=None, headers=()):
    return lc.detect(r, text=text, layout=layout, previous_row=prev, previous_layout=previous_layout,
                     next_row=nxt, headers=headers)


def test_spill_over_is_a_short_page_junked_for_the_previous_pages_text():
    case = detect(row("junk", "Others", short_rule="S5", is_short=True, p_junk=0.8), prev=row())
    assert case.task == "bj_spill_over" and case.values["prev_verdict"] == "main"
    assert detect(row("junk", "Others", short_rule="S6", p_junk=0.8)) is None


def test_answers_are_capped_at_90_and_cards_map_to_junk_cards():
    assert lc.checked("bj_overturned", {"verdict": "main", "confidence": 0.99}) == {
        "flag": "not_blank_junk", "junk_subtype": None, "confidence": 0.9}
    assert lc.checked("bj_spill_over", {"verdict": "junk", "junk_subtype": "Cover Page", "confidence": 0.7})["junk_subtype"] == "Cover Page"
    assert lc.checked("bj_spill_over", {"verdict": "junk", "junk_subtype": "Continuation"})["junk_subtype"] == "Others"
    assert lc.checked("bj_card", {"verdict": "card_back", "confidence": 0.8})["junk_subtype"] == "Cards"
    assert lc.checked("bj_card", {"verdict": "not_card", "confidence": 0.8})["flag"] == "not_blank_junk"
    assert lc.checked("bj_overturned", {"verdict": "maybe"}) is None


def test_document_details_cover_with_a_print_header_is_a_cover_sheet():
    """2026-12-14 (user; 70089103_56514439 page 35): the print header / footer kept by the edge check."""
    from modules.blank_junk.stage import cover_sheet_fields
    base = ["Date: 5/19/2025", "Type: Pathology", "Subject: Gastric Antrum Biopsy", "Approved By: Jane Roe, MD", "Comments: No"]
    assert cover_sheet_fields(["5/19/2025 7:38 AM Jane Roe Page 35 of 40", "Document Details", *base])
    assert cover_sheet_fields([*base, "5/20/2025 11:02 AM Printed by: Roe, Jane Page 35/40"])
    assert cover_sheet_fields([*base, "Gastric antrum biopsy shows chronic gastritis without dysplasia"]) is None


def test_a_consent_form_is_never_junk():
    """2026-12-14 (user; 70092305_56516059 page 47: "Consent as junk")."""
    from modules.blank_junk import method
    body = " ".join(["The practice may use and disclose your health information for treatment payment and operations."] * 8)
    text = f"Mesa Family Physicians\nPatient Consent for Use and Disclosure\nof Protected Health Information\n{body}"
    assert method.consent_form(text)
    verdict = method.Verdict(method.CODE_OTHERS if hasattr(method, "CODE_OTHERS") else 7, 0.98, "MODEL", "model junk", {})
    out = method.post_process(verdict, method.PageInputs(text=text, pass_no=2))
    assert out.code == method.CODE_MAIN and out.rule == "CONSENT"
    assert method.consent_form(f"Request for Medical Records\nAuthorization to use\n{body}") is None
    assert method.consent_form("Consent\nshort page") is None


def test_a_visual_page_junked_always_goes():
    """2026-12-15 (user: "All visual charts to go to LLM if marked junk"; an EKG junked as a card)."""
    ekg = detect(row("junk", "Cards", confidence=0.95, stats={"document_type": "visual", "visual": True}, card="id"))
    assert ekg.task == "bj_card"
    other = detect(row("junk", "Others", confidence=0.99, stats={"document_type": "visual"}))
    assert other.task == "bj_low_confidence"
    assert detect(row("not_blank_junk", stats={"document_type": "visual"}, p_junk=0.1)) is None


def test_a_page_after_a_visit_diagnoses_heading_is_never_junked_by_the_llm(monkeypatch):
    """2026-12-15 (user: "algo is giving no for visit diagnosis continuation.. llm saying yes")."""
    import contextlib

    from common import db, llm_answers, llm_checks, llm_flags, llm_usage
    from modules.blank_junk import llm_cases
    from modules.llm_assist import caller, layout

    assert llm_cases.carried_list_header("y=0.80 [section_header] Visit Diagnoses\ny=0.85 [text] Hypertension") == "Visit Diagnoses"
    assert llm_cases.carried_list_header("y=0.80 [text] Patient seen today for follow up") is None
    kept = {}
    monkeypatch.setattr(db, "connect", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr(db, "get_ocr_texts", lambda conn, chart_id, engine: {})
    monkeypatch.setattr(layout, "layout_text", lambda raws, engine=None: ("y=0.80 [section_header] Visit Diagnoses", None))
    monkeypatch.setattr(llm_cases, "ready", lambda: True)
    monkeypatch.setattr(caller, "ask", lambda *a, **k: {"json": {"verdict": "junk", "junk_subtype": "Others",
                                                                 "confidence": 0.97}, "model": "m"})
    monkeypatch.setattr(llm_answers, "record", lambda chart, stage, answers: kept.update(answers))
    for mod in (llm_checks, llm_flags, llm_usage):
        for name in ("record", "write", "append"):
            if hasattr(mod, name):
                monkeypatch.setattr(mod, name, lambda *a, **k: None)
    pages = [{"id": 1, "page_number": 1, "page_name": "1.png"}, {"id": 2, "page_number": 2, "page_name": "2.png"}]
    rows = [{**row(), "page_id": 1}, {**row(is_short=True, p_junk=0.6, confidence=0.6), "page_id": 2}]
    asked = []
    monkeypatch.setattr(caller, "ask", lambda *a, **k: asked.append(k.get("page_id")) or {"json": {"verdict": "junk"}})
    llm_cases.run(1, "chart", pages, rows, {})
    assert 2 not in asked and 2 not in kept  # not sent at all


def test_a_card_back_phone_list_is_a_card():
    """2026-12-15 (user; a card back that is a list of phone numbers, typed Demographics, not sent). Made up."""
    from modules.blank_junk import card_rules

    text = ("MEMBERS\nMember Services 000.000.0000 (TTY: 000.000.0000)\nOut of Area 000.000.0000\n"
            "24-Hour Nurse Line 000.000.0000\nPROVIDERS\nPrior Authorization 000.000.0000\n"
            "Provider Support 000.000.0000\nMailing Claims: Example Plan, P.O. Box 0000\n"
            "Electronic Payer ID: 00000\nPharmacy Support 000.000.0000")
    assert card_rules.detect(text).is_card


def test_a_page_with_its_own_visit_diagnoses_box_is_protected():
    """2026-12-15 (user; a page's own Visit Diagnoses box, junked by the LLM). Made up."""
    page = ("y=0.05 [text] Placeholder header\ny=0.10 [text] Famotidine 20 mg Oral 2 times daily PRN\n"
            "y=0.14 [section_header] Visit Diagnoses\ny=0.16 [text] Routine general medical examination\n"
            "y=0.18 [text] Gastroesophageal reflux disease")
    assert lc.own_list_header(page) == "Visit Diagnoses"
    assert lc.own_list_header("y=0.14 [section_header] Visit Diagnoses") is None


def test_an_electronically_signed_page_is_never_junked_unless_a_placeholder():
    """2026-12-15 (user: "LLM can't junk a electronic signature page other than that note not downloaded")."""
    assert lc.e_signed("Follow up in 2 weeks\nElectronically signed by Placeholder MD on 01/01/2025")
    assert not lc.e_signed("Office Visit\nNote not downloaded\nElectronically signed by Placeholder MD")
    assert not lc.e_signed("Follow up in 2 weeks")




def test_the_live_cases_ask_their_scenarios_in_call_group_3(monkeypatch, tmp_path):
    """2026-12-19 (LLM design stage 4c): a short page junked as a spill-over asks bj.short_junked with the previous
    and this page's images; a sure "main" answer is kept for Final (LLM)."""
    import contextlib

    from common import config, db, llm_answers, llm_checks, llm_usage
    from modules.blank_junk import llm_cases
    from modules.llm_assist import batch, layout

    for name in ("1.png", "2.png"):
        (tmp_path / name).write_bytes(b"x")
    monkeypatch.setattr(config, "page_image_path", lambda chart, name: tmp_path / name)
    monkeypatch.setattr(db, "connect", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr(db, "get_ocr_texts", lambda conn, chart_id, engine: {})
    monkeypatch.setattr(layout, "layout_text", lambda raws, engine=None: ("", None))
    monkeypatch.setattr(llm_cases, "ready", lambda: True)
    seen, kept = {}, {}

    def ask_items(group, items, **kw):
        seen.update(group=group, asked=items[0].asked, roles=sorted(items[0].images), facts=items[0].facts)
        return {items[0].page_id: {items[0].asked[0]: {"json": {"verdict": "main", "junk_subtype": None,
                                                                "continues_note": True, "confidence": 0.95,
                                                                "reason": "x"}, "version": "v1", "model": "m"}}}

    monkeypatch.setattr(batch, "ask_items", ask_items)
    monkeypatch.setattr(llm_answers, "record", lambda chart, stage, answers: kept.update(answers))
    monkeypatch.setattr(llm_checks, "record", lambda *a, **k: None)
    monkeypatch.setattr(llm_usage, "record", lambda *a, **k: None)
    pages = [{"id": 1, "page_number": 1, "page_name": "1.png"}, {"id": 2, "page_number": 2, "page_name": "2.png"}]
    rows = [{**row(), "page_id": 1},
            {**row("junk", "Others", short_rule="S5", is_short=True, p_junk=0.8, stats={"words": 12}), "page_id": 2}]
    llm_cases.run(1, "chart", pages, rows, {})
    assert seen["group"] == 3 and seen["asked"] == ["bj.short_junked"] and seen["roles"] == ["prev", "this"]
    assert seen["facts"]["bj.short_junked"]["rule"] == "S5" and seen["facts"]["bj.short_junked"]["word_count"] == 12
    assert kept[2]["flag"] == "not_blank_junk" and kept[2]["prompt_version"] == "v1"


def test_a_visual_page_with_no_letter_or_digit_stays_junk_unasked():
    """2026-12-30 (user: "Stage 1 typed it Visual and the text has no letter or digit - Keep this junk - Dont pass to
    LLM"): R2v's Junk / Others is never sent; another visual junk page still is."""
    r2v = row("junk", "Others", confidence=0.95, stats={"document_type": "visual", "visual": True}, rule="R2v")
    assert detect(r2v, text="~ - .") is None
    other = row("junk", "Others", confidence=0.95, stats={"document_type": "visual", "visual": True}, rule="R5")
    assert detect(other, text="EKG strip") is not None
