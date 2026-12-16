"""2026-12-16 (user: "Note Not Downloaded page which should be junked ... ignore signature rule"). Made up."""
from modules.blank_junk import method
from modules.blank_junk.classify import CODE_MAIN

LONG = "\n".join(["Clinic Progress Notes", "Patient: Placeholder DOB 01/01/1900", "Note not downloaded",
                  "Electronically signed by Placeholder MD on 01/01/2025"] + ["Facility address and phone line"] * 30)


def test_a_signed_long_placeholder_is_junk():
    inputs = method.PageInputs(text=LONG, pass_no=2, signed=True)
    inputs.bert = {"p_keep": 0.25, "p_junk": 0.71, "p_blank": 0.04}
    verdict = method.decide(inputs)
    assert verdict.code == method._junk_code("Others") and "placeholder for a note" in verdict.reason, verdict.reason


def test_not_when_the_model_does_not_lean_junk():
    """2026-12-16 (user: "To avoid false positive - Note not Downloaded and p(junk) > 50%")."""
    inputs = method.PageInputs(text=LONG, pass_no=2, signed=True)
    inputs.bert = {"p_keep": 0.7, "p_junk": 0.3, "p_blank": 0.0}
    assert "placeholder for a note" not in method.decide(inputs).reason


def test_never_sent_to_the_llm():
    from modules.blank_junk import llm_cases as lc

    row = {"flag": "junk", "subtype": "Others", "confidence": 0.9, "votes": {"stats": {"visual": True}},
           "reason": "R4g: placeholder for a note not in the chart ('Note not downloaded') -> Junk / Others"}
    assert lc.detect(row, text="x", layout=None, previous_row=None, previous_layout=None, next_row=None, headers=()) is None


def test_a_sentence_in_a_note_is_not_a_placeholder():
    line = "Echocardiogram report was not available at the time of this visit so we will obtain it from the cardiology office"
    assert method.placeholder_line(line) is None
    assert method.placeholder_line("Note not downloaded") == "Note not downloaded"


def test_other_wordings_of_the_placeholder():
    """2026-12-16 (user: "Note not downloaded page still not junked. check logic")."""
    for line in ("Document could not be downloaded", "Not Downloaded", "Unable to download note"):
        text = LONG.replace("Note not downloaded", line)
        inputs = method.PageInputs(text=text, pass_no=2, signed=True)
        inputs.bert = {"p_keep": 0.25, "p_junk": 0.71, "p_blank": 0.04}
        assert method.decide(inputs).rule == "R4g", line
    assert method.placeholder_line("Lab results not available at this time, will follow") is None
