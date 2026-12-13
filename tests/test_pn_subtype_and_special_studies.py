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
    """2026-12-13 (user: "same encounter, then why not all Progress Notes"): inside a Progress Note a
    special study is placed like any page; it keeps its own type in other documents (2026-12-07)."""

    def test_a_holter_page_inside_a_progress_note_joins_the_note(self):
        holter = fp(2, f"{LAB} (Diagnostic Study)", "Holter Monitor Report", l2="Diagnostic Study", family=LAB,
                    names=("Holter Monitor Report", "Diagnostic Study", LAB))
        final = decide_final(holter, [fp(1, PN, "CC/HPI"), holter])
        assert final.page_type == PN and final.continuation_rule != "special_study_kept"
        assert final.page_subtype == "Lab and Imaging Results"

    def test_ecg_and_audiology_alike(self):
        for leaf in ("Electrocardiogram (EKG/ECG) Report", "Audiogram and Hearing Loss Report"):
            page = fp(2, f"{LAB} (Diagnostic Study)", leaf, l2="Diagnostic Study", family=LAB,
                      names=(leaf, "Diagnostic Study", LAB))
            assert decide_final(page, [fp(1, PN, "CC/HPI"), page]).page_type == PN

    def test_a_special_study_keeps_its_type_in_another_document(self):
        ds = "Discharge Summary"
        holter = fp(3, f"{LAB} (Diagnostic Study)", "Holter Monitor Report", l2="Diagnostic Study", family=LAB,
                    names=("Holter Monitor Report", "Diagnostic Study", LAB))
        final = decide_final(holter, [fp(1, ds), fp(2, ds), holter])
        assert final.continuation_rule == "special_study_kept"

    def test_a_ct_page_inside_a_progress_note_is_still_re_placed(self):
        ct = fp(2, f"{LAB} (Radiology Report)", "CT Scan Report", l2="Radiology Report", family=LAB,
                names=("CT Scan Report", "Radiology Report", LAB))
        final = decide_final(ct, [fp(1, PN, "CC/HPI"), ct])
        assert final.page_type == PN and final.continuation_rule != "special_study_kept"


def test_llm_page_type_keeps_the_documents_type(monkeypatch):
    """2026-12-13 (user): in a multi-page document the LLM's answer changes only the sub-type under
    Final's type; another type is kept in detail only."""
    from common import llm_answers
    from modules.llm_assist import final_stage

    answers = {1: {"page_type": "Forms and Questionnaires", "page_subtype": "Assessment"},
               2: {"page_type": PN, "page_subtype": "Vitals"},
               3: {"page_type": "Forms and Questionnaires", "page_subtype": "Assessment"}}
    monkeypatch.setattr(llm_answers, "read", lambda chart, stage: answers if stage == "llm_page_type" else {})
    finals = {1: row("Physical Exam"), 2: row("Physical Exam"), 3: row("Summary", page_type="Clinical Summary")}
    cont = {1: {"document_seq": 1}, 2: {"document_seq": 1}, 3: {"document_seq": 2}}
    got = final_stage.stage_answers("c", finals, {}, {}, {}, cont)
    assert "page_type" not in got[1][0] and got[1][1]["page_type"]["method"] == "rejected"
    assert got[2][0]["page_subtype"] == "Vitals"
    assert got[3][0]["page_type"] == "Forms and Questionnaires"  # a one-page document: the LLM's answer


def test_llm_may_change_the_type_when_the_encounter_is_not_consistent(monkeypatch):
    from common import llm_answers
    from modules.llm_assist import final_stage

    answers = {2: {"page_type": PN, "page_subtype": "Lab and Imaging Results"}}
    monkeypatch.setattr(llm_answers, "read", lambda chart, stage: answers if stage == "llm_page_type" else {})
    finals = {1: row("Physical Exam"), 2: row("Diagnostic Study", page_type=LAB), 3: row("Vitals")}
    cont = {pid: {"document_seq": 1} for pid in finals}
    got = final_stage.stage_answers("c", finals, {}, {}, {}, cont)
    assert got[2][0]["page_type"] == PN


