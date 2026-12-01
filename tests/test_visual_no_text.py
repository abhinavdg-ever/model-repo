"""2026-12-01 (user): a page stage 1 typed Visual with no OCR text is Junk -- pass 1 only, and final
there (pass 2 and Final OCR 2 skip it)."""
from __future__ import annotations

import modules.blank_junk.stage  # noqa: F401  (puts the blank / junk lib on sys.path)

import method  # noqa: E402


def _pass1(text: str, document_type: str = "visual", pass_no: int = 1):
    return method.decide(method.PageInputs(text=text, pass_no=pass_no, document_type=document_type))


def test_visual_page_with_no_text_is_junk_in_pass_1():
    for text in ("", "   \n", "| ~ -"):
        v = _pass1(text)
        assert v.code == method.CODE_OTHERS and v.reason.startswith("R2v"), (text, v.reason)


def test_near_misses():
    assert not _pass1("Growth chart 2 to 20 years").reason.startswith("R2v")  # text on it
    assert not _pass1("", document_type="printed").reason.startswith("R2v")  # not visual: R1c Blank
    assert not _pass1("", pass_no=2).reason.startswith("R2v")  # pass 1 only


def test_pass_1_locks_it(monkeypatch):
    from apps.worker.stages import _support
    import common.db as db

    monkeypatch.setattr(db, "non_printed_page_ids", lambda conn, chart_id: {1, 2})
    monkeypatch.setattr(db, "low_quality_page_ids", lambda conn, chart_id: set())
    monkeypatch.setattr(db, "get_blank_junk_flags", lambda conn, chart_id, pass_no: {1: "junk", 2: "junk", 3: "blank"})
    monkeypatch.setattr(db, "get_blank_junk_reasons", lambda conn, chart_id, pass_no: {
        1: "R2v visual page with no OCR text -> Junk / Others", 2: "R5 DistilBERT", 3: "R1 blank: no text"})
    assert _support.pass1_ruled_out(None, 7) == {1, 3}
