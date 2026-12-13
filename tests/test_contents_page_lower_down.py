"""2026-12-13 (user; 65308488_55449263 page 1): a fax cover letter whose lower half is "Interactive
Patient Chart Contents:" and a long dated list is a contents page (Junk / Others)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.blank_junk.method import index_page  # noqa: E402

LETTER = """Family Healthcare
Dr A, DO Dr B, MD
100 Main Street, Town, OH 00000
Office: 000-000-0000 Fax: 000-000-0000
May 28, 2026
Risk Adjustment
Fax: 000-000-0000
Re: Jane Doe (DOB: 01/01/1950)
Subject: Records
(No Message Body)
Sent by A Clerk on 05/28/2026 11:22 am
Note: interactive patient chart available online
To accompany this letter, A Clerk has prepared an interactive patient chart for you to view
online. Anyone in your practice can access the chart following the instructions below:
1. Go to the portal
2. Enter this Reference Code: XXX-XXX
Interactive Patient Chart Contents:
Clinical Profile: Allergies, Drug Intolerances, Problem List, History, Permanent Rx Meds
01/30/2025 Office Visit Note cc: Annual Medical Physical
05/07/2025 Office Visit Note 1. Hospital F/u
07/24/2025 Office Visit Note cc: HTN
12/29/2025 Office Visit Note cc: Acute URI
05/07/2025 Laboratory Report Basic metabolic profile
05/07/2025 Laboratory Report Cbc w/diff
12/29/2025 Laboratory Report Lipid profile
12/29/2025 Laboratory Report Ferritin
12/29/2025 Laboratory Report Vitamin b12
12/29/2025 Laboratory Report Iron
12/29/2025 Imaging Report Chest pa and lateral
Replies not included
Sent by Dr A, DO on May 28, 2026
Page 1 of 34"""


def test_a_long_list_under_a_lower_contents_title_is_a_contents_page():
    assert "a long list" in (index_page(LETTER) or "")


def test_a_short_list_lower_down_is_not():
    short = "\n".join(LETTER.splitlines()[:21]) + "\nReplies not included"
    assert index_page(short) is None


def test_body_mass_index_never_counts():
    vitals = "Vitals\nBody Mass Index\nWeight 180\nHeight 70\nBP 120 80\nPulse 72"
    assert index_page(vitals) is None


def test_a_note_with_content_after_a_contents_line_is_not():
    note = "\n".join(["Progress Note", "Patient doing well today with no new complaints"] * 6
                     + ["Patient Chart Contents:"]
                     + ["The patient reports mild pain in the left knee after walking"] * 6
                     + ["01/02/2025 follow up"] * 3)
    assert index_page(note) is None
