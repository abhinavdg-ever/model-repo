"""Page classification: the page taxonomy, keyword matching (page_keywords.json), and the Final page
type per continuity document.

Made-up text only.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "core-pipeline"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from modules.canon_store import CANON_DIR  # noqa: E402
from modules.page_classify import leaf_canon, taxonomy  # noqa: E402
from modules.page_classify.arbitration import FinalPage, agree_document_type, decide_final, note_sections  # noqa: E402

PN = "Progress Note"


# --- taxonomy ------------------------------------------------------------------


class TestTaxonomy:
    def test_the_label_space_is_the_one_names_come_from(self):
        space = taxonomy.label_space()
        assert taxonomy.version() == "v29.3"
        assert len(space["L1"]) == 19 and "Growth Chart" in space["L1"] and "Pharmacy Note" in space["L1"] and "Lab Report" in space["L1"] and "Others" in space["L1"]
        assert "Lab Result" in taxonomy.l2_names("Lab Report")
        assert "Lab and Imaging Results" in taxonomy.l2_names(PN)
        assert PN not in taxonomy.l2_names(PN)  # an L1 is never its own sub-type

    def test_no_old_names_are_left(self):
        old = {"Lab Report/Result", "Laboratory", "Patient Demographics", "Billing Statement",
               "INR and Prothrombin Time", "Myocardial Perfusion Study", "Consent Form", "Authorization"}
        assert not old & taxonomy.names()

    def test_the_training_copies_match_the_pipeline_taxonomy(self):
        """One taxonomy and one canon everywhere: the trainer's, the annotation
        tool's and the training copy of taxonomy.json are one file, and its label
        space is the pipeline's (page_taxonomy.json → label_space); the training
        copy of page_keywords.json (the one keyword canon) is the pipeline's."""
        copies = [REPO / "training" / folder / "taxonomy.json"
                  for folder in ("taxonomy", "bert-training", "bert-training-leaf", "annotation-tool")]
        assert len({path.read_text(encoding="utf-8") for path in copies}) == 1, \
            "copy training/taxonomy/taxonomy.json into training/bert-training/ and training/annotation-tool/"
        training = json.loads(copies[0].read_text(encoding="utf-8"))
        pipeline = json.loads((CANON_DIR / "page_taxonomy.json").read_text(encoding="utf-8"))["label_space"]
        def names(value):  # the training copy carries descriptions; the pipeline names only
            if isinstance(value, dict):
                return {k: names(v) for k, v in value.items()}
            return [x["name"] if isinstance(x, dict) else x for x in value]

        for key in ("L1", "L2", "L3", "specialty"):
            assert names(training[key]) == names(pipeline[key]), key
        canon = [REPO / "training" / "taxonomy" / "page_keywords.json", CANON_DIR / "page_keywords.json"]
        assert len({path.read_text(encoding="utf-8") for path in canon}) == 1, \
            "copy core-pipeline/resources/canon/page_keywords.json into training/taxonomy/"




# --- keyword matching ---------------------------------------------------------------


def found(text, headings=()):
    """node -> {list -> {term -> where}} for every node with a hit."""
    return {path: {k: dict(v) for k, v in hits.found.items()}
            for path, hits in leaf_canon.score_nodes(text, headings).items()}


DSN = "Discharge Summary > Depart/Discharge Note"


