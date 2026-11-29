"""Item 4 (2026-11-29, user): a document details box (Document Name, Document Type, Provider,
Uploaded By, Document Date, Upload Date, Size) is a document cover sheet -> Junk / Cover Page; its
Provider field does not keep the page (S11 / S-K1)."""
from __future__ import annotations

import modules.blank_junk.stage as stage
from modules.blank_junk import method

HEADER = "Roe, Victor 03/16/1961 #HF52164"
FOOTER = "Roe, Victor DPM | 1355 North University Ave, Provo UT | Phone (801) 374-3010 Page {n} of 31"
BOX = ["Document Name: SAGIS RESULTS", "Document Type: Lab Result", "Provider: Jaramillo, Todd",
       "Uploaded By: Diers, Maddy", "Document Date: 06/16/2025", "Upload Date: 06/16/2025", "Size: 262.44 KB"]
NOTE = ["Lab Results", "WBC 6.2 x10(3)/mcL 4.5-11.0", "Hemoglobin 13.1 g/dL", "Platelets 250 x10(3)/mcL"]


def _verdict(page: list[str], *, provider=True):
    texts = {19: "\n".join([HEADER, *NOTE, FOOTER.format(n=19)]), 20: "\n".join([HEADER, *page, FOOTER.format(n=20)]),
             21: "\n".join([HEADER, *NOTE, FOOTER.format(n=21)])}
    inputs = {i: method.PageInputs(text="", pass_no=2) for i in texts}
    inputs[19].content_bottom = inputs[21].content_bottom = 0.9
    inputs[20].content_bottom, inputs[20].body_ink, inputs[20].provider = 0.2, False, provider
    engines = {i: {"docling": t} for i, t in texts.items()}
    return stage.short_verdict(20, texts=texts, inputs=inputs, around={20: (19, 21)}, headers={},
                               signed=set(), repeated=False, words=None, engine_texts=engines)


def test_upload_details_box_is_a_cover_page():
    out = _verdict(BOX)
    assert out["rule"] == "S1" and out["code"] == method.CODE_COVER_PAGE
    # Docling may read the box as one line.
    out = _verdict([" ".join(BOX)])
    assert out["rule"] == "S1" and out["code"] == method.CODE_COVER_PAGE
    assert "document name" in stage.cover_sheet_fields(BOX)


def test_provider_in_the_box_does_not_keep_the_page():
    # One extra own line stops S1; the box's Provider field still is no provider for S11.
    assert stage.provider_in_cover_box(BOX + ["See attached"])
    out = _verdict(BOX + ["See attached"])
    assert out is None or out["rule"] != "S11"


def test_a_provider_outside_a_box_still_keeps():
    # Near-miss: a provider named on a page with no details box keeps it (S11).
    assert not stage.provider_in_cover_box(["Provider: Jaramillo, Todd", "Follow up in two weeks"])
    out = _verdict(["Provider: Jaramillo, Todd", "Follow up in two weeks"])
    assert out["rule"] == "S11" and out["code"] == method.CODE_MAIN
