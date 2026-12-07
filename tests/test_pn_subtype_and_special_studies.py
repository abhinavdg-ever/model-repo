"""2026-12-07 (user): a Progress Note page's Final sub-type needs its header on the page, else the
previous page's, else Progress Note / Summary; special studies (Holter, ECG, Audiology ...) keep
their own type in any document, radiology (CT, X-ray, MRI) does not."""
from modules.imaging_final import pn_subtype
from modules.page_classify.arbitration import FinalPage, decide_final

PN = "Progress Note"
LAB = "Lab Report"


def row(subtype, page_type=PN, flag=None):
    return {"page_type": page_type, "page_subtype": subtype, "blank_junk_flag": flag}


class TestProgressNoteSubtype:
    def test_a_headed_subtype_is_kept(self):
        assert pn_subtype.decide("Physical Exam", "Patient: x\nPhysical Exam:\nLungs clear", None) == ("Physical Exam", "kept")
        assert pn_subtype.decide("Vitals", "VITAL SIGNS\nBP 120/80", None) == ("Vitals", "kept")

    def test_a_word_inside_a_sentence_is_not_a_header(self):
        text = "The patient was seen for a physical exam today and is doing well."
        assert pn_subtype.decide("Physical Exam", text, None) == ("Summary", "fallback")

    def test_no_header_carries_the_previous_pages_subtype(self):
        assert pn_subtype.decide("Vitals", "lungs clear, heart regular", "Physical Exam") == ("Physical Exam", "carried")

    def test_summary_others_and_signature_need_no_header(self):
        for subtype in ("Summary", "Others", "Signature"):
            assert pn_subtype.decide(subtype, "", None) == (subtype, "kept")

    def test_an_exempt_previous_subtype_is_not_carried(self):
        assert pn_subtype.decide("CC/HPI", "no headers here", "Summary") == ("Summary", "fallback")

    def test_apply_walks_each_document_in_order(self):
        rows = {1: row("CC/HPI"), 2: row("Vitals"), 3: row("Assessment and Plan"), 4: row("Medication List"),
                5: row("Lab and Imaging Results")}
        texts = {1: "Chief Complaint: knee pain", 2: "continued history", 3: "more text", 4: "Medications:\nx",
                 5: "Results:\nCBC"}
        own = {1: PN, 2: PN, 3: PN, 4: PN, 5: LAB}
        counts = pn_subtype.apply(rows, {1: [1, 2, 3], 2: [4, 5]}, texts, own)
        # 2 and 3 run on from page 1's CC/HPI; page 5 is a lab page placed inside the note: untouched.
        assert [rows[p]["page_subtype"] for p in (1, 2, 3, 4, 5)] == [
            "CC/HPI", "CC/HPI", "CC/HPI", "Medication List", "Lab and Imaging Results"]
        assert counts == {"kept": 2, "carried": 2, "fallback": 0}

    def test_the_first_page_without_a_header_falls_back_to_summary(self):
        rows = {1: row("Physical Exam")}
        pn_subtype.apply(rows, {1: [1]}, {1: "general notes"}, {1: PN})
        assert rows[1]["page_subtype"] == "Summary"

    def test_blank_junk_and_duplicate_pages_are_left_alone(self):
        rows = {1: row("Vitals", flag="duplicate")}
        pn_subtype.apply(rows, {1: [1]}, {1: ""}, {1: PN})
        assert rows[1]["page_subtype"] == "Vitals"


def fp(page_id, page_type, subtype="Others", l2=None, family=None, names=()):
    return FinalPage(page_id=page_id, page_type=page_type, page_subtype=subtype, family=family or page_type,
                     l2=l2, names=names)


class TestSpecialStudies:
    def test_a_holter_page_inside_a_progress_note_keeps_its_type(self):
        holter = fp(2, f"{LAB} (Diagnostic Study)", "Holter Monitor Report", l2="Diagnostic Study", family=LAB,
                    names=("Holter Monitor Report", "Diagnostic Study", LAB))
        doc = [fp(1, PN, "CC/HPI"), holter]
        final = decide_final(holter, doc)
        assert (final.page_type, final.page_subtype, final.continuation_rule) == (
            f"{LAB} (Diagnostic Study)", "Holter Monitor Report", "special_study_kept")

    def test_ecg_and_audiology_alike(self):
        for leaf in ("Electrocardiogram (EKG/ECG) Report", "Audiogram and Hearing Loss Report"):
            page = fp(2, f"{LAB} (Diagnostic Study)", leaf, l2="Diagnostic Study", family=LAB,
                      names=(leaf, "Diagnostic Study", LAB))
            assert decide_final(page, [fp(1, PN, "CC/HPI"), page]).continuation_rule == "special_study_kept"

    def test_a_ct_page_inside_a_progress_note_is_still_re_placed(self):
        ct = fp(2, f"{LAB} (Radiology Report)", "CT Scan Report", l2="Radiology Report", family=LAB,
                names=("CT Scan Report", "Radiology Report", LAB))
        final = decide_final(ct, [fp(1, PN, "CC/HPI"), ct])
        assert final.page_type == PN and final.continuation_rule != "special_study_kept"
