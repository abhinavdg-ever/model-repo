"""2026-12-16 (user: "Note Not Downloaded page which should be junked ... ignore signature rule"). Made up."""
from modules.blank_junk import method
from modules.blank_junk.classify import CODE_MAIN

LONG = "\n".join(["Clinic Progress Notes", "Patient: Placeholder DOB 01/01/1900", "Note not downloaded",
                  "Electronically signed by Placeholder MD on 01/01/2025"] + ["Facility address and phone line"] * 30)


def test_a_signed_long_placeholder_is_junk():
    inputs = method.PageInputs(text=LONG, pass_no=2, signed=True)
    inputs.bert = {"p_keep": 1.0, "p_junk": 0.0, "p_blank": 0.0}
    verdict = method.decide(inputs)
    assert verdict.code == method._junk_code("Others") and "placeholder for a note" in verdict.reason, verdict.reason


def test_a_sentence_in_a_note_is_not_a_placeholder():
    line = "Echocardiogram report was not available at the time of this visit so we will obtain it from the cardiology office"
    assert method.placeholder_line(line) is None
    assert method.placeholder_line("Note not downloaded") == "Note not downloaded"
