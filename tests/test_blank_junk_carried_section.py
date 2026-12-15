"""2026-12-15 (user): a short page that runs on the previous page's last box -- one line of a Care Timeline
("Trauma Documentation End") or of Visit Diagnoses -- is Main, even when its words are all on the previous
page. Made-up text."""
from __future__ import annotations

import modules.blank_junk.stage as stage
from modules.blank_junk import method

BANNER = "Doe Jane (MRN 000) DOB: 01/01/1950 Encounter Date: 09/18/2025"
FOOTER = "Doe Jane (MRN 000) Printed by Clerk at 5/14/2026 8:32 AM"


def _verdict(previous: list[str], page: list[str]):
    texts = {19: "\n".join([BANNER, *previous, FOOTER]), 20: "\n".join([BANNER, *page, FOOTER]),
             21: "\n".join(["Other Clinic", "Progress Note", "History of present illness and exam today"])}
    inputs = {i: method.PageInputs(text="", pass_no=2) for i in texts}
    inputs[19].content_bottom = inputs[21].content_bottom = 0.9
    inputs[20].content_bottom, inputs[20].body_ink = 0.2, False
    engines = {i: {"docling": t} for i, t in texts.items()}
    return stage.short_verdict(20, texts=texts, inputs=inputs, around={20: (19, 21)}, headers={},
                               signed=set(), repeated=False, words=None, engine_texts=engines)


def test_one_care_timeline_line_carried_over_is_main():
    previous = ["Clinical Impressions", "Closed head injury", "Care Timeline", "1500 Arrived",
                "1515 Trauma Documentation Start", "2047 Discharged"]
    out = _verdict(previous, ["Trauma Documentation End"])
    assert out["code"] == method.CODE_MAIN and out["rule"] == "S7", out  # S1 is shown as S7 "carries the previous section"


def test_nothing_of_its_own_is_not_carried():
    previous = ["Care Timeline", "1500 Arrived", "2047 Discharged"]
    out = _verdict(previous, [])
    assert out["rule"] != "S7"
