"""2026-12-13 (user: "make it a rule not to convert Progress Note Signature to other type"): a page
classified Progress Note > Signature keeps it in Final, whatever its document agreed."""
from modules.page_classify.arbitration import FinalPage, decide_final


def fp(page_id, page_type, subtype="Others"):
    return FinalPage(page_id=page_id, page_type=page_type, page_subtype=subtype, family=page_type, l2=None, names=())


def test_pn_signature_keeps_its_type_in_a_clinical_summary_document():
    sig = fp(2, "Progress Note", "Signature")
    final = decide_final(sig, [fp(1, "Clinical Summary", "Summary"), sig, fp(3, "Clinical Summary", "Summary")])
    assert (final.page_type, final.page_subtype, final.continuation_rule) == ("Progress Note", "Signature", "pn_signature_kept")


def test_another_pn_page_still_follows_its_document():
    page = fp(2, "Progress Note", "Vitals")
    final = decide_final(page, [fp(1, "Clinical Summary", "Summary"), page, fp(3, "Clinical Summary", "Summary")])
    assert final.continuation_rule != "pn_signature_kept"