def test_llm_medication_list_answer_is_placed_in_the_progress_note(monkeypatch):
    """2026-12-13 (user): a medication list or problem list under a Progress Note becomes its sub-type,
    as Final places pages (final_placement)."""
    from common import llm_answers
    from modules.llm_assist import final_stage

    answers = {2: {"page_type": "Medication Record", "page_subtype": "Medication List",
                   "classification_category": "non_codeable"},
               3: {"page_type": "Problem List", "page_subtype": "Others"}}
    monkeypatch.setattr(llm_answers, "read", lambda chart, stage: answers if stage == "llm_page_type" else {})
    finals = {1: row("CC/HPI"), 2: row("Physical Exam"), 3: row("Diagnostic Study", page_type=LAB), 4: row("Vitals")}
    cont = {pid: {"document_seq": 1} for pid in finals}
    got = final_stage.stage_answers("c", finals, {}, {}, {}, cont)
    assert (got[2][0]["page_type"], got[2][0]["page_subtype"]) == (PN, "Medication List")
    assert (got[3][0]["page_type"], got[3][0]["page_subtype"]) == (PN, "Problem List")


def test_additional_pages_take_their_own_type_and_do_not_break_consistency(monkeypatch):
    """2026-12-13 (user): the encounter is its Main section; an Additional page (after the signature)
    takes the LLM's answer as given; an unknown section counts as Main."""
    from common import llm_answers
    from modules.llm_assist import final_stage

    answers = {2: {"page_type": "Forms and Questionnaires", "page_subtype": "Assessment"},
               4: {"page_type": "Medication Record", "page_subtype": "Medication List"}}
    monkeypatch.setattr(llm_answers, "read", lambda chart, stage: answers if stage == "llm_page_type" else {})
    finals = {1: row("CC/HPI"), 2: row("Physical Exam"), 3: row("Signature"),
              4: row("Others", page_type="Consent and Authorization")}
    cont = {1: {"document_seq": 1, "pn_section": "note"}, 2: {"document_seq": 1},
            3: {"document_seq": 1, "pn_section": "note"}, 4: {"document_seq": 1, "pn_section": "additional"}}
    got = final_stage.stage_answers("c", finals, {}, {}, {}, cont)
    # Main pages all Progress Note (the Additional Consent page does not count): page 2 keeps its type.
    assert "page_type" not in got[2][0] and got[2][1]["page_type"]["method"] == "rejected"
    # The Additional page takes the LLM's answer as given.
    assert (got[4][0]["page_type"], got[4][0]["page_subtype"]) == ("Medication Record", "Medication List")


def test_an_llm_junk_answer_clears_the_pages_other_values(monkeypatch):
    """2026-12-13 (user: "in Final LLM should clear others"): as Final's own Blank / Junk pages."""
    from common import llm_answers
    from modules.llm_assist import final_stage

    monkeypatch.setattr(llm_answers, "read", lambda chart, stage: {1: {"flag": "junk", "method": "llm"}}
                        if stage == "blank_junk" else {})
    finals = {1: {**row("Summary", page_type="Clinical Summary"), "blank_junk_flag": "no", "encounter_type": "Outpatient",
                  "specialty": "General", "dos_from": "2021-02-24", "codability": "Codable"}}
    values = final_stage.stage_answers("c", finals, {}, {}, {}, {})[1][0]
    assert values["blank_junk_flag"] == "junk" and values["codability"] == "Non-Codable"
    assert (values["page_type"], values["page_subtype"]) == ("Others", "Others")  # 2026-12-13 (user): not Not Applicable
    assert all(values[k] is None for k in ("dos_from", "dos_to", "encounter_type", "specialty"))


def test_an_llm_unjunked_page_carries_its_note_on(monkeypatch):
    """2026-12-13 (user: "Please build"; 65240069_55025546 page 10): a page the LLM makes Main again
    takes the previous Main page's Final type, codability, encounter type, DOS and specialty."""
    from common import llm_answers
    from modules.llm_assist import final_stage

    monkeypatch.setattr(llm_answers, "read", lambda chart, stage: {10: {"flag": "not_blank_junk", "method": "llm"}}
                        if stage == "blank_junk" else {})
    finals = {9: {"blank_junk_flag": "no", "page_type": "Progress Note", "page_subtype": "Signature", "codability": "Codable",
                  "encounter_type": "Outpatient (F2F)", "dos_from": "2025-05-28", "dos_to": "2025-05-28", "specialty": "General"},
              10: {"blank_junk_flag": "junk", "page_type": None, "page_subtype": None, "codability": "Non-Codable"}}
    values = final_stage.stage_answers("c", finals, {}, {}, {}, {}, [9, 10])[10][0]
    assert values["blank_junk_flag"] == "not_blank_junk"
    assert (values["page_type"], values["page_subtype"], values["codability"]) == ("Progress Note", "Others", "Codable")
    assert (values["encounter_type"], values["dos_from"], values["specialty"]) == ("Outpatient (F2F)", "2025-05-28", "General")
