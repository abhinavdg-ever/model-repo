"""2026-12-09 (user): a lab page after an unsigned Progress Note page with the same note title stays in
the note (imaging_final/lab_in_note.py)."""
from modules.imaging_final import lab_in_note

HEAD = "Patient Name: X\nMRN: 1\nED Note - Physician\n"


def _row(page_type, subtype="Others", signed=False, dos=None, flag="not_blank_junk"):
    return {"page_type": page_type, "page_subtype": subtype, "codability": "Non-Codable" if page_type == "Lab Report" else "Codable",
            "signature_present": signed, "dos_from": dos, "blank_junk_flag": flag}


def test_lab_pages_follow_an_unsigned_note_until_a_signature():
    rows = {1: _row("Progress Note", "Lab and Imaging Results"), 2: _row("Lab Report", dos="2025-11-22"),
            3: _row("Lab Report", signed=True), 4: _row("Lab Report")}
    texts = {pid: HEAD + "Sodium 140" for pid in rows}
    assert lab_in_note.apply(rows, [1, 2, 3, 4], texts) == 2
    assert rows[2]["page_type"] == "Progress Note" and rows[2]["page_subtype"] == "Lab and Imaging Results"
    assert rows[2]["codability"] == "Codable" and rows[3]["page_type"] == "Progress Note"
    assert rows[4]["page_type"] == "Lab Report"  # page 3 is signed: the note ended


def test_no_move_without_the_same_title_or_with_another_date_or_after_a_signed_note():
    texts = {1: HEAD, 2: "Quest Diagnostics\nLab Report\n"}
    rows = {1: _row("Progress Note"), 2: _row("Lab Report")}
    assert lab_in_note.apply(rows, [1, 2], texts) == 0
    texts = {1: HEAD, 2: HEAD}
    rows = {1: _row("Progress Note", dos="2025-01-01"), 2: _row("Lab Report", dos="2025-02-01")}
    assert lab_in_note.apply(rows, [1, 2], texts) == 0
    rows = {1: _row("Progress Note", signed=True), 2: _row("Lab Report")}
    assert lab_in_note.apply(rows, [1, 2], texts) == 0


def test_junk_pages_between_are_skipped():
    rows = {1: _row("Progress Note"), 2: _row("Others", flag="junk"), 3: _row("Lab Report")}
    texts = {1: HEAD, 2: "", 3: HEAD}
    assert lab_in_note.apply(rows, [1, 2, 3], texts) == 1
