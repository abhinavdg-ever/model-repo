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


def test_blank_with_text():
    case = detect(row("blank", p_junk=0.2), text="Patient Name Visit Summary Page 2")
    assert case.task == "bj_blank_with_text" and case.images == ("this", "previous")
    assert detect(row("blank"), text="Page 2") is None  # 10 characters or fewer


def test_spill_over_is_a_short_page_junked_for_the_previous_pages_text():
    case = detect(row("junk", "Others", short_rule="S5", is_short=True, p_junk=0.8), prev=row())
    assert case.task == "bj_spill_over" and case.values["prev_verdict"] == "main"
    assert detect(row("junk", "Others", short_rule="S6", p_junk=0.8)) is None


def test_header_only_counts_only_the_new_lines():
    previous = "y=0.05 [text] Clinic Letterhead\ny=0.30 [text] Assessment continued from earlier"
    page = ("y=0.05 [text] Clinic Letterhead\n"         # header band: dropped
            "y=0.30 [text] Assessment continued from earlier\n"  # on the previous page: dropped
            "y=0.50 [section_header] EKG Graph\n"
            "y=0.97 [text] Page 2 of 3")                 # footer band: dropped
    case = detect(row(is_short=True, p_junk=0.2), layout=page, previous_layout=previous)
    assert case.task == "bj_header_only" and case.values["header_text"] == "EKG Graph"
    assert case.values["is_known"] is True and case.images == ("previous", "this", "next")
    busy = page + "\ny=0.55 [text] Rhythm sinus at 72\ny=0.60 [text] Axis normal no change"
    assert detect(row(is_short=True, p_junk=0.2), layout=busy, previous_layout=previous) is None  # 3 new lines
    assert lc.header_line([("text", "Progress Notes")], ()) == ("Progress Notes", False)
    assert lc.header_line([("text", "BP 120/80 taken at 10:30")], ()) is None


def test_fax_cover_sends_text():
    case = detect(row(p_junk=0.2), text="FAX TRANSMITTAL to Dr office")
    assert case.task == "bj_fax_cover" and case.send_text and case.values["matched_word"] == "fax"


def test_fax_header_on_a_long_page_is_not_a_case():
    """2026-12-12 (user): a fax header line with numbers on a full page does not send it."""
    text = "From: Clinic Fax: 555-201-9876 Page 2 of 5\nAssessment and plan follow up in two weeks"
    assert detect(row(p_junk=0.2), text=text) is None
    assert detect(row(p_junk=0.2, is_short=True), text=text).task == "bj_fax_cover"


def test_card_clue_not_sure():
    case = detect(row("junk", "Cards", confidence=0.6, card={"type": "insurance"}, p_junk=0.9))
    assert case.task == "bj_card" and case.images == ("this",)
    assert detect(row("junk", "Cards", confidence=0.95, card={"type": "insurance"}, p_junk=0.9)) is None


def test_overturned_rule_against_model_or_unsure():
    # 2026-12-14 (user): a kept page goes for a disagreement only when it is short.
    assert detect(row(p_junk=0.8, rule="R4", is_short=True)).task == "bj_overturned"  # rules kept, the model says junk
    assert detect(row(p_junk=0.8, rule="R4")) is None                                  # ... a long page: never
    assert detect(row("junk", "Others", p_junk=0.1)).task == "bj_overturned"  # rules junked, the model says main
    assert detect(row(p_junk=0.5, is_short=True)).task == "bj_overturned"   # the model is unsure
    assert detect(row(p_junk=0.1, is_short=True)) is None
    assert detect(row("duplicate", p_junk=0.9)) is None


def test_answers_are_capped_at_90_and_cards_map_to_junk_cards():
    assert lc.checked("bj_overturned", {"verdict": "main", "confidence": 0.99}) == {
        "flag": "not_blank_junk", "junk_subtype": None, "confidence": 0.9}
    assert lc.checked("bj_spill_over", {"verdict": "junk", "junk_subtype": "Cover Page", "confidence": 0.7})["junk_subtype"] == "Cover Page"
    assert lc.checked("bj_spill_over", {"verdict": "junk", "junk_subtype": "Continuation"})["junk_subtype"] == "Others"
    assert lc.checked("bj_card", {"verdict": "card_back", "confidence": 0.8})["junk_subtype"] == "Cards"
    assert lc.checked("bj_card", {"verdict": "not_card", "confidence": 0.8})["flag"] == "not_blank_junk"
    assert lc.checked("bj_overturned", {"verdict": "maybe"}) is None


def test_low_confidence_goes_to_the_llm():
    """2026-12-13 (user): a blank / junk confidence below 90% goes to the LLM."""
    case = detect(row(p_junk=0.1, confidence=0.727, is_short=True))
    assert detect(row(p_junk=0.1, confidence=0.727)) is None  # a long kept page: never (2026-12-14, user)
    assert case.task == "bj_low_confidence" and case.images == ("this", "previous")
    assert case.values["confidence"] == 0.73
    assert detect(row(p_junk=0.1, confidence=0.95, is_short=True)) is None
    assert detect(row("duplicate", p_junk=0.1, confidence=0.5)) is None
    from modules.llm_assist.stage import _canon_value  # noqa: F401  (the prompt exists)
    import json
    from pathlib import Path
    tasks = json.loads((Path(__file__).resolve().parents[1] / "core-pipeline/resources/canon/llm_prompts.json")
                       .read_text(encoding="utf-8"))["tasks"]
    assert "{confidence}" in tasks["bj_low_confidence"]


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


