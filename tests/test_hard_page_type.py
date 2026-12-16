"""2026-12-16 (user): Final / Final (LLM) Procedure Note > Others is written as Progress Note > Others."""
from common.db import hard_page_type


def test_procedure_note_others_becomes_progress_note_others():
    row = {"page_type": "Procedure Note", "page_subtype": "Others", "codability": "Codable"}
    assert hard_page_type(row) == {"page_type": "Progress Note", "page_subtype": "Others", "codability": "Codable"}
    assert row["page_type"] == "Procedure Note"  # the caller's dict is left alone


def test_other_procedure_notes_and_partial_writes_are_untouched():
    for row in ({"page_type": "Procedure Note", "page_subtype": "Dialysis Record"},
                {"page_type": "Progress Note", "page_subtype": "Others"},
                {"page_type": "Procedure Note"}, {"dos_from": "2024-01-01"}):
        assert hard_page_type(row) == row


def test_the_store_writes_go_through_it():
    from common.db import _FINAL_TYPE_WRITERS, set_imaging_final_llm, upsert_imaging_final

    assert set(_FINAL_TYPE_WRITERS) == {upsert_imaging_final.__name__, set_imaging_final_llm.__name__}


def test_extracted_consent_never_becomes_demographics_but_may_become_progress_note():
    from modules.page_classify.arbitration import consent_must_stay

    assert consent_must_stay("Consent and Authorization", "Others", "Demographics", "Others")
    assert not consent_must_stay("Consent and Authorization", "Others", "Progress Note", "Summary")
    assert consent_must_stay("Progress Note", "Summary", "Demographics", "Others")  # (the Progress Note rule runs first)


def test_extracted_order_never_becomes_demographics():
    from modules.page_classify.arbitration import consent_must_stay

    assert consent_must_stay("Order and Requisition", "Others", "Demographics", "Patient Information")
    assert not consent_must_stay("Order and Requisition", "Others", "Progress Note", "Summary")


def test_only_summary_forms_admin_and_others_may_become_demographics():
    from modules.page_classify.arbitration import consent_must_stay

    for own in ("Lab Report", "Discharge Summary", "Medication Record", "Provider Letter", "Immunization"):
        assert consent_must_stay(own, "Others", "Demographics", "Patient Information"), own
    for own in ("Clinical Summary", "Forms and Questionnaires", "Administrative", "Others"):
        assert not consent_must_stay(own, "Others", "Demographics", "Patient Information"), own
