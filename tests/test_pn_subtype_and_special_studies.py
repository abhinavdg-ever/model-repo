"""2026-12-12 (user; overhaul doc stage 7): a Progress Note page's Final sub-type is its dominant
recognised section header's L2 (replaces the 2026-12-07 header rule); 2026-12-07: special studies (Holter, ECG, Audiology ...) keep
their own type in any document, radiology (CT, X-ray, MRI) does not."""
from modules.imaging_final import pn_subtype
from modules.page_classify.arbitration import FinalPage, decide_final

PN = "Progress Note"
LAB = "Lab Report"


def row(subtype, page_type=PN, flag=None):
    return {"page_type": page_type, "page_subtype": subtype, "blank_junk_flag": flag}


class _L:
    def __init__(self, top):
        self.top = top


def lines(*tops):
    return [_L(t) for t in tops]


def h(name, top):
    return {"text": name, "matched_canonical": name, "top": top}


class TestDominantHeader:
    """2026-12-12 (user; overhaul doc stage 7): the dominant recognised header's L2."""

    def test_the_header_covering_most_lines_wins(self):
        page = lines(0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7)
        got = pn_subtype.dominant(page, [h("Chief Complaint", 0.05), h("Physical Exam", 0.2)], None)
        assert got == ("Physical Exam", "Physical Exam", "dominant")

    def test_lines_above_a_low_first_header_continue_the_previous_section(self):
        page = lines(0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.8, 0.9)
        assert pn_subtype.dominant(page, [h("Vitals", 0.8)], "Assessment and Plan")[0] == "Assessment and Plan"
        # The first header in the top third: the lines above it are not the previous section's.
        assert pn_subtype.dominant(lines(0.05, 0.3, 0.5), [h("Vitals", 0.3)], "Assessment and Plan")[0] == "Vitals"

    def test_no_header_carries_the_previous_pages_last_one_else_unchanged(self):
        assert pn_subtype.dominant(lines(0.1, 0.5), [], "Medication List") == ("Medication List", "Medication List", "carried")
        assert pn_subtype.dominant(lines(0.1, 0.5), [], None) == (None, None, "unchanged")
        # Unrecognised headings do not count.
        assert pn_subtype.dominant(lines(0.1), [{"text": "Random", "matched_canonical": "", "top": 0.1}], None)[2] == "unchanged"

    def test_apply_walks_each_document_and_keeps_signature(self):
        rows = {1: row("Summary"), 2: row("Vitals"), 3: row("Signature"), 4: row("Vitals", page_type=LAB)}
        layouts = {1: (lines(0.1, 0.2, 0.3), [h("Assessment and Plan", 0.1)]), 2: (lines(0.1, 0.5), []),
                   3: (lines(0.1), [h("Vitals", 0.1)]), 4: (lines(0.1), [h("Vitals", 0.1)])}
        counts = pn_subtype.apply_dominant(rows, {1: [1, 2, 3, 4]}, layouts)
        assert [rows[p]["page_subtype"] for p in (1, 2, 3, 4)] == ["Assessment and Plan", "Assessment and Plan", "Signature", "Vitals"]
        assert counts == {"dominant": 1, "carried": 1, "unchanged": 0}

    def test_blank_junk_and_duplicate_pages_are_left_alone(self):
        rows = {1: row("Vitals", flag="duplicate")}
        pn_subtype.apply_dominant(rows, {1: [1]}, {1: (lines(0.1), [h("Physical Exam", 0.1)])})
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
