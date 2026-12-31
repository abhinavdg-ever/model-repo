"""2026-12-30 (user): blank / junk LLM guards (P0) and rule fixes (P1). Made-up text only; no database, no LLM."""
import contextlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

import modules.blank_junk.stage as stage  # noqa: E402
from modules.blank_junk import llm_cases, method  # noqa: E402

KEEP = {"bert": {"p_keep": 0.9, "p_junk": 0.1, "service": {"flag": "KEEP", "subclass": "", "confidence": 0.9,
                                                           "decision_reason": "argmax"}}}
BANNER = "Patient: Sample Person DOB: 01/01/1950 MRN: 000000"
FOOTER = "Generated on 8/15/2025"
BODY = "\n".join(f"Assessment line {k}: chronic condition stable on current therapy, follow up" for k in range(20))


def _keep(monkeypatch):
    monkeypatch.setattr(stage, "model_scores", lambda text, docling=None: KEEP)


def _short_run(texts, signed=()):
    """_classify with every page short except the long ones (> 400 characters)."""
    pages = [{"id": i, "page_name": f"{i}.jpg", "page_number": i} for i in texts]
    inputs = {i: method.PageInputs(text="", pass_no=2) for i in texts}
    for i in texts:
        inputs[i].content_bottom = 0.9 if len(texts[i]) > 400 else 0.12
        inputs[i].signed = i in signed
    rows = stage._classify(pages, texts, set(texts), inputs=inputs, signed_ids=set(signed), signatures={},
                           find_duplicates=True)
    return {row["page_id"]: row for row in rows}


def _row(flag="not_blank_junk", subtype=None, confidence=0.9, **votes):
    return {"page_id": 2, "flag": flag, "subtype": subtype, "confidence": confidence, "reason": "rule", "votes": votes}


