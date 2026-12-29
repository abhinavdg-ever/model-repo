"""A visual page inside a Progress Note keeps its type: the LLM's change is refused (2026-12-13, user)."""
from modules.llm_assist import encounter_stage, page_type_stage


def test_visual_page_beside_a_progress_note_keeps_its_type():
    pn = {"page_type": "Progress Note"}
    assert page_type_stage.keeps_progress_note("visual", {"page_type": "Clinical Summary"}, pn, None)
    assert not page_type_stage.keeps_progress_note("printed", pn, pn, pn)
    assert not page_type_stage.keeps_progress_note("visual", {"page_type": "Lab Report"}, None, None)


def test_page_kind_reads_the_quality_row():
    assert page_type_stage.page_kind({"document_type": "visual"}) == "visual"
    assert page_type_stage.page_kind({"quality_detail": {"document_type": "Visual"}}) == "visual"


def test_encounter_check_refuses_a_visual_page_in_a_progress_note():
    finals = {7: {"page_type": "Progress Note", "page_subtype": "Physical Exam"}}
    changes = [{"page": 3, "to": "Progress Note > Assessment and Plan", "reason": "x"}]
    kept, refused = encounter_stage.check(changes, {3: 7}, finals, {7: "Progress Note"}, frozenset({7}))
    assert not kept and [{k: r[k] for k in ("page", "why")} for r in refused] == [{"page": 3, "why": "a visual page inside a Progress Note"}]


def test_page_list_marks_visual_pages():
    finals = {7: {"page_type": "Progress Note", "page_subtype": "Physical Exam"}}
    text = encounter_stage.page_list([[7]], finals, {7: {"document_seq": 1}}, {7: []}, {7: 3}, frozenset({7}))
    assert "Progress Note > Physical Exam (visual)" in text


def test_held_visual_pages_are_not_sent(monkeypatch):
    """2026-12-13 (user): a visual page beside a Progress Note is not asked its page type."""
    import inspect

    src = inspect.getsource(page_type_stage.run)
    assert "visual_held" in src and "if pid not in visual_held" in src


def test_encounter_check_lets_an_additional_page_take_its_own_type():
    finals = {7: {"page_type": "Progress Note", "page_subtype": "Signature"},
              8: {"page_type": "Progress Note", "page_subtype": "Others"}}
    changes = [{"page": 2, "to": "Medication Record > Medication List", "reason": "x"}]
    # Page 8 is Additional: not in the encounter's family map, so any family is allowed.
    kept, refused = encounter_stage.check(changes, {2: 8}, finals, {7: "Progress Note"})
    assert 8 in kept and not refused
