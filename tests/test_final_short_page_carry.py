"""2026-12-15 (user: "a short page non junked the page type - same as last page in Final")."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.imaging_final import stage  # noqa: E402


def test_a_kept_short_page_takes_the_previous_main_pages_type():
    pages = [{"id": i, "page_number": i, "page_name": f"{i}.png"} for i in (1, 2, 3, 4)]
    rows = {
        1: {"blank_junk_flag": "not_blank_junk", "page_type": "Progress Note", "page_subtype": "Visit Diagnosis",
            "codability": "Codable", "classification_category": "C"},
        2: {"blank_junk_flag": "junk", "page_type": "Others", "page_subtype": "Others", "codability": "Non-Codable"},
        3: {"blank_junk_flag": "not_blank_junk", "page_type": "Others", "page_subtype": "Others",
            "codability": "Non-Codable"},
        4: {"blank_junk_flag": "not_blank_junk", "page_type": "Lab Report", "page_subtype": "Others",
            "codability": "Codable"},
    }
    assert stage.carry_short_pages(rows, pages, {"2.png", "3.png"}, {}) == 1
    assert rows[3]["page_type"] == "Progress Note" and rows[3]["page_subtype"] == "Visit Diagnosis"
    assert rows[3]["codability"] == "Codable" and rows[3]["page_type_source"] == "continuation"
    assert rows[3]["continuation_rule"] == stage.SHORT_CARRY
    assert rows[2]["page_type"] == "Others"   # junk stays
    assert rows[4]["page_type"] == "Lab Report"  # not short


def test_a_short_page_that_starts_a_document_keeps_its_own_type():
    # 2026-12-16 (user; 52745472_45728400): page 2 ends the first encounter, page 3 starts the next one.
    pages = [{"id": i, "page_number": i, "page_name": f"{i}.png"} for i in (1, 2, 3, 4)]
    rows = {
        1: {"blank_junk_flag": "not_blank_junk", "page_type": "Procedure Note", "page_subtype": "Therapy Session",
            "codability": "Codable", "document_seq": 1},
        2: {"blank_junk_flag": "not_blank_junk", "page_type": "Progress Note", "page_subtype": "Visit Diagnosis",
            "codability": "Codable", "document_seq": 1},
        3: {"blank_junk_flag": "not_blank_junk", "page_type": "Progress Note", "page_subtype": "Assessment and Plan",
            "codability": "Codable", "document_seq": 2},
        4: {"blank_junk_flag": "not_blank_junk", "page_type": "Others", "page_subtype": "Others",
            "codability": "Non-Codable", "document_seq": 2},
    }
    assert stage.carry_short_pages(rows, pages, {"2.png", "3.png", "4.png"}, {}) == 2
    assert rows[2]["page_type"] == "Procedure Note"            # same document: carried
    assert rows[3]["page_type"] == "Progress Note"             # starts document 2: its own
    assert rows[4]["page_type"] == "Progress Note" and rows[4]["page_subtype"] == "Assessment and Plan"
