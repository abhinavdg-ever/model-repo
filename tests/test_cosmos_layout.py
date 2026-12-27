"""The Cosmos page document's layout (2026-12-27, user): extracted / final / final_llm as {value, confidence,
source}, llm_review_required, common, evidence. Made-up values."""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "core-pipeline"))

from common.db import cosmos_layout as layout  # noqa: E402
from common.db.cosmos_store import FINAL_TO_COSMOS  # noqa: E402

FINAL = {
    "id": 9, "chart_id": 1, "page_id": 5, "created_at": "t", "updated_at": "t",
    "member_name": "MEMBER A", "member_dob": "2000-01-01", "member_id": None,
    "printed_or_handwritten": "printed", "quality_tag": "High", "page_type": "Progress Note",
    "page_type_source": "continuation", "codability": "Codable", "dos_from": "2025-03-14", "dos_to": "2025-03-14",
    "dos_source": "page", "provider_name": "DR X", "signature_present": True, "provider_confidence": 0.8,
    "is_readable": True, "readability_confidence": 0.9, "readability_rule": "R3", "seq": 4,
    "confidences": {"member_name": 0.95, "member_dob": 0.9, "page_type": 0.88, "codability": 0.88, "dos": 0.7,
                    "provider": 0.8, "handwriting": 0.99, "something_new": 0.5,
                    "member_raw": {"name": {"raw": "Member A.", "source": "ner"}}},
}


def test_final_round_trips_without_loss():
    layer = layout.final_layer(FINAL, FINAL_TO_COSMOS)
    assert layer["page_type"] == {"value": "Progress Note", "confidence": 0.88, "source": "continuation"}
    assert layer["codeable"]["confidence"] == 0.88 and layer["page_sequence"] == {"value": 4}
    assert layer["is_readable"] == {"value": True, "confidence": 0.9, "source": "R3"}
    assert layer["member_name"]["raw"] == "Member A." and layer["member_name"]["raw_source"] == "ner"
    assert layer[layout.OTHER_CONFIDENCES] == {"something_new": 0.5}
    assert "confidences" not in layer and "dos_source" not in layer and "id" not in layer
    back = layout.final_row(layer, FINAL_TO_COSMOS)
    assert back == {k: v for k, v in FINAL.items() if k not in layout.ROW_META}


def test_extracted_is_the_stages_answers_in_the_same_shape():
    rows = {"quality": {"quality_tag": "Medium", "quality_score": 0.55, "is_readable": False,
                        "readability_confidence": 0.7, "readability_rule": "R1"},
            "classification": {"page_type": "Lab", "confidence": 0.6, "decided_by": "model"},
            "dos": {"date_of_service_from": "2025-01-02", "confidence": 0.5, "extraction_method": "kv"},
            "duplicate": {"duplicate_of_page_id": 3, "duplicate_confidence": 0.97}}
    out = layout.extracted_layer(rows, FINAL_TO_COSMOS)
    assert out["quality"] == {"value": "Medium", "confidence": 0.55}
    assert out["page_type"] == {"value": "Lab", "confidence": 0.6, "source": "model"}
    assert out["dos_from"]["source"] == "kv" and "dos_to" not in out
    assert out["is_duplicate"] == {"value": True, "confidence": 0.97, "source": "page 3"}


def test_extracted_is_stored_once_and_comes_back_whole():
    rows = {"quality": {"page_id": 5, "quality_tag": "Medium", "quality_score": 0.55, "quality_detail": {},
                        "is_readable": True, "readability_confidence": 0.9, "readability_rule": "R1"},
            "member_extraction": {"page_id": 5, "extracted_name": "<name>", "extracted_dob": None,
                                  "confidence": 0.8, "detection_source_name": "kv", "page_status": "match"},
            "dos": {"page_id": 5, "date_of_service_from": "2025-01-02", "date_of_service_to": None,
                    "confidence": 0.5, "extraction_method": "kv"}}
    extracted, rest = layout.split_extracted(rows, FINAL_TO_COSMOS)
    assert "quality_tag" not in rest["quality"] and rest["quality"]["quality_detail"] == {}
    assert set(rest["member_extraction"]) == {"page_id", "extracted_dob", "page_status"}
    assert "member_dob" not in extracted and "dos_to" not in extracted
    doc = {"extracted": extracted, "common": {"quality": rest["quality"]},
           "evidence": {k: v for k, v in rest.items() if k != "quality"}}
    common, evidence = layout.restored(doc, FINAL_TO_COSMOS)
    assert common["quality"] == rows["quality"]
    assert evidence["dos"] == rows["dos"] and evidence["member_extraction"] == rows["member_extraction"]
    whole = {"common": {"quality": rows["quality"]}, "evidence": {"dos": rows["dos"]}}   # written before the split
    assert layout.restored(whole, FINAL_TO_COSMOS) == ({"quality": rows["quality"]}, {"dos": rows["dos"]})


def test_blank_junk_passes_have_names():
    assert layout.blank_junk_name(2) == "blank_junk" and layout.blank_junk_name(3) == "duplicate"
    assert layout.blank_junk_pass("duplicate") == 3 and layout.blank_junk_pass("dos") is None


def test_the_review_ui_copy_is_the_same_file():
    core = (REPO / "core-pipeline/common/db/cosmos_layout.py").read_bytes()
    assert (REPO / "review-ui/backend/app/store/cosmos/cosmos_layout.py").read_bytes() == core