class TestKeywords:
    """page_keywords.json matching (2026-11-22): whole words, longest match, titles in the title
    zone x1.5, a one-word title only as a heading, Shared never alone."""

    def test_a_title_in_the_title_zone_is_a_title_hit(self):
        hit = found("DISCHARGE SUMMARY\nHospital course was uneventful.")
        assert hit[DSN]["deciding"]["Discharge Summary"] == "title_zone"
        assert leaf_canon.title_l1("DISCHARGE SUMMARY\nHospital course was uneventful.") == "Discharge Summary"

    def test_the_same_title_far_below_the_title_zone_is_not_a_title_hit(self):
        body = "\n".join(f"line {i} of filler text" for i in range(30)) + "\nDischarge Summary\n"
        assert found(body)[DSN]["deciding"]["Discharge Summary"] == "page"
        assert leaf_canon.title_l1(body) is None

    def test_the_title_zone_counts_more(self):
        top = leaf_canon.score_nodes("DISCHARGE SUMMARY\nmade up body")[DSN].score
        low = leaf_canon.score_nodes("\n".join(["filler"] * 30) + "\nDISCHARGE SUMMARY")[DSN].score
        assert top == 1.5 * low

    def test_whole_words_only(self):
        assert not found("xdischarge summaryx")

    def test_a_one_word_title_counts_only_as_a_heading(self):
        hit = found("SUPERBILL\nmade up body")
        assert any("superbill" in {t.lower() for t in v.get("deciding", {})} for v in hit.values())
        inline = found("the superbill was mailed to the office")
        assert not any("superbill" in {t.lower() for t in v.get("deciding", {})} for v in inline.values())

    def test_a_layout_detected_heading_counts(self):
        text = "made up body text\n" * 20 + "Discharge Summary Of The Patient\n"
        assert leaf_canon.title_l1(text) is None
        assert leaf_canon.title_l1(text, headings=["Discharge Summary"]) == "Discharge Summary"

    def test_the_longest_match_wins(self):
        """A term inside a longer term matched at the same place is not counted."""
        assert leaf_canon._covered((5, 9), [(0, 20), (5, 9)])
        assert not leaf_canon._covered((5, 9), [(5, 9)])
        assert not leaf_canon._covered((5, 9), [(10, 20)])

    def test_shared_words_never_count_alone(self):
        c = leaf_canon.canon()
        node, term = next((path, n.lists["shared"][0]) for path, n in c.nodes.items() if n.lists["shared"])
        alone = leaf_canon.score_nodes(f"zzz {term} qqq").get(node)
        assert alone is None or "shared" not in alone.found

    def test_specialty_titles(self):
        assert leaf_canon.specialty_title("Audiology Report\nmade up body") == "Audiology"
        assert leaf_canon.specialty_title("\n".join(["filler"] * 30) + "\nAudiology Report") is None

    def test_nothing_matched_is_empty(self):
        assert found("zzz qqq") == {}
        assert found("") == {}


# --- the Final answer ------------------------------------------------------------

LAB = "Lab Report"
DS = "Discharge Summary"


def fp(pid, page_type, page_subtype=None, *, family=None, names=(), category="codeable", rule="page_type_tag",
       title=None, seq=None, link=None, conf=None, l2=None, under=None):
    return FinalPage(pid, page_type, page_subtype or page_type, family=family, names=names, l2=l2,
                     under_l1=under or {}, category=category, codeability_rule=rule, title_l1=title,
                     model_type=page_type, document_seq=1 if seq else None, seq=seq, link_strength=link,
                     confidence=conf)


def lab(pid, l2="Lab Result", l3="Chemistry Report", **kw):
    return fp(pid, f"{LAB} ({l2})", l3, family=LAB, category="non_codeable", names=(l3, l2, LAB), l2=l2, **kw)


