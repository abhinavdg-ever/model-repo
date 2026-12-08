"""2026-12-09 (user): no provider signature on a Non-Codable page -- Final (last step) and the
LLM-assist Extracted value."""
from modules.imaging_final import chart_codability
from modules.llm_assist import stage, values


def test_final_clears_non_codable_signature_whatever_ran_before():
    rows = {
        1: {"codability": "Non-Codable", "signature_present": True, "provider_name": "A B", "provider_credentials": "MD",
            "signers": [{"name": "A B"}], "confidences": {"codability": 0.7}},
        2: {"codability": "Codable", "signature_present": True, "provider_name": "C D", "confidences": {}},
    }
    assert chart_codability.clear_non_codable_signatures(rows) == 1
    assert rows[1]["signature_present"] is False and rows[1]["provider_name"] is None and rows[1]["signers"] is None
    assert rows[1]["provider_confidence"] == 0.7
    assert rows[2]["signature_present"] is True
    assert chart_codability.clear_non_codable_signatures(rows) == 0  # nothing left to clear


def test_non_codable_reads_llm_answer_first():
    assert stage.is_non_codable({"classification_category": "non_codeable"})
    assert not stage.is_non_codable({"classification_category": "codeable"})
    assert not stage.is_non_codable({"classification_category": "non_codeable", "llm_method": "llm",
                                     "llm_classification_category": "codeable"})
    assert not stage.is_non_codable({})


def test_non_codable_llm_row_clears_extracted_signature():
    rows = {1: {"signature_present": True, "provider_name": "A B", "signers": [{"name": "A B"}], "confidence": 0.9,
                "llm_method": "non_codable", "llm_signature_present": False, "llm_provider_name": None,
                "llm_confidence": 0.6, "llm_detail": {"based_on": {"signed": True, "name": "A B"}}}}
    assert values.apply_to_signatures(rows) == {1}
    assert rows[1]["signature_present"] is False and rows[1]["provider_name"] is None and rows[1]["signers"] == []