def _llm_run(monkeypatch, row, answer, text="", task_row_prev=None):
    """llm_cases.run on [a Main page, ``row``] with the LLM's ``answer``; the kept answers by page id."""
    from common import db, llm_answers, llm_checks, llm_usage
    from modules.llm_assist import batch, layout

    monkeypatch.setattr(db, "connect", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr(db, "get_ocr_texts", lambda conn, chart_id, engine: {})
    monkeypatch.setattr(layout, "layout_text", lambda raws, engine=None: ("", None))
    monkeypatch.setattr(layout, "plain_text", lambda raws: text)
    monkeypatch.setattr(llm_cases, "ready", lambda: True)
    kept = {}

    def ask_items(group, items, **kw):
        return {it.page_id: {it.asked[0]: {"json": answer, "version": "v1", "model": "m"}} for it in items}

    monkeypatch.setattr(batch, "ask_items", ask_items)
    monkeypatch.setattr(llm_answers, "record", lambda chart, stage_name, answers: kept.update(answers))
    monkeypatch.setattr(llm_checks, "record", lambda *a, **k: None)
    monkeypatch.setattr(llm_usage, "record", lambda *a, **k: None)
    import common.config as config

    monkeypatch.setattr(config, "page_image_path", lambda chart, name: Path(__file__))
    pages = [{"id": 1, "page_number": 1, "page_name": "1.png"}, {"id": 2, "page_number": 2, "page_name": "2.png"}]
    rows = [{**(task_row_prev or _row()), "page_id": 1}, {**row, "page_id": 2}]
    llm_cases.run(1, "chart", pages, rows, {})
    return kept


# --- P0 ---------------------------------------------------------------------------------------------------------


def test_a_header_only_page_stays_junk_whatever_continues_note_says(monkeypatch):
    frame = {"total": 3, "own": 0, "own_max_words": 0, "shared_prev": 3, "shared_next": 3}
    row = _row("junk", "Others", is_short=True, short_rule="S6", p_junk=0.8, frame=frame)
    # Not sent (frame only) ...
    assert llm_cases.detect(row, text=f"{BANNER}\n{FOOTER}\nPrinted on 8/15/2025 Page 4 of 4", layout=None,
                            previous_row=_row(), previous_layout=None, next_row=None, headers=()) is None
    # ... and continues_note never decides.
    answer = {"verdict": "junk", "junk_subtype": "Others", "continues_note": True, "confidence": 0.95, "reason": "x"}
    assert llm_cases.checked("bj_spill_over", answer, "main")["flag"] == "junk"
    # A "main" answer on a frame-only page, were it sent, is rejected.
    monkeypatch.setattr(llm_cases, "detect", lambda r, **k: llm_cases.Case("bj_spill_over", ("previous", "this"))
                        if r["page_id"] == 2 else None)
    kept = _llm_run(monkeypatch, row, {"verdict": "main", "junk_subtype": None, "continues_note": True,
                                       "confidence": 0.95, "reason": "x"})
    assert kept[2]["method"] == "rejected" and "frame only" in kept[2]["error"]


def test_a_change_below_090_is_rejected_and_an_invoice_answer_off_the_list_is_no_answer(monkeypatch):
    row = _row("junk", "Others", is_short=True, short_rule="S5", p_junk=0.8, stats={"words": 12})
    kept = _llm_run(monkeypatch, row, {"verdict": "main", "junk_subtype": None, "continues_note": False,
                                       "confidence": 0.30, "reason": "x"})
    assert kept[2]["method"] == "rejected" and "not sure enough" in kept[2]["error"]
    assert llm_cases.checked("bj_invoice", {"verdict": "not_blank_junk", "confidence": 0.99}) is None
    # The invoice question needs a real amount.
    assert not llm_cases._invoice_worded("Invoice\nAmount Due TBD")
    assert llm_cases._invoice_worded("Invoice\nInvoice # 12\nAmount Due $30.00")


def test_a_visual_photo_made_main_needs_proof_found_on_the_page(monkeypatch):
    row = _row("junk", "Others", stats={"document_type": "visual", "visual": True}, rule="V1")
    no_proof = {"verdict": "main", "junk_subtype": None, "proof": None, "confidence": 0.95, "reason": "x"}
    kept = _llm_run(monkeypatch, row, no_proof, text="IMG 0042")
    assert kept[2]["method"] == "rejected" and "proof" in kept[2]["error"]
    with_proof = {**no_proof, "proof": "Impression: no acute fracture"}
    kept = _llm_run(monkeypatch, row, with_proof, text="Right wrist X-ray\nImpression: no acute fracture seen")
    assert kept[2]["flag"] == "not_blank_junk"


def test_a_record_request_page_is_never_made_main(monkeypatch):
    row = _row("junk", "Record Request/Transmittal", confidence=0.4, rule="R4j")
    monkeypatch.setattr(llm_cases, "detect", lambda r, **k: llm_cases.Case("bj_unsure", ("previous", "this", "next"))
                        if r["page_id"] == 2 else None)
    kept = _llm_run(monkeypatch, row, {"verdict": "main", "junk_subtype": None, "continues_note": False,
                                       "confidence": 0.99, "reason": "x"})
    assert kept[2]["method"] == "rejected" and "Record Request" in kept[2]["error"]


def test_every_bj_case_carries_the_frame_facts():
    row = {**_row("junk", "Others", is_short=True, short_rule="S5",
                  frame={"total": 5, "own": 1, "own_max_words": 4, "shared_prev": 3, "shared_next": 4}),
           "own_lines": ["Right knee pain follow up"]}
    _sid, facts, _ = llm_cases.scenario_facts(llm_cases.Case("bj_spill_over", ("previous", "this")), row, _row(), None)
    assert facts["own_lines"] == "Right knee pain follow up" and facts["shared_prev"] == 3 and facts["total"] == 5
    from modules.llm_assist import scenarios as sc

    assert "FRAME: own lines" in sc.user_template("bj.short_junked")
    assert "never a continuation" in sc.group_system_prompt(3)


# --- P1 ---------------------------------------------------------------------------------------------------------


def test_stacked_headers_repeated_on_a_neighbour_are_blank():
    lines = [method.Line(t, top, top + 0.01) for t, top in
             (("Fax from 555-0100 03/01/2025 Page 2", 0.01), ("EHR print header Sample Clinic", 0.03),
              ("Sample Person DOB 01/01/1950", 0.05))]
    page = method.PageInputs(text="", pass_no=2, lines=lines)
    texts = [line.text for line in lines]
    assert stage.edge_blank(page, texts, [True, True, True]) is not None
    assert stage.edge_blank(page, texts, [True, True, False]) is None


def test_click_here_to_view_is_a_placeholder_even_with_an_e_signature(monkeypatch):
    _keep(monkeypatch)
    full = BANNER + "\n" + BODY + "\n" + FOOTER
    rows = _short_run({1: full, 2: "Office Visit 03/01/2025\nClick here to view original file", 3: full})
    assert rows[2]["flag"] == "junk" and rows[2]["subtype"] == "Others", rows[2]["reason"]
    signed = "Office Visit 03/01/2025\nClick here to view original file\nElectronically signed by Sample Doc MD"
    rows = _short_run({1: full, 2: signed, 3: full}, signed=(2,))
    assert rows[2]["flag"] == "junk", rows[2]["reason"]
    assert stage.PLACEHOLDER_TEXT.search(signed) if hasattr(stage, "PLACEHOLDER_TEXT") else True
    from modules.page_classify import stage as pc

    assert pc.PLACEHOLDER_TEXT.search("This document has not been retrieved yet")


def test_section_bars_are_cover_pages():
    frame = {"own_lines": ["Encounters and Procedures", "Clinical Encounter Summaries"], "shared_next": 2}
    assert method.title_bar_cover(frame, signed=False) == "Encounters and Procedures"
    assert method.title_bar_cover({**frame, "shared_next": 0}, signed=False) is None
    assert method.title_bar_cover(frame, signed=True) is None
    assert stage.TITLE_BOX.match("Office Notes") and stage.TITLE_BOX.match("Office Note(s)")
    assert stage.title_box_page([BANNER, "Office Notes"], ["Office Notes"], f"{BANNER}\nOffice Notes", signed=False)


def test_a_covering_letter_is_letter_fax_and_its_addressee_is_no_provider():
    text = ("Sample Neurosurgery\nAugust 21, 2025\nPatient: Sample Person\nDOB: 01/01/1950\nDear Sample Doctor, MD\n"
            "Please see attached documentation from our office for our mutual patient.\n"
            "The following document(s) were included in the letter:")
    page = method.PageInputs(text=text, pass_no=2, document_type="printed",
                             bert={"p_keep": 0.995, "p_junk": 0.005, "p_blank": 0.0})
    verdict = method.decide(page)
    assert verdict.code == method.CODE_LETTER_FAX and verdict.votes.get("covering_letter"), verdict.reason
    assert method.addressee_only_provider(text)
    assert method.covering_letter(method.PageInputs(text=text + "\nAssessment: E11.9 type 2 diabetes", pass_no=2)) is None


def test_a_vendor_release_page_is_record_request_and_stays_so():
    text = "Your records are ready\nDownload your records at rq.link/abc\nRecord locator: X1Y2\nAmount Due TBD"
    page = method.PageInputs(text=text, pass_no=2, document_type="printed",
                             bert={"p_keep": 0.995, "p_junk": 0.005, "p_blank": 0.0})
    verdict = method.decide(page)
    assert verdict.code == method._junk_code("Record Request/Transmittal"), verdict.reason


def test_a_fax_speckle_visual_page_with_only_routing_is_junk():
    text = "To: SAMPLE DOCTOR\n0012 3345 9981\nFaxed on 7/16/2025"
    assert method.visual_fax_only(text) is not None
    page = method.PageInputs(text=text, pass_no=2, document_type="visual",
                             bert={"p_keep": 0.9, "p_junk": 0.1, "p_blank": 0.0})
    verdict = method.decide(page)
    assert verdict.code == method._junk_code("Others"), verdict.reason
    assert method.visual_fax_only("Echocardiogram report\nLV ejection fraction 55 percent") is None
    # 2026-12-31 (V6): any other visual page the route kept with text is asked the visual question.
    kept = _row(stats={"document_type": "visual", "visual": True}, rule="V6")
    case = llm_cases.detect(kept, text="scanned picture label", layout=None, previous_row=None, previous_layout=None,
                            next_row=None, headers=())
    assert case is not None and case.task == "bj_visual_unsure"


def test_a_document_information_page_is_main():
    text = ("Document Information\nPrimary Care Provider Sample Doc MD\nEncounter Providers\nEncounter Date\n"
            "Jun 16, 2025\nLegal Authenticator\nSample Nurse CNS")
    page = method.PageInputs(text=text, pass_no=2, document_type="printed",
                             bert={"p_keep": 0.2, "p_junk": 0.8, "p_blank": 0.0})
    verdict = method.decide(page)
    assert verdict.code == method.CODE_MAIN, verdict.reason
    assert method.LEGAL_AUTHENTICATOR.search(text)


def test_a_printed_by_stamp_alone_is_junk(monkeypatch):
    """2026-12-30 (user: "Printed by provider Credentials -> Junk"): not kept by S11 for its provider."""
    _keep(monkeypatch)
    full = BANNER + "\n" + BODY + "\n" + FOOTER
    rows = _short_run({1: full, 2: "Printed by: Sample Doc G. Example, MD 8/4/2025", 3: full})
    assert rows[2]["flag"] == "junk" and rows[2]["subtype"] == "Others", rows[2]["reason"]
    assert method.print_stamp_only("Printed by: Sample Doc, MD 8/4/2025")
    assert not method.print_stamp_only("Printed by: Sample Doc, MD\nAssessment: stable")


def test_a_record_request_invoice_asks_the_invoice_question_and_may_become_an_invoice(monkeypatch):
    """2026-12-30 (user: "to advantmed can be junk or invoice")."""
    text = ("INVOICE\nBill To: Sample Records Buyer\nInvoice for Medical Record Request\nInvoice # 1001 Invoice date: "
            "10/15/2025\nPayment due: 10/29/2025\nPaper/EMR copies 4 $36.00\nTotal Due $36.00\n"
            "Note: a non-refundable service fee applies to credit card payments.")
    row = _row("junk", "Record Request/Transmittal", rule="R4f")
    case = llm_cases.detect(row, text=text, layout=None, previous_row=None, previous_layout=None, next_row=None,
                            headers=())
    assert case is not None and case.task == "bj_invoice"
    kept = _llm_run(monkeypatch, row, {"verdict": "invoice", "invoice_date": None, "junk_subtype": None,
                                       "confidence": 0.95, "reason": "x"}, text=text)
    assert kept[2]["flag"] == "not_blank_junk" and kept[2]["invoice"] is True
    kept = _llm_run(monkeypatch, row, {"verdict": "main", "invoice_date": None, "junk_subtype": None,
                                       "confidence": 0.95, "reason": "x"}, text=text)
    assert kept[2]["method"] == "rejected"
