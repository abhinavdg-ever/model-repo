"""2026-12-16 (user): only some Extracted L1s may become Demographics in Final."""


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
