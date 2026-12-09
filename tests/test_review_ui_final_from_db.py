"""2026-12-09 (user: "for duplicates db should copy from the seed.. the final ui should just show db
values"): review-ui reads imaging_final's member, encounter type and provider into their own final*
fields and never overwrites the extraction with them."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))

from app.store.rows import page_imaging_fields  # noqa: E402


def _rows():
    return {
        "provider_signature": [("42.jpg", "Yag Capsulotomy", True, "OD", None, "2", 0.55)],
        "imaging_final": [(
            "42.jpg", "Progress Note", "codeable", None, None, "Signature", "Ophthalmology",
            None, "false", None, None, "2", "0.9000", {"provider": 0.9}, [],
            "David Morgan", "1975-06-30", "A9000256900", "Outpatient (F2F)",
        )],
    }


def test_final_values_are_their_own_fields():
    page = page_imaging_fields("c", _rows())["42.jpg"]
    assert page["hasFinal"] is True
    assert page["finalProviderSignature"] == "No" and page["finalProviderName"] is None
    assert page["finalProviderSignatureConfidence"] == 0.9
    assert (page["finalMemberName"], page["finalMemberDob"], page["finalMemberId"]) == (
        "David Morgan", "1975-06-30", "A9000256900")
    assert page["finalEncounterType"] == "Outpatient (F2F)"


def test_the_extraction_is_not_overwritten():
    page = page_imaging_fields("c", _rows())["42.jpg"]
    assert page["providerSignature"] == "Yes" and page["providerName"] == "Yag Capsulotomy"


def test_an_older_final_row_without_the_new_columns_still_reads():
    rows = _rows()
    rows["imaging_final"] = [rows["imaging_final"][0][:15]]
    page = page_imaging_fields("c", rows)["42.jpg"]
    assert page["finalProviderSignature"] == "No" and page["finalMemberName"] is None
