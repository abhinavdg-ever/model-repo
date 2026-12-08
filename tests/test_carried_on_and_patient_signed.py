"""2026-11-29 (user): (1) a junk page right after a content page, sharing its date of service and
its visit number or header line, is Main and joins that page's document; (2) a page the patient
signed counts as signed."""
from __future__ import annotations

import modules.blank_junk.stage as bj_stage
from modules.blank_junk import method
from modules.continuity import engine
from modules.continuity import stage as cs
from modules.continuity.engine import PageInput, text_lines

HEADER = "Arrowhead Endoscopy Center  Patient: Reynolds David  Visit 472521"


def _page(pid, kind, text, dos="", page_type=""):
    p = PageInput(page_id=pid, page_name=f"{pid}.png", page_number=pid, text=text, lines=text_lines(text),
                  kind=kind, dos_from=dos, page_type=page_type)
    return p


def test_carrying_on_is_off():
    """2026-12-08 (user): continuity turns no junk back to Main for now."""
    assert cs.UNJUNK_CARRIED_ON is False


def test_a_junk_page_carrying_the_page_before_on(monkeypatch):
    monkeypatch.setattr(cs, "UNJUNK_CARRIED_ON", True)  # the rule, while it is switched off
    rules = engine.load_rules()
    pages = [_page(28, "main", f"{HEADER}\nNotice of Privacy Practices\nYour rights ...", "2026-02-23", "Consent and Authorization"),
             _page(29, "junk", f"{HEADER}\nOur Legal Duty\nDate: 2/23/2026 9:00 AM\nElectronically signed by David Reynolds")]
    document = [17, None]
    why = cs.carries_on(pages, document, 1, {}, rules)
    assert why and "same DOS 2026-02-23" in why
    # Near-misses: another date; nothing shared but the date.
    other = [pages[0], _page(29, "junk", f"{HEADER}\nDate: 3/01/2026")]
    assert cs.carries_on(other, document, 1, {}, rules) is None
    bare = [_page(28, "main", "Notice of Privacy Practices\nYour rights", "2026-02-23"),
            _page(29, "junk", "Our Legal Duty\nDate: 2/23/2026")]
    assert cs.carries_on(bare, document, 1, {}, rules) is None


def test_the_carried_on_page_joins_the_document():
    rules = engine.load_rules()
    a = _page(28, "main", "Notice of Privacy Practices\nYour rights regarding your information.", "2026-02-23",
              "Consent and Authorization")
    b = _page(29, "main", "Reason for Appointment\nWe may change our practices at any time.", page_type="Lab Report")
    rows = engine.assign([a, b], rules)
    assert rows[0]["document_seq"] != rows[1]["document_seq"]  # a visit heading: a break
    b.joins_previous = True
    rows = engine.assign([a, b], rules)
    assert rows[0]["document_seq"] == rows[1]["document_seq"] and rows[1]["tag"] == "last"


def test_patient_signature_counts_as_signed():
    names = bj_stage.member_name_words([{"member_name": "Reynolds, David"}])
    page = "A copy of this Notice is available.\nElectronically signed on 2/23/2026 7:55:42 AM by David Reynolds"
    assert bj_stage.patient_signed([page], names) == "electronically signed"
    assert bj_stage.patient_signed(["Electronically signed by Peter Hale MD"], names) is None  # not the member
    assert bj_stage.patient_signed(["David Reynolds\nPolicy text"], names) is None  # no sign-off line
    inputs = method.PageInputs(text=page, pass_no=2, signed=True, patient_signed="electronically signed",
                               bert={"p_keep": 0.2, "p_junk": 0.7})
    verdict = method.decide(inputs)
    assert verdict.code == method.CODE_MAIN and "signed by the patient" in verdict.reason


def test_the_name_printed_over_the_sign_off_line_counts():
    names = bj_stage.member_name_words([{"member_name": "Reynolds, David"}])
    block = "Date: 2/23/2026 9:00 AM\nReynolds David\nPablo Reynolds\nElectronically signed on 2/23/2026 7:55 AM by Dav1d Reyno1ds"
    assert bj_stage.patient_signed([block], names) == "electronically signed"
    far = "Reynolds David\nline\nline\nline\nElectronically signed on 2/23/2026"
    assert bj_stage.patient_signed([far], names) is None


MODEL_BREAK = {"p_break": 0.9, "break": True, "decided_by": "model", "score": 4.4, "evidence": "model"}


