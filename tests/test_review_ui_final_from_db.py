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
            "David Morgan", "1975-06-30", "A9000256900", "outpatient_f2f",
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


def test_the_accuracy_report_carries_finals_member_encounter_and_provider():
    # 2026-12-09 (user: "Member and provider got screwed"): the Accuracy page scores finalView,
    # which reads only the final* fields of a page with hasFinal -- the report must send them.
    from app.services import accuracy_cache as ac

    got = ac._confidence_inputs([("C", "1.jpg", "not_blank_junk", None, 0.9, 0.8, None, 0.7, None,
                                  True, "DOE, JOHN", "1960-01-02", "M1", "Face To Face", "0.88")])
    page = got[("C", "1.jpg")]
    assert page["hasFinal"] is True and page["finalMemberName"] == "DOE, JOHN"
    assert page["finalMemberDob"] == "1960-01-02" and page["finalEncounterType"] == "Face To Face"
    # The stored code shows as Extracted shows it (2026-12-09, user: "outpatient display screwup").
    coded = ac._confidence_inputs([("C", "3.jpg", None, None, None, None, None, None, None,
                                    True, None, None, None, "outpatient_f2f", None)])[("C", "3.jpg")]
    assert coded["finalEncounterType"] == "Outpatient (F2F)"
    assert "hasFinal" not in ac._confidence_inputs([("C", "2.jpg", None, None, None, None, None, None, None,
                                                     False, None, None, None, None, None)])[("C", "2.jpg")]
    row = (("C", 1, None) + (None,) * 16 + ("1.jpg",) + (None,) * 14)
    extra = (None, None, None, None, None, None, None, None, "Dr A", "MD", None, None, "true")
    built = ac._page(row, extra)
    assert built.finalProviderName and built.finalProviderSignature == "Yes"


def test_final_blank_junk_and_readability_come_from_imaging_final():
    # 2026-12-10 (user: Extracted, LLM and Final for every metric)
    rows = _rows()
    rows["imaging_final"] = [tuple(rows["imaging_final"][0]) + ("junk", "false", "R4")]
    page = page_imaging_fields("c", rows)["42.jpg"]
    assert page["finalBlankOrJunk"] == "Yes (Junk)" and page["finalReadable"] is False
    assert page["finalReadabilityRule"] == "R4"