class TestAgreedPageType:
    """Every page takes the first page's family (L1); its L2 is one the taxonomy places under it."""

    def test_the_first_page_sets_the_family_and_a_foreign_page_is_others(self):
        doc = [fp(1, DS, "Depart/Discharge Note", category="discharge_summary", seq=1),
               fp(2, PN, seq=2, link="strong"),
               lab(3, seq=3, link="strong")]
        finals = [decide_final(p, doc) for p in doc]
        assert [f.page_type for f in finals] == [DS] * 3
        assert [f.page_subtype for f in finals] == ["Depart/Discharge Note", "Others", "Others"]
        assert [f.continuation_rule for f in finals] == ["agreed", "agreed_first_page", "agreed_first_page"]
        assert {f.codability for f in finals} == {"Discharge"}
        assert not any(f.needs_review for f in finals)

    def test_a_page_of_the_same_family_keeps_its_own_names_and_codability(self):
        doc = [lab(1, "Radiology Report", "CT Scan Report", seq=1), lab(2, seq=2, link="strong")]
        second = decide_final(doc[1], doc)
        assert (second.page_type, second.page_subtype, second.continuation_rule) == (
            f"{LAB} (Lab Result)", "Chemistry Report", "agreed")
        assert second.codability == "Non-Codable"

    def test_a_pathology_page_inside_a_progress_note_is_lab_and_imaging_results(self):
        """The user's example: the Extracted value keeps the page's own label (page
        essence); Final is the document's view."""
        doc = [fp(1, PN, seq=1),
               lab(2, "Pathology Report", "Biopsy Report", seq=2, link="strong"),
               lab(3, seq=3, link="strong")]
        path, chem = decide_final(doc[1], doc), decide_final(doc[2], doc)
        assert (path.page_type, path.page_subtype, path.source) == (PN, "Lab and Imaging Results", "continuation")
        # Codability is the Final type's (2026-10-25, user): Lab and Imaging Results is Codable.
        assert (chem.page_type, chem.page_subtype, chem.codability) == (PN, "Lab and Imaging Results", "Codable")
        assert path.codability == "Codable"

    def test_a_medication_list_inside_a_progress_note_is_progress_note_medication_list(self):
        doc = [fp(1, PN, seq=1),
               fp(2, "Medication Record", "Medication List", family="Medication Record",
                  names=("Medication List", "Medication Record"), l2="Medication List", seq=2, link="strong"),
               fp(3, "Administrative", "Billing & Invoices", family="Administrative",
                  names=("Invoice", "Billing & Invoices", "Administrative"), l2="Billing & Invoices",
                  seq=3, link="strong")]
        med, bill = decide_final(doc[1], doc), decide_final(doc[2], doc)
        # Every Progress Note page is Codable (2026-10-26, user), the billing page too.
        assert (med.page_type, med.page_subtype, med.codability) == (PN, "Medication List", "Codable")
        assert (bill.page_type, bill.page_subtype, bill.codability) == (PN, "Others", "Codable")

    def test_a_form_inside_a_progress_note_is_progress_note_others(self):
        """2026-12-06 (user): a questionnaire, any form or a growth chart in a Progress Note is Others."""
        doc = [fp(1, PN, seq=1),
               fp(2, "Forms and Questionnaires", "Questionnaire", family="Forms and Questionnaires",
                  names=("Questionnaire", "Forms and Questionnaires"), l2="Questionnaire", seq=2, link="strong"),
               fp(3, "Growth Chart", "Growth Chart", family="Growth Chart",
                  names=("Growth Chart",), l2="Growth Chart", seq=3, link="strong")]
        form, growth = decide_final(doc[1], doc), decide_final(doc[2], doc)
        assert (form.page_type, form.page_subtype) == (PN, "Others")
        assert (growth.page_type, growth.page_subtype) == (PN, "Others")

    def test_a_page_that_becomes_a_clinical_summary_is_clinical_summary_summary(self):
        """2026-11-01 (user): a re-placed page always has a valid L1 > L2."""
        doc = [fp(1, "Clinical Summary", "After-Visit Summary", family="Clinical Summary",
                  l2="After-Visit Summary", seq=1),
               fp(2, PN, "Vitals", family=PN, l2="Vitals", names=("Vitals", PN), seq=2, link="strong",
                  under={"Clinical Summary": {"l2": "Index Page"}}),
               lab(3, seq=3, link="strong")]
        finals = [decide_final(p, doc) for p in doc]
        # 2026-12-06 (user): a Progress Note page never takes a Non-Codable family: it keeps its own
        # type (progress_note_kept); the lab page is re-placed to a valid Clinical Summary > Summary.
        assert [(f.page_type, f.page_subtype) for f in finals[1:]] == [(PN, "Vitals"), ("Clinical Summary", "Summary")]
        assert finals[1].continuation_rule == "progress_note_kept"

    def test_inside_a_progress_note_a_page_keeps_its_own_name_when_the_note_has_it(self):
        doc = [fp(1, PN, seq=1),
               fp(2, "Clinical Summary", "Summary", family="Clinical Summary", names=("Summary", "Clinical Summary"),
                  l2="Summary", seq=2, link="strong")]
        final = decide_final(doc[1], doc)
        assert (final.page_type, final.page_subtype) == (PN, "Summary")

    def test_a_signature_first_page_does_not_set_the_family(self):
        doc = [fp(1, PN, "Signature", family=PN, l2="Signature", names=("Signature", PN), seq=1),
               fp(2, "Operative Note", "Surgery Report", family="Operative Note", l2="Surgery Report",
                  seq=2, link="strong")]
        finals = [decide_final(p, doc) for p in doc]
        # 2026-12-13 (user): a Progress Note > Signature page keeps its type (was Operative Note).
        assert [f.page_type for f in finals] == [PN, "Operative Note"]
        assert finals[0].page_subtype == "Signature" and finals[1].page_subtype == "Surgery Report"

    def test_a_demographics_document_never_becomes_a_clinical_summary(self):
        """2026-12-17 (user: "just remove demographics_summary not long summary"): a short Demographics
        document stays Demographics; a long mixed one (5+ pages) is still a Clinical Summary (long_summary)."""
        doc = [fp(1, "Demographics", "Patient Information", family="Demographics", l2="Patient Information", seq=1),
               fp(2, PN, "Assessment and Plan", family=PN, l2="Assessment and Plan", seq=2, link="strong"),
               fp(3, "Medication Record", "Medication List", family="Medication Record", l2="Medication List",
                  seq=3, link="strong")]
        assert agree_document_type(doc) == ("Demographics", "first_page")
        assert decide_final(doc[0], doc).page_type == "Demographics"
        long_doc = [*doc, *(fp(n, "Medication Record", "Medication List", family="Medication Record",
                                l2="Medication List", seq=n, link="strong") for n in (4, 5, 6))]
        assert agree_document_type(long_doc) == ("Clinical Summary", "long_summary")
        alone = [fp(1, "Demographics", "Patient Information", family="Demographics", seq=1),
                 fp(2, "Demographics", "Insurance", family="Demographics", seq=2, link="strong")]
        assert decide_final(alone[1], alone).page_type == "Demographics"

    def test_a_document_mostly_of_progress_notes_is_one(self):
        """2026-11-02 (user): more than 3 Progress Note pages, and more than half the document,
        make it a Progress Note whatever its first page is."""
        from dataclasses import replace

        def pn(pid):
            return fp(pid, PN, "Assessment and Plan", family=PN, l2="Assessment and Plan", seq=pid, link="strong")
        opener = fp(1, "Problem List", "Problem List", family="Problem List", l2="Problem List", seq=1)
        doc = [opener, *(pn(n) for n in (2, 3, 4, 5))]
        assert agree_document_type(doc) == (PN, "visit_majority")
        assert decide_final(opener, doc).page_type == PN
        three = [opener, *(pn(n) for n in (2, 3, 4))]  # 3 is not more than 3
        assert agree_document_type(three)[1] != "visit_majority"
        half = [opener, *(replace(opener, page_id=n) for n in (2, 3, 4)), *(pn(n) for n in (5, 6, 7, 8))]
        assert agree_document_type(half)[1] != "visit_majority"  # 4 of 8 is not a majority

    def test_a_whole_soap_note_ending_signed_is_a_progress_note(self):
        from dataclasses import replace

        text = "Chief Complaint: cough\nHPI\n3 days\nPhysical Exam:\nclear\nAssessment:\nbronchitis\nPlan: rest"
        assert note_sections(text) == {"subjective", "exam", "assessment", "plan"}
        assert note_sections("the plan was discussed") == frozenset()  # not a heading
        a = fp(1, "Patient Communication", "Patient Message", family="Patient Communication", seq=1)
        b = fp(2, "Patient Communication", "Patient Message", family="Patient Communication", seq=2, link="strong")
        first, second = "Chief Complaint: cough\nPhysical Exam:\nclear", "Assessment:\nbronchitis\nPlan: rest"
        doc = [replace(a, sections=note_sections(first)), replace(b, sections=note_sections(second), signed=True)]
        assert agree_document_type(doc) == (PN, "note_sections")
        unsigned = [doc[0], replace(doc[1], signed=False)]
        assert agree_document_type(unsigned)[1] != "note_sections"

    def test_a_long_record_document_is_a_clinical_summary(self):
        """2026-11-02 (user): Demographics / Problem List / Medication Record / Immunization
        running to 5 pages or more over more than one L1 becomes Clinical Summary > Summary."""
        def pl(pid):
            return fp(pid, "Problem List", "Problem List", family="Problem List", l2="Problem List", seq=pid,
                      link="strong" if pid > 1 else None)
        meds = fp(5, "Medication Record", "Medication List", family="Medication Record", l2="Medication List",
                  seq=5, link="strong")
        doc = [*(pl(n) for n in range(1, 5)), meds]
        assert agree_document_type(doc) == ("Clinical Summary", "long_summary")
        assert [(f.page_type, f.page_subtype) for f in (decide_final(p, doc) for p in doc)] == [
            ("Clinical Summary", "Summary")] * 5
        assert agree_document_type(doc[:4]) == ("Problem List", "first_page")  # 4 pages
        same = [pl(n) for n in range(1, 7)]  # long, but one L1 only
        assert agree_document_type(same) == ("Problem List", "first_page")

    def test_every_progress_note_path_is_codeable(self):
        """2026-10-26 (user): all Progress Notes are Codable, whatever the L2 / L3."""
        space = taxonomy.label_space()
        paths = [(PN, None, None)] + [(PN, l2, None) for l2 in space["L2"][PN]] + [
            (PN, parent.split(" > ")[1], l3) for parent, l3s in space["L3"].items()
            if parent.startswith(f"{PN} > ") for l3 in l3s]
        assert {taxonomy.codeability_of(*path) for path in paths} == {"codeable"}

    def test_the_users_codeability_calls(self):
        """2026-10-26 (user): Operative Note Codable; Consent, Administrative and
        Demographics Non-Codable (Codable since 2026-12-01, user); CT Angiography Codable; nothing left
        for review."""
        space = taxonomy.label_space()
        for l1, tag in (("Operative Note", "codeable"), ("Consent and Authorization", "non_codeable"),
                        ("Administrative", "non_codeable"), ("Demographics", "codeable")):
            assert {taxonomy.codeability_of(l1, l2) for l2 in space["L2"][l1]} == {tag}
        assert taxonomy.codeability_of("Lab Report", "Radiology Report", "CT Angiography Report") == "codeable"
        # 2026-10-27 (user): MR Angiography too.
        assert taxonomy.codeability_of("Lab Report", "Radiology Report", "MR Angiography Report") == "codeable"
        assert taxonomy.codeability_of("Lab Report", "Radiology Report", "CT Scan Report") == "non_codeable"
        table = json.loads((CANON_DIR / "page_taxonomy.json").read_text(encoding="utf-8"))["codeability"]
        assert "needs_review" not in table.values()

    def test_a_procedure_page_inside_an_operative_note_is_an_intra_operative_record(self):
        doc = [fp(1, "Operative Note", "Surgery Report", seq=1),
               fp(2, "Procedure Note", "Others", family="Procedure Note", seq=2, link="strong")]
        final = decide_final(doc[1], doc)
        assert (final.page_type, final.page_subtype) == ("Operative Note", "Intra-operative Record")

    def test_a_page_whose_own_l2_belongs_under_the_document_keeps_it(self):
        doc = [fp(1, "Medication Record", "Medication List", family="Medication Record", seq=1),
               fp(2, PN, "Prescription Page", family=PN, names=("Prescription Page", PN), seq=2, link="strong")]
        final = decide_final(doc[1], doc)
        # A Progress Note page under a Medication Record keeps its own type (2026-12-06, user).
        assert (final.page_type, final.page_subtype) == (PN, "Prescription Page")
        assert final.continuation_rule == "progress_note_kept"
        # A page of another family takes the L2 it has under the document.
        other = [doc[0], fp(2, "Clinical Summary", "Prescription Page", family="Clinical Summary",
                            names=("Prescription Page",), seq=2, link="strong")]
        placed = decide_final(other[1], other)
        assert (placed.page_type, placed.page_subtype) == ("Medication Record", "Prescription Page")

    def test_codability_is_the_final_types_not_the_pages_own(self):
        # The page's own (Extracted) category says Non-Codable; its Final type,
        # Operative Note > Surgery Report, is codeable.
        doc = [fp(1, "Operative Note", "Surgery Report", seq=1, category="non_codeable"),
               fp(2, "Procedure Note", "Others", family="Procedure Note", seq=2, link="strong",
                  category="non_codeable")]
        finals = [decide_final(p, doc) for p in doc]
        assert [f.codability for f in finals] == ["Codable", "Codable"]  # Intra-operative Record: the document's

    def test_a_needs_review_path_takes_its_documents_codability(self, monkeypatch):
        # No path is tagged needs_review since 2026-10-26 (user); the rule still holds.
        real = taxonomy.codeability_of
        monkeypatch.setattr(taxonomy, "codeability_of", lambda l1, l2=None, l3=None: (
            "needs_review" if l2 == "Post-operative" else real(l1, l2, l3)))
        doc = [fp(1, "Operative Note", "Surgery Report", seq=1),
               fp(2, "Operative Note", "Post-operative", seq=2, link="strong", category="non_codeable")]
        final = decide_final(doc[1], doc)
        assert (final.codability, final.needs_review) == ("Codable", False)
        alone = decide_final(fp(5, "Operative Note", "Post-operative", category="codeable"), None)
        assert (alone.codability, alone.needs_review) == ("Non-Codable", True)

    @pytest.mark.parametrize("page_type, page_subtype, codability", [
        (f"{LAB} (Pathology Report)", "Biopsy Report", "Non-Codable"),  # the L3 decides
        (LAB, "Pathology Report", "Codable"),                          # no L3: the L2's tag
        ("Discharge Summary", "Others", "Discharge"),
        ("Demographics", "Patient Information", "Codable"),  # 2026-12-01 (user)
        ("Administrative", "Others", "Non-Codable"),
    ])
    def test_a_page_alone_reads_its_types_tag(self, page_type, page_subtype, codability):
        page = fp(1, page_type, page_subtype, family=page_type.split(" (")[0], category="needs_review")
        assert decide_final(page, None).codability == codability

    def test_a_page_with_no_final_l1_keeps_its_own(self):
        assert decide_final(fp(1, "Others", "Others", category="non_codeable"), None).codability == "Non-Codable"

    def test_the_first_pages_family_wins_even_outvoted(self):
        doc = [fp(1, "Problem List", seq=1, conf=0.40),
               fp(2, LAB, family=LAB, seq=2, link="strong", conf=0.90),
               fp(3, LAB, family=LAB, seq=3, link="strong", conf=0.80)]
        finals = [decide_final(p, doc) for p in doc]
        assert [f.page_type for f in finals] == ["Problem List"] * 3
        assert finals[1].continuation_rule == "agreed_first_page"

    def test_an_unknown_first_page_falls_back_to_the_weighted_vote(self):
        doc = [fp(1, "Unknown", seq=1, conf=0.40),
               lab(2, seq=2, link="strong", conf=0.90),
               fp(3, LAB, "Radiology Report", family=LAB, seq=3, link="strong", conf=0.80)]
        first = decide_final(doc[0], doc)
        assert (first.page_type, first.page_subtype, first.continuation_rule, first.needs_review) == (
            LAB, "Others", "agreed_vote", True)

    def test_no_clear_majority_keeps_each_page_and_flags_it(self):
        doc = [fp(1, "Unknown", seq=1, conf=0.6), fp(2, PN, seq=2, link="strong", conf=0.7),
               fp(3, "Administrative", seq=3, link="strong", conf=0.8), fp(4, "Problem List", seq=4, conf=0.75)]
        finals = [decide_final(p, doc) for p in doc]
        assert [f.page_type for f in finals] == ["Unknown", PN, "Administrative", "Problem List"]
        assert all(f.continuation_rule == "no_agreement" and f.needs_review for f in finals)

    def test_a_weak_link_still_agrees_but_flags(self):
        doc = [fp(1, DS, category="discharge_summary", seq=1), fp(2, PN, seq=2, link="weak")]
        final = decide_final(doc[1], doc)
        assert (final.page_type, final.needs_review) == (DS, True)

    def test_a_page_alone_keeps_its_type(self):
        page = lab(1, "Radiology Report", "CT Scan Report")
        final = decide_final(page, None)
        assert (final.page_type, final.codability, final.continuation_rule) == (
            f"{LAB} (Radiology Report)", "Non-Codable", "no_change")

    def test_embedded_same_page_needs_no_document(self):
        page = lab(5, title=PN)
        final = decide_final(page, None)
        assert (final.page_type, final.page_subtype, final.continuation_rule, final.codability) == (
            PN, "Lab and Imaging Results", "embedded_same_page", "Codable")  # the Final type's tag