def test_progress_note_pages_with_the_same_dos_join_over_the_model():
    """2026-11-29 (user): same date, same type (Progress Note) -> one note, even when the continuity
    model says break; consents (and other families) of one day are left to the model."""
    rules = engine.load_rules()
    a = _page(40, "main", "Progress Note\nHPI: abdominal pain.\nReview of Systems\nNegative except as noted",
              "2025-05-28", "Progress Note")
    b = _page(41, "main", "Progress Note\nPhysical Exam\nAbdomen soft, non-tender.", "2025-05-28", "Progress Note")
    model = {(40, 41): MODEL_BREAK}
    rows = engine.assign([a, b], rules, model=model)
    assert rows[0]["document_seq"] == rows[1]["document_seq"], rows[1]["evidence"]
    # Near-misses: another date; two consents of one day; a printed run that ended; a signed note.
    other = _page(41, "main", b.text, "2025-06-02", "Progress Note")
    assert len({r["document_seq"] for r in engine.assign([a, other], rules, model=model)}) == 2
    c1 = _page(28, "main", "Notice of Privacy Practices\nIndividual Rights", "2026-02-23", "Consent and Authorization")
    c2 = _page(29, "main", "Consent for Treatment\nI agree to treatment.", "2026-02-23", "Consent and Authorization")
    assert len({r["document_seq"] for r in engine.assign([c1, c2], rules, model={(28, 29): MODEL_BREAK})}) == 2
    ended = _page(40, "main", a.text + "\nPage 2 of 2", "2025-05-28", "Progress Note")
    assert len({r["document_seq"] for r in engine.assign([ended, b], rules, model=model)}) == 2
    first = _page(39, "main", "Progress Note\nChief Complaint: pain", "2025-05-28", "Progress Note")
    signed = _page(40, "main", a.text, "2025-05-28", "Progress Note")
    signed.signed = True
    rows = engine.assign([first, signed, b], rules, model={(39, 40): {**MODEL_BREAK, "break": False, "p_break": 0.1},
                                                         (40, 41): MODEL_BREAK})
    assert rows[1]["document_seq"] != rows[2]["document_seq"]


def test_a_carried_on_page_joins_over_the_model():
    rules = engine.load_rules()
    a = _page(28, "main", "Notice of Privacy Practices", "2026-02-23", "Consent and Authorization")
    b = _page(29, "main", "Our Legal Duty\nWe are required by law.", page_type="Consent and Authorization")
    b.title_hit = True
    model = {(28, 29): MODEL_BREAK}
    assert len({r["document_seq"] for r in engine.assign([a, b], rules, model=model)}) == 2
    b.joins_previous = True
    assert len({r["document_seq"] for r in engine.assign([a, b], rules, model=model)}) == 1


def test_an_ed_note_then_a_radiology_report_of_the_same_visit_stays_apart():
    """2026-11-29 (user): ED Documentation 'Page 3 of 3' then a Radiology CT report, both 3/27/2026:
    the untitled same-DOS join does not apply (the run ended; another family)."""
    rules = engine.load_rules()
    ed = _page(19, "main", "Emergency Documentation\nGlasgow Coma Score: 15\nPage 3 of 3\nPage 7 of 20",
               "2026-03-27", "Progress Note")
    rad = _page(20, "main", "Radiology\nCT ABDOMEN AND PELVIS WITH CONTRAST\nFINDINGS:", "2026-03-27", "Lab Report")
    model = {(19, 20): MODEL_BREAK}
    assert len({r["document_seq"] for r in engine.assign([ed, rad], rules, model=model)}) == 2
    # The run ended, even when both are typed alike.
    rad_same = _page(20, "main", rad.text, "2026-03-27", "Progress Note")
    assert len({r["document_seq"] for r in engine.assign([ed, rad_same], rules, model=model)}) == 2
    # Another family alone stops it too.
    ed_open = _page(19, "main", "Emergency Documentation\nGlasgow Coma Score: 15", "2026-03-27", "Progress Note")
    assert len({r["document_seq"] for r in engine.assign([ed_open, rad], rules, model=model)}) == 2
    assert engine.ends_printed_run(ed) and not engine.ends_printed_run(ed_open)


def test_a_page_starting_mid_sentence_joins_over_the_model():
    """2026-11-29 (user): page A ends on 'Lifestyle / Diet', page B opens 'healthy.' then 'Home
    Environment/Safety'; both carry the same footer. The model said break: they are one document."""
    rules = engine.load_rules()
    foot = "1 WilliamMiller 12/09/1960 05/28/2025 01:30 PM"
    a = _page(40, "main", "Social History (Detailed)\nPreferred language is English.\nAlcohol\n"
              "There is no history of alcohol use.\nLifestyle\nDiet\n" + foot, "2025-05-28", "Progress Note")
    b = _page(41, "main", "healthy.\nHome Environment/Safety\nThe home has smoke detectors.\nAllergies\n"
              "PHQ-9\nOver the last 2 weeks, how often have you been bothered\n" + foot, "", "Forms and Questionnaires")
    model = {(40, 41): MODEL_BREAK}
    rows = engine.assign([a, b], rules, model=model)
    assert rows[0]["document_seq"] == rows[1]["document_seq"], rows[1]["evidence"]
    # Near-misses: B opens with a capital (a new start); A ends with a full sentence; no shared footer.
    for x, y in ((a, _page(41, "main", "Healthy.\n" + b.text.split("\n", 1)[1], "", "Forms and Questionnaires")),
                 (_page(40, "main", a.text.replace("Diet\n", "Diet: healthy.\n"), "2025-05-28", "Progress Note"), b),
                 (a, _page(41, "main", b.text.replace(foot, "Printed elsewhere"), "", "Forms and Questionnaires"))):
        assert len({r["document_seq"] for r in engine.assign([x, y], rules, model=model)}) == 2


def test_a_patient_signature_keeps_whatever_the_model_says():
    """2026-12-01 (user): a Notice of Privacy Practices page the patient e-signed, junked at
    p(junk) > 98%, and signed the same way as the consent next to it, stays Main."""
    assert not method.signature_keeps(True, 0.99)
    assert not method.signature_keeps(True, 0.10, neighbour_signed=True)
    assert method.signature_keeps(True, 0.99, neighbour_signed=True, patient_signed="electronically signed")
