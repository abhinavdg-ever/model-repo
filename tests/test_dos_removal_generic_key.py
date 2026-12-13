"""2026-12-13 (user: 67997047_56076845 page 6, "Date from OD/OS random LLM not able to overturn"; "Date in
the footer and all may still be service date. So tell it like Date in middle of a table isn't"): a bare
"Date" inside a table is no date-of-service proof, so the LLM may remove that date; a bare "Date" in a
header or footer, alone, or a specific key still keeps it."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist.stage import dos_removal_refused  # noqa: E402

TOP = ["Eye Clinic", "Patient Page", "Date of Birth: 07/16/2000"]
TABLE = ["OD Axis 18", "Type Distance", "Date Read 9/7/2022", "OS Sphere -1.25", "Cylinder +0.25",
         "Date 11/14/2025", "Manifest Refraction", "OD Sphere -2.25", "Date 11/14/2025", "Keratometry",
         "Date 2/24/2021", "Axis 174"]
BOTTOM = ["Page 6 of 16", "Printed by clinic"]


def test_a_bare_date_in_the_middle_of_a_table_does_not_block_removal():
    assert dos_removal_refused("2025-11-14", "\n".join(TOP + TABLE + BOTTOM)) is None


def test_a_bare_date_in_the_footer_still_blocks_removal():
    page = "\n".join(TOP + TABLE + ["Seen today", "Date: 12/01/2025"])
    assert dos_removal_refused("2025-12-01", page) is not None


def test_a_single_bare_date_still_blocks_removal():
    page = "\n".join(TOP + ["Assessment", "Plan", "Date 11/14/2025", "Follow up", "More text"] + BOTTOM)
    assert dos_removal_refused("2025-11-14", page) is not None


def test_a_date_of_service_key_still_blocks_removal():
    page = "\n".join(TOP + TABLE[:5] + ["Date of Service: 11/14/2025"] + TABLE[5:] + BOTTOM)
    assert dos_removal_refused("2025-11-14", page) is not None
