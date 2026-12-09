"""The Confidence Analysis scores a page with the page view's inputs (2026-12-04, user)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))

from app.services.accuracy_cache import _confidence_inputs  # noqa: E402


def test_normal_page_takes_classification_codability_dos_and_review_fields():
    rows = [("C1", "1.jpg", "No", None, 0.97, 0.88, "0.91", 0.75, ["short_page"])]
    assert _confidence_inputs(rows)[("C1", "1.jpg")] == {
        "blankJunkConfidence": 0.97, "pageTypeConfidence": 0.88, "codabilityConfidence": 0.91,
        "dosConfidence": 0.75, "reviewFields": ["short_page"],
    }


def test_junk_page_takes_blank_junk_for_page_type_and_no_dos():
    rows = [("C1", "2.jpg", "Junk", "Fax Cover", 0.99, 0.5, "0.6", 0.4, None)]
    assert _confidence_inputs(rows)[("C1", "2.jpg")] == {"blankJunkConfidence": 0.99, "pageTypeConfidence": 0.99}


def test_invoice_junk_page_keeps_its_dos():
    rows = [("C1", "3.jpg", "Junk", "Invoice", 0.9, None, None, 0.8, [])]
    out = _confidence_inputs(rows)[("C1", "3.jpg")]
    assert out["dosConfidence"] == 0.8 and out["pageTypeConfidence"] == 0.9 and out["reviewFields"] == []


def test_no_final_signature_falls_back_to_extracted_llm():
    # 2026-12-09 (user): Final missing -> score the Extracted (LLM) provider, as the chart view shows it
    from app.core.schemas import ImagingPageResult
    from app.services.accuracy_cache import _extracted_provider, _with_extracted_provider

    extracted = _extracted_provider([("C1", "4.jpg", "Brian Mathie", True, "OD", None, 2, 0.9)])[("C1", "4.jpg")]
    blank = ImagingPageResult(pageNumber=4, fileName="4.jpg")
    filled = _with_extracted_provider(blank, extracted)
    assert filled.providerSignature == "Yes" and filled.providerCredentials == "OD"
    final_no = ImagingPageResult(pageNumber=4, fileName="4.jpg", providerSignature="No")
    assert _with_extracted_provider(final_no, extracted).providerSignature == "No"


def test_member_and_provider_confidence_ride_along():
    # 2026-12-09 (user: "Confidence always based on last man"): the page counts every metric
    rows = [("C1", "6.jpg", "No", None, 0.9, 0.9, "0.9", 0.9, None, 0.88, 0.77)]
    out = _confidence_inputs(rows)[("C1", "6.jpg")]
    assert out["memberConfidence"] == 0.88 and out["providerSignatureConfidence"] == 0.77
