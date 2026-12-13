"""2026-12-13 (user: "if the Page Type matches with speciality then make it a partial match.. Opthamology
Note with Speciality Opthal"): a ground-truth label naming the page's specialty is a Partial."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))

from app.services.excel_compare.page_type_canon import specialty_partial  # noqa: E402


def test_the_label_naming_the_specialty_is_partial():
    assert specialty_partial("Opthamology Note", "Ophthalmology")
    assert specialty_partial("Ophthalmology Note", "Ophthalmology")
    assert specialty_partial("Cardiology Consult", "Cardiology")


def test_no_partial_for_other_or_no_specialty():
    assert not specialty_partial("Orthopedic Note", "Orthodontics")
    assert not specialty_partial("Ophthalmology Note", "General")
    assert not specialty_partial("Progress Note", "Ophthalmology")
    assert not specialty_partial("Ophthalmology Note", None or "")
