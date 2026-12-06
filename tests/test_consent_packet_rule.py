"""The short-consent rule (2026-12-06, user): a document ending in a consent page makes its pages
Consent and Authorization only when they are the packet's kinds; a Progress Note never becomes Consent."""
from modules.page_classify.arbitration import FinalPage, decide_final

PN = "Progress Note"
CONSENT = "Consent and Authorization"


def fp(page_id, page_type, subtype="Others", **kw):
    return FinalPage(page_id=page_id, page_type=page_type, page_subtype=subtype,
                     family=kw.pop("family", page_type), **kw)


def test_a_progress_note_ending_in_a_consent_page_stays_a_progress_note():
    doc = [fp(10, PN, "CC/HPI"), fp(11, PN, "Physical Exam"), fp(12, CONSENT, "General Consent")]
    finals = [decide_final(p, doc) for p in doc]
    assert finals[0].page_type == PN and finals[0].page_subtype == "CC/HPI"
    assert finals[0].continuation_rule != "agreed_last_page"


def test_a_notice_and_intake_packet_still_takes_the_consent():
    doc = [fp(1, "Administrative"), fp(2, "Forms and Questionnaires", "Questionnaire"),
           fp(3, CONSENT, "General Consent")]
    finals = [decide_final(p, doc) for p in doc]
    assert [f.page_type for f in finals] == [CONSENT] * 3
    assert finals[0].continuation_rule == "agreed_last_page"


def test_a_progress_note_page_never_takes_a_non_codable_family():
    """2026-12-06 (user): under a Consent / Administrative first page a Progress Note page stays one."""
    doc = [fp(1, CONSENT, "General Consent"), fp(2, PN, "CC/HPI"), fp(3, PN, "Physical Exam")]
    finals = [decide_final(p, doc) for p in doc]
    assert [f.page_type for f in finals[1:]] == [PN, PN]
    assert finals[1].continuation_rule == "progress_note_kept" and finals[1].page_subtype == "CC/HPI"


def test_a_discharge_or_procedure_page_never_becomes_consent():
    for own in ("Discharge Summary", "Procedure Note", "Operative Note"):
        doc = [fp(1, CONSENT, "General Consent"), fp(2, own)]
        final = decide_final(doc[1], doc)
        assert final.page_type == own and final.continuation_rule == "clinical_note_kept", own


def test_only_a_consent_packets_kinds_become_consent():
    """Random pages under a consent first page keep their own type; a notice / form page joins it."""
    doc = [fp(1, CONSENT, "General Consent"), fp(2, "Problem List"), fp(3, "Lab Report"),
           fp(4, "Forms and Questionnaires", "Questionnaire"), fp(5, "Others", family="Others")]
    finals = [decide_final(p, doc) for p in doc]
    assert [f.page_type for f in finals[1:3]] == ["Problem List", "Lab Report"]
    assert all(f.continuation_rule == "not_consent_kind" for f in finals[1:3])
    assert finals[3].page_type == CONSENT and finals[4].page_type == CONSENT
