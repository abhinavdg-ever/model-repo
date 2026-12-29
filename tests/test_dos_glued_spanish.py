"""2026-12-29 (user): a Spanish Progress Note titled "Nota de Progreso - 1 8/15/2024", OCR'd as
"18/15/2024"; the LLM said "ambiguous invalid date string" and DOS stayed Not Found. Placeholder text only."""
from modules.dos.dos_logic import llm_flags, profile
from modules.llm_assist import scenarios as sc
from modules.llm_assist.final_stage import DOS_REASON
from modules.llm_assist.stage import dates_on_page, dos_answer, dos_proof_missing

PAGE = "\n".join([
    "Clinic Header Line",
    "Phone 000-000-0000",
    "Patient: Placeholder Name",
    "DOB: 01/01/1970",
    "Nota de Progreso - 18/15/2024",
    "Queja principal",
    "texto de la nota",
    "mas texto de la nota",
    "Firma del proveedor",
    "Page 1 of 4",
])


def test_a_glued_note_number_leaves_the_valid_date():
    assert "2024-08-15" in dates_on_page("Nota de Progreso - 18/15/2024")
    assert dates_on_page("18/15/2024 only") == {"2024-08-15"}
    assert "2024-11-05" in dates_on_page("11/05/2024")       # a valid date is untouched


def test_the_note_title_is_proof_for_the_llm_date():
    found = {"dos_from": "2024-08-15", "proof": {"key": "Nota de Progreso", "line": "Nota de Progreso - 18/15/2024"}}
    assert dos_proof_missing(found, "2024-08-15", None, PAGE) is None
    got = dos_answer({**found, "confidence": 0.8}, None, None, None, [], PAGE)
    assert got and got["from"] == "2024-08-15"


def test_a_progress_note_with_no_dos_goes_to_the_llm():
    codes = [f["code"] for f in llm_flags(PAGE, None, [], "note", profile())]
    assert "D12" in codes
    # no date at all on the page (a note's middle page): not sent
    assert llm_flags("texto\nmas texto", None, [], "note", profile()) == []
    # only a birth date: not sent
    assert llm_flags("DOB: 01/01/1970\ntexto", None, [], "note", profile()) == []


def test_a_spanish_dos_label_with_no_date_is_d4():
    codes = [f["code"] for f in llm_flags("Fecha de servicio:\ntexto", None, [], "other", profile())]
    assert codes == ["D4"]


def test_both_reasons_ask_the_no_date_question():
    for reason in ("a date-of-service label but no date read", "a Progress Note with no date of service"):
        assert DOS_REASON[reason] == "dos.no_date"
    assert sc.sendable(sc.scenario("dos.no_date"))