CONSENT = "Consent and Authorization"


class TestLastPagePackets:
    """A short packet ending in a consent page is consent on every page (2026-10-25, user)."""

    def test_a_consent_packet_takes_its_last_pages_l1(self):
        doc = [fp(1, "Administrative", "Others", family="Administrative", seq=1),
               fp(2, "Demographics", "Patient Information", family="Demographics", seq=2, link="strong"),
               fp(3, CONSENT, "General Consent", family=CONSENT, seq=3, link="strong")]
        finals = [decide_final(p, doc) for p in doc]
        assert [f.page_type for f in finals] == [CONSENT] * 3
        assert finals[0].continuation_rule == "agreed_last_page"
        assert finals[2].page_subtype == "General Consent"

    def test_more_than_four_pages_is_the_first_pages_document_again(self):
        doc = [fp(n, PN, seq=n) for n in range(1, 5)] + [fp(5, CONSENT, "General Consent", family=CONSENT, seq=5)]
        assert decide_final(doc[0], doc).page_type == PN

    def test_short_documents_before_a_consent_page_join_its_packet(self):
        from modules.page_classify.arbitration import packets

        notice = [fp(1, "Administrative", "Others", family="Administrative")]
        intake = [fp(2, "Forms and Questionnaires", "Questionnaire", family="Forms and Questionnaires")]
        note = [fp(3, PN)]
        consent = [fp(4, CONSENT, "General Consent", family=CONSENT)]
        assert [[p.page_id for p in d] for d in packets([notice, intake, consent])] == [[1, 2, 4]]
        # A Progress Note page is not part of a consent packet: it stops the joining.
        assert [[p.page_id for p in d] for d in packets([notice, note, consent])] == [[1], [3], [4]]


