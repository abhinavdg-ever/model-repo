"""Chart codability (2026-12-05, user): first Demographics page Codable, visual EKG Non-Codable,
no provider signature in Final on a Non-Codable page."""
from __future__ import annotations

from modules.imaging_final import chart_codability as cc


def _row(page_type, subtype, codability, **extra):
    return {"page_type": page_type, "page_subtype": subtype, "codability": codability, "blank_junk_flag": None,
            "signature_present": True, "provider_name": "Dr A", "provider_credentials": "MD",
            "confidences": {"codability": 0.8, "provider": 0.95}, **extra}


def test_only_the_first_demographics_page_is_codable():
    rows = {1: _row("Demographics", "Face Sheet", "Non-Codable"), 2: _row("Demographics", "Patient Information", "Non-Codable"),
            3: _row("Demographics", "Others", "Codable")}
    rows[0] = _row("Demographics", "Others", "Non-Codable", blank_junk_flag="junk")
    cc.apply(rows, [0, 1, 2, 3], {})
    assert [rows[i]["codability"] for i in (1, 2, 3)] == ["Codable", "Non-Codable", "Non-Codable"]


def test_a_visual_ekg_is_non_codable_and_a_text_report_keeps_its_codability():
    rows = {1: _row("Diagnostic Report", "Electrocardiogram (EKG/ECG) Report", "Codable"),
            2: _row("Diagnostic Report", "Electrocardiogram (EKG/ECG) Report", "Codable")}
    cc.apply(rows, [1, 2], {1: "visual", 2: "printed"})
    assert rows[1]["codability"] == "Non-Codable" and rows[2]["codability"] == "Codable"


def test_a_non_codable_page_has_no_signature_in_final():
    rows = {1: _row("Administrative", "Others", "Non-Codable"), 2: _row("Progress Note", "Assessment", "Codable")}
    cc.apply(rows, [1, 2], {})
    assert rows[1]["signature_present"] is False and rows[1]["provider_name"] is None
    # 2026-12-13 (user): a signature Final removes drops 30 points off its own confidence (0.95 -> 0.65).
    assert rows[1]["confidences"]["provider"] == 0.65
    assert rows[2]["signature_present"] is True and rows[2]["provider_name"] == "Dr A"
