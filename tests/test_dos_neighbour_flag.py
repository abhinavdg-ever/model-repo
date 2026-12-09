"""D6 (2026-12-09, user: "if DOS extracted in a page marked Progress Note <> 2 neighboring Progress
Notes - then flag for LLM")."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.dos.dos_logic import neighbour_flags  # noqa: E402

PN = "Progress Note"


def _flags(dates, families=None):
    order = [f"{n}.jpg" for n in range(1, len(dates) + 1)]
    fams = {name: (families or {}).get(name, PN) for name in order}
    return neighbour_flags(order, dict(zip(order, dates)), fams, {name: 0.9 for name in order})


def test_a_note_page_whose_dos_differs_from_both_neighbours_is_flagged():
    out = _flags(["2025-11-03", "2025-11-19", "2025-11-03"])
    assert list(out) == ["2.jpg"] and out["2.jpg"]["code"] == "D6" and out["2.jpg"]["previous"] == "2025-11-03"


def test_differing_neighbours_flag_too_and_one_match_does_not():
    assert list(_flags(["2025-11-01", "2025-11-19", "2025-11-03"])) == ["2.jpg"]
    assert _flags(["2025-11-03", "2025-11-03", "2025-11-19"]) == {}


def test_only_between_two_progress_notes_with_a_dos():
    assert _flags(["2025-11-03", "2025-11-19", "2025-11-03"], {"3.jpg": "Lab Report"}) == {}
    assert _flags(["2025-11-03", "2025-11-19", None]) == {}
    assert _flags(["2025-11-03", None, "2025-11-03"]) == {}


def test_the_first_and_last_pages_have_no_two_neighbours():
    assert _flags(["2025-11-19", "2025-11-03"]) == {}
