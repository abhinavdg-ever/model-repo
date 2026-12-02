"""U1 (2026-11-29, user): pass 2 undoes pass 1's Blank / Junk on a signed page -- a sign-off phrase
on a line of its own (not the previous / next page's), or a handwritten region plus a sign-off word."""
from __future__ import annotations

import modules.blank_junk.stage as stage  # noqa: F401  — puts the blank_junk lib on sys.path

import method  # noqa: E402

HEADER = "Doe Jane DOB: 01/02/1950 (12345) Page {n} of 4"


def _texts(page4_docling: str, *, footer: str = "", tess: str = "") -> dict[int, dict[str, str]]:
    note = "Progress Note\nAssessment: stable\nPlan: follow up in 3 months"
    return {
        3: {"docling": f"{HEADER.format(n=3)}\n{note}\n{footer}".strip(), "tesseract": HEADER.format(n=3)},
        4: {"docling": page4_docling, "tesseract": tess or HEADER.format(n=4)},
        5: {"docling": f"{HEADER.format(n=1)}\n{note}\n{footer}".strip(), "tesseract": HEADER.format(n=1)},
    }


def test_signed_page_is_undone():
    # Page 4's shape: Tesseract read only the patient header; Docling reads "Signed" on its own line.
    texts = _texts(f"{HEADER.format(n=4)}\nSigned\nElectronically signed on 6/30/2025 at 10:16 AM")
    hit = stage.signed_undo(4, engine_texts=texts, neighbours=stage.text_neighbours([3, 4, 5], 4, texts),
                            hw_area_pct=None)
    assert hit is not None and hit["condition"] == "a" and hit["engine"] == "docling"
    row = stage.undo_row({"id": 4, "page_name": "4.png", "page_number": 4}, {**hit, "undid": "R1d"})
    assert row["code"] == method.CODE_MAIN and row["confidence"] == 0.80
    assert row["reason"].startswith("pass1_undone_signed: R1d undone")
    assert row["votes"]["review_required"] is True and row["votes"]["rule"] == "U1"


def test_running_signed_footer_does_not_undo():
    # Near-miss: the "Electronically signed by ..." footer is on both neighbours too.
    footer = "Electronically signed by Peter Hale MD"
    texts = _texts(f"{HEADER.format(n=4)}\n{footer}", footer=footer)
    assert stage.signed_undo(4, engine_texts=texts, neighbours=[3, 5], hw_area_pct=None) is None


def test_handwriting_and_a_sign_off_word_anywhere():
    footer = "Electronically signed by Peter Hale MD"
    texts = _texts(f"{HEADER.format(n=4)}\n{footer}", footer=footer)
    # (b): the same repeated footer, but stage 1 found a handwritten region -> undone.
    hit = stage.signed_undo(4, engine_texts=texts, neighbours=[3, 5], hw_area_pct=2.5)
    assert hit is not None and hit["condition"] == "b" and hit["handwritten_area_pct"] == 2.5
    # Handwriting alone, no sign-off word anywhere: stays locked.
    plain = _texts(HEADER.format(n=4))
    assert stage.signed_undo(4, engine_texts=plain, neighbours=[3, 5], hw_area_pct=2.5) is None


def test_sign_off_words_are_whole_words():
    assert method.sign_off_word("Co-Signed by Dr Roe") and method.sign_off_word("e signed")
    assert method.sign_off_word("Attested by: Roe")
    assert method.sign_off_word("Assigned to clinic") is None and method.sign_off_word("designed") is None


def test_summary_names_the_undone_rule():
    entry = stage._pass_entry(stage.undo_row({"id": 4, "page_name": "4.png", "page_number": 4},
                                             {"condition": "a", "engine": "docling", "phrase": "signed",
                                              "undid": "R1d"}), 2)
    assert entry["rule"] == "U1" and entry["route"] == "pass-1 undo"
    rows = stage._summary_rows({"4.png": {"page_number": 4, "pass_2": entry,
                                          "final": {"decision": "Main", "rule": "U1", "pass": 2,
                                                    "confidence": 0.8, "why": entry["why"]}}})
    assert rows[0]["status"] == "Kept (content page)" and rows[0]["undid"] == "R1d"
    assert rows[0]["rule_meaning"] == method.CHECK_NAMES["U1"]


def test_continuity_reads_undone_pages(monkeypatch):
    from apps.worker.stages import _support

    monkeypatch.setattr("common.db.get_blank_junk_reasons",
                        lambda conn, chart_id, pass_no: {4: "pass1_undone_signed: R1d undone", 5: "R5 keep"})
    assert _support.pass2_undone_ids(None, 1) == {4}


# --- item 2: the pass-1 guard ------------------------------------------------------------------------

def _pass1(text: str, hw=None):
    return method.decide(method.PageInputs(text=text, pass_no=1, document_type="printed", hw_area_pct=hw,
                                           edge_lines={"top": 1, "bottom": 0, "body_ink": False}))


def test_pass1_guard_handwriting_stops_r1d():
    header = HEADER.format(n=4)
    assert _pass1(header).code == method.CODE_BLANK  # near-miss: no handwriting, no sign-off -> R1d
    guarded = _pass1(header, hw=1.2)
    assert guarded.code == method.CODE_MAIN and guarded.votes["pass1_signed_guard"] == "handwriting 1.2%"


def test_pass1_guard_sign_off_word_stops_blank_rules():
    assert _pass1(f"{HEADER.format(n=4)}\nSigned").code == method.CODE_MAIN
    # R2b (End of Report) and R1e (the word 'blank') are guarded too.
    assert _pass1("End of Report\nElectronically signed").code == method.CODE_MAIN
    assert _pass1("End of Report").code != method.CODE_MAIN
    assert _pass1("blank page\nsignature").code == method.CODE_MAIN


def test_kv_signed_blank_page_is_undone():
    # 2026-12-02 (user): Tesseract read nothing and no OCR read the sign-off word, but Key/Value
    # Extract found the signature: (c) undoes pass 1's Blank.
    texts = _texts(f"{HEADER.format(n=4)}\nJohn Roe on 5/29/2026 at 10:16 AM")
    args = dict(engine_texts=texts, neighbours=stage.text_neighbours([3, 4, 5], 4, texts), hw_area_pct=None)
    assert stage.signed_undo(4, **args) is None
    hit = stage.signed_undo(4, **args, kv_signed_blank=True)
    assert hit == {"condition": "c", "engine": "kv_extract", "phrase": "signature present"}
    row = stage.undo_row({"id": 4, "page_name": "4.png", "page_number": 4}, {**hit, "undid": "R1"})
    assert row["code"] == method.CODE_MAIN and "Key/Value Extract found signed" in row["reason"]
