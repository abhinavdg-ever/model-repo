"""2027-01-01 (user): a cumulative lab table prints "Collection Date" with one date per column; the LLM's proof
"Collection Date: <date>" is on the page when one line holds the key and the date."""
from modules.llm_assist.stage import dos_proof_missing

PAGE = "\n".join([
    "Lab Header Line", "Patient block", "Results",
    "Collection Date | 12/18/2024 | 01/13/2025 | 04/23/2024",
    "GLUCOSE | 90 | 95 | 88", "SODIUM | 140 | 139 | 141", "POTASSIUM | 4.1 | 4.0 | 4.2",
    "Footer line", "Page 8 of 30",
])


def test_a_table_row_proves_a_rebuilt_key_date_quote():
    found = {"proof": {"key": "Collection Date", "line": "Collection Date: 01/13/2025"}}
    assert dos_proof_missing(found, "2025-01-13", None, PAGE) is None


def test_a_date_the_row_does_not_hold_is_still_refused():
    found = {"proof": {"key": "Collection Date", "line": "Collection Date: 02/02/2025"}}
    assert dos_proof_missing(found, "2025-02-02", None, PAGE) == "the proof line is not on the page"
