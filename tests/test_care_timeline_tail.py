"""2026-12-13 (user: "Still marked junk"; 65242907_55368110 pages 32 and 52): a care timeline carried
over onto a short page is Main."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.blank_junk.stage import care_timeline_tail  # noqa: E402

PREVIOUS = """Jane Doe (MRN 000) DOB: 01/01/1990 Encounter Date: 06/08/2025
Electronically signed by A Therapist at 6/10/2025 3:06 PM
Admission (Discharged) on 6/8/2025 Note shared with patient
Care Timeline
06/08 Admitted 1820
Jane Doe (MRN 000) Printed by A Clerk at 5/15/2026 11:53 AM"""


def test_the_rest_of_the_previous_pages_timeline_is_main():
    page = ["Jane Doe (MRN 000) DOB: 01/01/1990 Encounter Date: 06/08/2025", "| 06/10 | Discharged 1612 |",
            "Jane Doe (MRN 000) Printed by A Clerk at 5/15/2026 11:53 AM"]
    assert care_timeline_tail(page, PREVIOUS) == "06/10 Discharged 1612"


def test_a_page_with_its_own_care_timeline_is_main():
    page = ["Care Timeline", "06/08 Admitted 1820", "06/10 Discharged 1612"]
    assert care_timeline_tail(page, "Patient seen today.\nPlan: follow up") is not None


def test_no_timeline_title_no_rule():
    assert care_timeline_tail(["06/10 Discharged 1612"], "Patient seen today.\nPlan: follow up") is None


def test_a_line_already_on_the_previous_page_does_not_count():
    assert care_timeline_tail(["06/08 Admitted 1820"], PREVIOUS) is None
