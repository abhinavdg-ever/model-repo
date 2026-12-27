"""2026-12-27 (user; chart 56173906_50752705 page 7): a page that is only the neighbour's running
header still goes to the short-page rules when that header ends past the top band (28% down) or a
stray mark leaves ink in the body -- S6 junks it. A page with a line of its own, or signed, does not."""
from __future__ import annotations

import modules.blank_junk.stage as stage
from modules.blank_junk import method

HEADER = ["Dr. Sample Provider", "General Practice", "1 Main Street, Sample Town 00000",
          "State Lic.: 00000 Phone: 000-000-0000 NPI: 0000000000",
          "Name: Patient Sample DOB: 01/01/1950 MR #: 000000 Age: 70Y",
          "Sex: Female Insurance Co.: SAMPLE MEDICARE Subscriber ID: X000000",
          "Visit Date: 10/16/2025 Visit Type: Consultation Next Appt: 10/16/2025"]
NOTE = ["LAB ORDER", "CBC with differential", "Lipid panel", "Metabolic panel, Comprehensive",
        "RADIOLOGY ORDER", "Abdomino pelvic CT scan with contrast",
        "Electronically signed by Sample Provider on 10/16/2025"]


def _verdict(page: list[str], *, signed=(), next_page=None):
    texts = {6: "\n".join(["Pages 6 of 7"] + HEADER + NOTE), 7: "\n".join(page),
             8: "\n".join(next_page or (["Pages 1 of 6"] + HEADER + ["COMPLAINTS/HPI", "Follow up visit"]))}
    inputs = {i: method.PageInputs(text="", pass_no=2) for i in texts}
    for i in texts:
        inputs[i].content_bottom = 0.9
    # Page 7: the header ends at 28% and a stray mark puts ink in the body -- not short by position.
    inputs[7].content_bottom, inputs[7].body_ink, inputs[7].hw_area_pct = 0.28, True, 4.6
    engines = {i: {"docling": t} for i, t in texts.items()}
    return stage.short_verdict(7, texts=texts, inputs=inputs, around={7: (6, 8)}, headers={},
                               signed=set(signed), repeated=False, words=None, engine_texts=engines)


def test_header_only_page_is_junk_even_when_tall_with_stray_ink():
    out = _verdict(["Pages 7 of 7"] + HEADER)
    assert out is not None and out["code"] == stage.CODE_OTHERS


def test_a_line_of_its_own_keeps_the_old_route():
    assert _verdict(["Pages 7 of 7"] + HEADER + ["Patient reports chest pain since Monday"]) is None


def test_signed_page_keeps_the_old_route():
    assert _verdict(["Pages 7 of 7"] + HEADER, signed={7}) is None


def test_header_only_helper():
    texts = {1: "\n".join(HEADER + NOTE), 2: "\n".join(HEADER)}
    assert stage.header_only(2, texts=texts, around={2: (1, None)}, signed=set())
    assert not stage.header_only(2, texts={1: "\n".join(NOTE), 2: texts[2]}, around={2: (1, None)}, signed=set())