class TestOthersPages:
    """A page neither the model nor the canon was sure of (L1 Others) takes its
    document's L1 in Final."""

    def test_an_others_page_takes_the_documents_l1_and_its_own_l2_there(self):
        doc = [fp(1, "Consent and Authorization", "General Consent", seq=1),
               fp(2, "Others", "Others", family="Others", seq=2, link="strong",
                  under={"Consent and Authorization": {"l2": "HIPAA Notice & Consent", "l3": None}})]
        final = decide_final(doc[1], doc)
        assert (final.page_type, final.page_subtype, final.source) == (
            "Consent and Authorization", "HIPAA Notice & Consent", "continuation")

    def test_with_no_l2_there_it_is_the_l1_and_others(self):
        doc = [fp(1, DS, "Depart/Discharge Note", category="discharge_summary", seq=1),
               fp(2, "Others", "Others", family="Others", seq=2, link="strong")]
        final = decide_final(doc[1], doc)
        assert (final.page_type, final.page_subtype, final.codability) == (DS, "Others", "Discharge")

    def test_an_others_first_page_does_not_set_the_documents_l1(self):
        doc = [fp(1, "Others", "Others", family="Others", seq=1, conf=0.5),
               fp(2, PN, seq=2, link="strong", conf=0.9), fp(3, PN, seq=3, link="strong", conf=0.8)]
        first = decide_final(doc[0], doc)
        assert (first.page_type, first.page_subtype, first.continuation_rule) == (PN, "Others", "agreed_vote")


