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
