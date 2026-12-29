"""2026-12-29 (user): blank / junk -- the LLM questions for kept short, unreadable and unsure pages; the lab title rule.
Made up text."""
from modules.blank_junk import method

def test_a_kept_short_page_asks_the_cover_question_with_both_neighbours():
    """2026-12-29 (user: "Short page No - Send previous and next pages too.. Ask if it is cover")."""
    from modules.blank_junk import llm_cases as lc

    row = {"flag": "not_blank_junk", "confidence": 0.8, "votes": {"is_short": True, "short_rule": "S14", "stats": {}}}
    case = lc.detect(row, text="x", layout=None, previous_row=None, previous_layout=None, next_row=None, headers=())
    assert case.task == "bj_short_kept"
    sid, facts, sends = lc.scenario_facts(case, row, None, None)
    assert sid == "bj.short_kept" and sends == ("previous", "this", "next") and facts["next_verdict"].startswith("none")
    assert lc.checked("bj_short_kept", {"verdict": "junk", "confidence": 0.95})["junk_subtype"] == "Cover Page"
    assert lc.checked("bj_short_kept", {"verdict": "main", "confidence": 0.95})["flag"] == "not_blank_junk"
    long_row = {**row, "votes": {"stats": {}}}
    assert lc.detect(long_row, text="x", layout=None, previous_row=None, previous_layout=None, next_row=None,
                     headers=()) is None


def test_an_unreadable_junked_page_goes_to_the_llm():
    """2026-12-29 (user: "Non readable Junk Page ... ensure this is also sent to LLM")."""
    from modules.blank_junk import llm_cases as lc

    def go(rate):
        row = {"flag": "junk", "subtype": "Others", "confidence": 0.8, "votes": {"stats": {"ocr_match_rate": rate}}}
        return lc.detect(row, text="x", layout=None, previous_row=None, previous_layout=None, next_row=None, headers=())
    case = go(0.39)
    assert case.task == "bj_unreadable_junked"
    row = {"flag": "junk", "votes": {"stats": {"ocr_match_rate": 0.39, "words": 40}}}
    sid, facts, sends = lc.scenario_facts(case, row, None, None)
    assert sid == "bj.unreadable_junked" and facts["match"] == "39%" and sends == ("this",)
    assert go(0.80) is None and go(None) is None


def test_a_lab_results_title_with_values_is_a_lab_page():
    """65330264_55449229 page 55: "Lab Results (continued)" over a table of values only. Made up."""
    lab = method.PageInputs(text="Placeholder (MRN 000) Lab Results ( continued)\n05/20/25\n197\n42\n100\n0.9\nPage 3 of 5",
                            pass_no=2)
    assert method.lab_result_words(lab)
    assert method.lab_result_words(method.PageInputs(text="Lab Results\nsee attached", pass_no=2)) is None


def test_a_low_confidence_page_goes_with_both_neighbours():
    """2026-12-29 (user: "Low confidence Blank Junk isn't sent to LLM?"; a kept page at 30%)."""
    from modules.blank_junk import llm_cases as lc

    def go(conf, flag="not_blank_junk"):
        row = {"flag": flag, "confidence": conf, "votes": {"stats": {}}}
        return lc.detect(row, text="LABEL 0000", layout=None, previous_row=None, previous_layout=None, next_row=None,
                         headers=())
    case = go(0.30)
    assert case.task == "bj_unsure" and case.values["few_words"]
    assert lc.scenario_facts(case, {"flag": "not_blank_junk", "confidence": 0.3, "votes": {}}, None, None)[2] == \
        ("previous", "this", "next")
    assert go(0.80) is None


def test_the_stored_reason_carries_the_model_chances():
    """2026-12-29 (user: "Debug Tab - Add blank Junk Reasoning too please! With model Details")."""
    from modules.blank_junk.stage import reason_with_model

    votes = {"bert": {"p_keep": 0.85, "p_junk": 0.12, "p_blank": 0.02, "label": "JUNK_OTHERS"}}
    assert reason_with_model("G3: signed -> Main", votes) == \
        "G3: signed -> Main | model: keep 85% / junk 12% / blank 2% (JUNK_OTHERS)"
    assert reason_with_model("R1: blank", {"bert": {"note": "unavailable"}}) == "R1: blank"
