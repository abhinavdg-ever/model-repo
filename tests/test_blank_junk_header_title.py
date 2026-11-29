"""Item 3 (2026-11-29, user): fuzzy line matching on the short page, and S-A9 'header plus a title'
(check S17): the neighbour's header block plus one title bar -> Junk / Others."""
from __future__ import annotations

import modules.blank_junk.stage as stage
from modules.blank_junk import method

HEADER = ["Dignity Health Ahwatukee Urgent Care", "4545 E Chandler Blvd Phoenix AZ 85044",
          "Facility Phone (480) 728-4000", "NAME: Davis Ward Stephen DOB: 04/05/1947 Age: 66 years Sex: F",
          "MRN: 5817081 Acct: 84021092073 Admit Date: 2/14/2025", "Pt Loc: AUC UC Physician:"]
NOTE = ["Admit, Discharge, Transfer Forms", "Document Name: UC Discharge Note - Text",
        "Result Status: Auth (Verified)", "UC Discharge Note Entered On 02/14/2025 10:09 MST",
        "Discharge Disposition: Home", "Discharge Vital Signs: N/A"]


def _verdict(page: list[str], *, hw=None, signed=()):
    texts = {20: "\n".join(HEADER + NOTE), 21: "\n".join(page), 22: "\n".join(HEADER + NOTE)}
    inputs = {i: method.PageInputs(text="", pass_no=2) for i in texts}
    inputs[20].content_bottom = inputs[22].content_bottom = 0.9
    inputs[21].content_bottom, inputs[21].body_ink, inputs[21].hw_area_pct = 0.2, False, hw
    engines = {i: {"docling": t} for i, t in texts.items()}
    return stage.short_verdict(21, texts=texts, inputs=inputs, around={21: (20, 22)}, headers={},
                               signed=set(signed), repeated=False, words=None, engine_texts=engines)


def test_header_plus_title_is_junk_others():
    out = _verdict(HEADER + ["Scanned Administrative Forms"])
    assert out["rule"] == "S17" and out["code"] == stage.CODE_OTHERS
    # Nothing after the header at all: the same rule (or S6, which runs first).
    assert _verdict(HEADER)["code"] == stage.CODE_OTHERS


def test_ocr_noisy_header_still_counts_as_shared():
    noisy = ["Dignity Hea1th Ahwatukee Urgent Care", "4545 E Chandler Blvd Phoenix AZ 85O44",
             "Facility Phone (480) 728-4000", "NAME: Davis Ward Stephen DOB: 04/05/1947 Age: 66 years Sex: F",
             "MRN: 5817081 Acct: 84021092073 Admit Date: 2/14/2025", "Pt Loc: AUC UC Physlcian:"]
    out = _verdict(noisy + ["Scanned Administrative Forms"])
    assert out["rule"] == "S17" and out["code"] == stage.CODE_OTHERS
    assert stage._line_on(stage._line_key("Dignity Hea1th Ahwatukee Urgent Care"),
                          {stage._line_key("Dignity Health Ahwatukee Urgent Care")})


def test_header_title_and_note_lines_do_not_fire():
    # Near-miss: two more lines of note text after the title.
    out = _verdict(HEADER + ["Scanned Administrative Forms", "Patient seen for cough and fever",
                             "Chest clear, follow up in a week"])
    assert out is None or out["rule"] != "S17"


def test_title_rules():
    assert stage.header_title_line("Scanned Administrative Forms")
    assert not stage.header_title_line("Discharge Summary")               # clinical term
    assert not stage.header_title_line("Signed Forms")                    # sign-off word
    assert not stage.header_title_line("Forms 2025")                      # a number
    assert not stage.header_title_line("Scanned forms received from the clinic today")  # too long / case
    # Its own signature, or a handwritten region, keeps the S17 rule away.
    assert (_verdict(HEADER + ["Scanned Administrative Forms"], hw=3.0) or {}).get("rule") != "S17"
    assert (_verdict(HEADER + ["Scanned Administrative Forms"], signed={21}) or {}).get("rule") != "S17"


def test_title_is_not_a_more_specific_rule():
    assert not stage.header_title_line("End Of Report")
    assert not stage.header_title_line("Continued On Next Page")
