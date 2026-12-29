"""2026-12-29 (user: "the cover pages should have been junked"; 57913236_48260707 page 25):
an EMR export's section dividers are covers. Made up text."""
from modules.blank_junk import method, stage

BANNER = ["Placeholder Clinic 01-01-2025 9:00 AM ET", "Placeholder, Patient (Id #000, dob: 01/01/1900)"]


def test_a_section_divider_title_over_a_blank_page_is_a_title_box():
    for title in ("Clinical Encounter Summaries", "Encounters and Procedures", "Encounter Documents", "Imaging Results"):
        lines = BANNER + [title]
        assert stage.title_box_page(lines, lines, "\n".join(lines), signed=False) == title, title
    under = BANNER + ["Lab Results", "Glucose 98 mg/dL"]
    assert stage.title_box_page(under, under, "\n".join(under), signed=False) is None


def test_a_section_divider_bar_is_an_emr_cover():
    for title in ("Encounters and Procedures", "Clinical Encounter Summaries", "Imaging Results"):
        page = "\n".join(BANNER + ["Encounters and Procedures", title, "Placeholder footer"])
        assert method.emr_document_cover(page), title
    note = "\n".join(BANNER + ["Encounters and Procedures", "Seen today for cough", "Lungs clear",
                               "Plan rest and fluids", "Follow up two weeks", "Placeholder footer"])
    assert method.emr_document_cover(note) is None



def test_a_view_original_link_is_a_stamp_not_content():
    """Page 36: the banner and "click here to view original file" only -- the link line is not the page's own words."""
    stamps = method.canon().ignore_lines
    assert any(p.search("click here to view original file") for p in stamps)
    assert not any(p.search("Patient seen today for cough") for p in stamps)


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


def test_an_empty_record_is_no_ground_to_unjunk():
    """68773375_56284569 p19: "Milestone Details | No Records Found" junked, the LLM unjunked it. Made up."""
    from modules.blank_junk import llm_cases as lc

    page = "Placeholder DOB 01/01/1900\nMilestone Details\nQuestion Value Comment\nNo Records Found\nPage 19 of 30"
    assert lc.empty_record_page(page)
    assert lc.empty_record_page("Short page", "a table stating 'No Records Found'")
    note = "Assessment and plan " * 30 + "\nAllergies: none recorded"
    assert not lc.empty_record_page(note)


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
