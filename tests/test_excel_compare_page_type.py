"""Manual Review scores Page Type with the client-label canon, as the Accuracy View does
(2026-11-16, user). The backend reads its own copies of the frontend's canon files."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "review-ui" / "backend"))

from app.services.excel_compare.field_comparator import compare_fields  # noqa: E402
from app.services.excel_compare.page_type_canon import our_path, verdict  # noqa: E402


def test_backend_canon_copies_match_the_frontend():
    for name in ("gtPageTypeCanon.json", "pageTaxonomy.json"):
        front = (ROOT / "review-ui" / "frontend" / "src" / name).read_bytes()
        back = (ROOT / "review-ui" / "backend" / "app" / "data" / name).read_bytes()
        assert front == back, f"copy review-ui/frontend/src/{name} to review-ui/backend/app/data/"


def test_our_path_reads_nested_and_bracketed_sub_types():
    assert our_path("Lab Report", "Diagnostic Study (Echocardiogram Report)") == [
        "labreport", "diagnosticstudy", "echocardiogramreport"]
    assert our_path("Lab Report", "Diagnostic Study) (Echocardiogram Report") == [
        "labreport", "diagnosticstudy", "echocardiogramreport"]
    assert our_path("Procedure Note", "Endoscopy (EGD)") == ["procedurenote", "endoscopyegd"]
    assert our_path("Problem List", "Problem List") == ["problemlist", "problemlist"]
    assert our_path("Invoice", "Invoice Page") == ["administrative", "billinginvoices"]


def test_verdicts_as_on_the_accuracy_view():
    assert verdict("Echo Report", "Lab Report", "Diagnostic Study (Echocardiogram Report)") == "match"
    assert verdict("Radiology Report", "Lab Report", "Radiology Report") == "match"
    assert verdict("progressNotes", "Progress Note", "Medication List") == "match"
    assert verdict("Memo", "Patient Communication", "Patient Message") == "match"
    assert verdict("Questionnaire", "Forms and Questionnaires", "Assessment") == "match"
    assert verdict("Invoice", "Invoice", "Invoice Page") == "match"
    assert verdict("Holter Report", "Lab Report", "Diagnostic Study") == "partial"
    assert verdict("Echo Report", "Lab Report", "Radiology Report") == "partial"
    assert verdict("Progress Note", "Lab Report", "Lab Result") == "mismatch"
    assert verdict("Some New Label Nobody Mapped", "Lab Report", "Lab Result") is None


def test_compare_fields_page_type_full_partial_and_text_fallback():
    def page_type(gt, algo):
        return compare_fields({"Page Type": gt}, algo, ["Page Type"])["Page Type"]

    full = page_type("Echo Report", {"Page Type": "Lab Report", "Page Subtype": "Diagnostic Study (Echocardiogram Report)"})
    assert full["match"] is True and "partial" not in full

    part = page_type("Holter Report", {"Page Type": "Lab Report", "Page Subtype": "Diagnostic Study"})
    # 2026-12-03 (user): Manual Review is Match / No Match, a Partial is a match, marked "!".
    assert part["match"] is True and part["partial"] is True

    # The Extracted value matching is enough, as on the Accuracy View.
    extracted = page_type("Holter Report", {
        "Page Type": "Lab Report", "Page Subtype": "Diagnostic Study",
        "Extracted Value: Page Type": "Lab Report",
        "Extracted Value: Page Subtype": "Diagnostic Study (Holter Monitor Report)",
    })
    assert extracted["match"] is True

    # A label the canon does not know is compared as text, as before.
    assert page_type("Procedure Notes", {"Page Type": "Procedure Note", "Page Subtype": ""})["match"] is True


def test_check_list_matches_forms_and_questionnaires():
    """2026-11-29 (user): GT 'Check list' is a full match for Forms and Questionnaires (any L2)."""
    from app.services.excel_compare.page_type_canon import verdict as _verdict

    assert _verdict("Check list", "Forms and Questionnaires", "Others") == "match"
    assert _verdict("Check list", "Forms and Questionnaires", "Assessment") == "match"
    assert _verdict("Check list", "Operative Note", "Pre-operative") == "match"
    assert _verdict("Check list", "Progress Note", "Others") == "mismatch"


def test_superbill_and_billing_are_full_matches():
    """2026-11-29 (user): Superbill and Billing page match each other in full."""
    from app.services.excel_compare.page_type_canon import verdict as _verdict

    assert _verdict("Superbill", "Administrative", "Billing & Invoices") == "match"
    assert _verdict("Billing Page", "Administrative", "Superbill") == "match"
    assert _verdict("Invoice", "Administrative", "Superbill") == "match"


def test_review_ui_copies_nothing_onto_a_duplicate():
    """2026-12-09 (user: "for duplicates db should copy from the seed.. the final ui should just show
    db values"): imaging_final holds the original's values; review-ui copies nothing (2026-11-29 to
    12-09 it copied the original's Page Type)."""
    from app.core.schemas import ImagingPageResult
    from app.services.imaging_overlays import inherit_duplicate_blank_junk

    original = ImagingPageResult(pageNumber=3, fileName="3.png", pageType="Progress Note / Others",
                                 finalPageType="Progress Note / Others", blankOrJunk="No")
    dup = ImagingPageResult(pageNumber=9, fileName="9.png", pageType="Not Available", isDuplicate=True,
                            duplicateOf="3.png", blankOrJunk="No")
    out = inherit_duplicate_blank_junk([original, dup])
    assert out[1].pageType == "Not Available" and out[1].finalPageType is None


def test_hipaa_notice_and_notice_are_full_matches():
    """2026-11-29 (user): HIPAA Notice & Consent and Notice match each other in full."""
    from app.services.excel_compare.page_type_canon import verdict as _verdict

    assert _verdict("Notice", "Consent and Authorization", "HIPAA Notice & Consent") == "match"
    assert _verdict("HIPAA Notice", "Patient Communication", "Notice") == "match"
    assert _verdict("HIPAA and Privacy", "Patient Communication", "Notice") == "match"


def test_a_misspelt_gt_label_finds_its_canon_entry():
    """2026-12-20 (user: "spelling mistakes like referrel and all can match?")."""
    from app.services.excel_compare.page_type_canon import canon_key

    assert canon_key("referrel") == "referral"
    assert canon_key("referelrequest") == "referralrequest"
    assert canon_key("medicaton") == "medication"
    assert canon_key("abcd") is None  # under 5 letters: no guess
    assert canon_key("zzzzzzzzzzzz") is None