def test_a_short_kept_page_with_an_empty_body_goes_as_header_only():
    """2026-12-15 (user; a banner and "Perioperative Record" over an empty page)."""
    page = ("y=0.05 [text] Hospital Letterhead\ny=0.20 [text] Patient: Placeholder MRN 000\n"
            "y=0.30 [section_header] Perioperative Record\ny=0.95 [text] Lab legend Page 1 of 5")
    case = detect(row(is_short=True, p_junk=0.2, confidence=0.95), layout=page, previous_layout="y=0.5 [text] other")
    assert case.task == "bj_header_only"
    assert lc.empty_body_title(page) == "Perioperative Record"
    body = page + "\ny=0.55 [text] Anesthesia start 0800 end 0930"
    assert lc.empty_body_title(body) is None


def test_a_short_page_kept_for_carrying_the_section_on_goes_to_the_llm():
    """2026-12-15 (user: "also flag it for llm check")."""
    case = detect(row(is_short=True, short_rule="S1", p_junk=0.1, confidence=1.0), prev=row())
    assert case.task == "bj_low_confidence" and case.values["verdict"] == "main"


def test_a_long_kept_page_with_an_empty_body_goes_too():
    """2026-12-15 (user: "LLM needs to sort these"; a banner and "Office Notes" over an empty page, not short)."""
    page = ("y=0.05 [text] Hospital Letterhead\ny=0.22 [text] Patient: Placeholder MRN 000\n"
            "y=0.32 [section_header] Office Notes\ny=0.95 [text] Lab legend Page 1 of 9")
    case = detect(row(is_short=False, p_junk=0.2, confidence=0.95), layout=page)
    assert case.task == "bj_header_only" and case.values["empty_body"] is True
    assert case.images == ("this", "next")


def test_the_llm_never_junks_a_page_carrying_the_previous_section(monkeypatch, tmp_path):
    """2026-12-15 (user: "Visit diagnosis continuation LLM made it junk in like 10 cases")."""
    import contextlib

    from common import llm_answers, llm_checks, llm_flags, llm_usage
    from common import db
    from modules.blank_junk import llm_cases
    from modules.llm_assist import caller

    kept = {}
    monkeypatch.setattr(db, "connect", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr(db, "get_ocr_texts", lambda conn, chart_id, engine: {})
    monkeypatch.setattr(llm_cases, "ready", lambda: True)
    monkeypatch.setattr(caller, "ask", lambda *a, **k: {"json": {"verdict": "junk", "junk_subtype": "Others",
                                                                 "confidence": 0.97}, "model": "m"})
    monkeypatch.setattr(llm_answers, "record", lambda chart, stage, answers: kept.update(answers))
    for mod in (llm_checks, llm_flags, llm_usage):
        for name in ("record", "write", "append"):
            if hasattr(mod, name):
                monkeypatch.setattr(mod, name, lambda *a, **k: None)
    pages = [{"id": 1, "page_number": 1, "page_name": "1.png"}, {"id": 2, "page_number": 2, "page_name": "2.png"}]
    rows = [{**row(), "page_id": 1}, {**row(is_short=True, short_rule="S1", p_junk=0.1, confidence=1.0), "page_id": 2}]
    llm_cases.run(1, "chart", pages, rows, {})
    assert kept[2]["method"] == "rejected"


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


def test_a_blank_page_with_only_a_header_and_footer_is_not_sent():
    """2026-12-15 (user: "Blank page unjunked ... do blank pages need to go to LLM?")."""
    page = "y=0.03 [text] From: Placeholder Fax 000 Page 31 of 75\ny=0.95 [text] Report generated on 01/01/2025"
    assert detect(row(flag="blank"), text="From Placeholder Fax Page 31 Report generated", layout=page) is None
    with_body = page + "\ny=0.50 [text] Patient tolerated the procedure well"
    assert detect(row(flag="blank"), text="Patient tolerated the procedure well", layout=with_body).task == "bj_blank_with_text"


def test_an_electronically_signed_page_is_never_junked_unless_a_placeholder():
    """2026-12-15 (user: "LLM can't junk a electronic signature page other than that note not downloaded")."""
    assert lc.e_signed("Follow up in 2 weeks\nElectronically signed by Placeholder MD on 01/01/2025")
    assert not lc.e_signed("Office Visit\nNote not downloaded\nElectronically signed by Placeholder MD")
    assert not lc.e_signed("Follow up in 2 weeks")


def test_a_handwritten_page_is_never_sent():
    """2026-12-15 (user: "Handwritten page never send to llm for junk")."""
    hw = {"stats": {"document_type": "handwritten"}}
    assert detect(row("junk", confidence=0.3, **hw), text="Patient seen today") is None
    assert detect(row("junk", confidence=0.3, stats={"handwritten_area_pct": 40.0}), text="Patient seen today") is None
    assert detect(row("junk", confidence=0.3, stats={"handwritten_area_pct": 5.0}), text="Patient seen today") is not None
