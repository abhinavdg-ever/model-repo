"""2026-12-16 (user: "in an encounter - only 1st note is coming discharge summary and rest is coming as progress note.
then can we like keep like progress notes in final? and force LLM check?"; "Rest is coming majority progress note
(>70%)"). Made up."""
from modules.imaging_final.stage import keep_progress_notes_under_ds_head


def _chart(rest_types):
    pages = [{"id": i, "page_number": i} for i in range(1, len(rest_types) + 2)]
    own = {1: ("Discharge Summary", "Discharge Summary")}
    own.update({i + 2: (t, t) for i, t in enumerate(rest_types)})
    classification = {pid: {"page_type": t, "page_subtype": s} for pid, (t, s) in own.items()}
    rows = {pid: {"page_type": "Discharge Summary", "page_subtype": "Discharge Summary", "document_seq": 1,
                  "blank_junk_flag": "not_blank_junk"} for pid in own}
    return rows, pages, classification


def test_mostly_progress_notes_keep_their_type_and_go_to_the_llm():
    rows, pages, classification = _chart(["Progress Note"] * 8 + ["Lab Report"])
    assert keep_progress_notes_under_ds_head(rows, pages, classification) == 10
    assert rows[2]["page_type"] == "Progress Note" and rows[2]["continuation_rule"] == "progress_note_kept"
    # 2026-12-16 (user: "better all are made Progress notes"): the head and the lab page too.
    assert rows[1]["page_type"] == "Progress Note" and rows[10]["page_type"] == "Progress Note"
    assert rows[1]["codability"] == "Codable"


def test_not_when_70_percent_or_less():
    rows, pages, classification = _chart(["Progress Note"] * 7 + ["Lab Report"] * 3)
    assert keep_progress_notes_under_ds_head(rows, pages, classification) == 0
