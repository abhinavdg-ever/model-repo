"""2026-12-01 (user): a page stage 1 typed Visual with no OCR text is Junk (R2v; pass 1 until
2026-12-06, the one blank / junk pass since)."""
from __future__ import annotations

import modules.blank_junk.stage  # noqa: F401  (puts the blank / junk lib on sys.path)

import method  # noqa: E402


def _pass1(text: str, document_type: str = "visual", pass_no: int = 2):
    return method.decide(method.PageInputs(text=text, pass_no=pass_no, document_type=document_type))


def test_visual_page_with_no_text_is_junk_in_pass_1():
    for text in ("", "   \n", "| ~ -"):
        v = _pass1(text)
        assert v.code == method.CODE_OTHERS and v.reason.startswith("R2v"), (text, v.reason)


def test_near_misses():
    assert not _pass1("Growth chart 2 to 20 years").reason.startswith("R2v")  # text on it
    assert not _pass1("", document_type="printed").reason.startswith("R2v")  # not visual: R1c Blank