class TestFinalHierarchy:
    """When the document's L1 differs, L2 / L3 come from the page's own scores under that L1."""

    def test_the_page_takes_its_l2_and_l3_under_the_new_l1(self):
        doc = [lab(1, "Radiology Report", "CT Scan Report", seq=1),
               fp(2, PN, "Others", family=PN, seq=2, link="strong",
                  under={LAB: {"l2": "Lab Result", "l3": "Chemistry Report"}})]
        final = decide_final(doc[1], doc)
        assert (final.page_type, final.page_subtype) == (f"{LAB} (Lab Result)", "Chemistry Report")

    def test_nothing_under_the_new_l1_is_others(self):
        doc = [fp(1, "Medication Record", "Medication List", family="Medication Record", seq=1),
               fp(2, "Administrative", "Billing & Invoices", family="Administrative",
                  names=("Billing & Invoices", "Administrative"), seq=2, link="strong")]
        final = decide_final(doc[1], doc)
        assert (final.page_type, final.page_subtype) == ("Medication Record", "Others")

    def test_an_l1_is_never_its_own_sub_type(self):
        assert decide_final(fp(1, PN), None).page_subtype == "Others"


def test_an_invoice_page_does_not_make_its_document_invoice():
    """2026-11-15 (user): an Invoice page opening a document no longer turns the other pages'
    Final type into Invoice, and keeps its own type."""
    invoice = fp(1, "Invoice", "Invoice Page", family="Invoice", category="non_codeable", names=("Invoice Page", "Invoice"))
    labs = [lab(2), lab(3)]
    doc = [invoice] + labs
    agreed, basis = agree_document_type(doc)
    assert agreed != "Invoice"
    for page in labs:
        assert not str(decide_final(page, doc).page_type).startswith("Invoice")
    assert str(decide_final(invoice, doc).page_type).startswith("Invoice")
