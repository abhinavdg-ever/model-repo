"""LLM assist (2026-12-05): which pages are sent, how an answer is checked, and how Final reads it."""
from __future__ import annotations

from modules.llm_assist import cases, stage, values


def _kv(date, *, accepted=True, selected=False, score=0.9, model=0.9):
    return {"dos_from": date, "value": date, "accepted": accepted, "selected": selected,
            "score": score, "model_score": model}


def test_dos_cases_low_confidence_and_differs_from_first():
    reasons = cases.dos_cases(1, own_from="2024-03-02", confidence=0.4, position="continue",
                              document_date="2024-03-01", kv_rows=[], visit_document=True)
    assert reasons == ["D1 low_confidence", "D3 differs_from_first"]


def test_dos_cases_weak_continuation_and_first_page_without_dos():
    weak = cases.dos_cases(1, own_from="2024-03-01", confidence=0.9, position="last", document_date="2024-03-01",
                           kv_rows=[_kv("2024-03-01", selected=True, score=0.5, model=0.4)], visit_document=True)
    assert weak == ["D2 weak_continuation"]
    assert cases.dos_cases(1, own_from=None, confidence=None, position="first", document_date=None,
                           kv_rows=[], visit_document=True) == ["D4 first_page_no_dos"]
    assert cases.dos_cases(1, own_from=None, confidence=None, position="first", document_date=None,
                           kv_rows=[], visit_document=False) == []


def test_dos_cases_several_dates_only_with_a_weak_pick():
    rows = [_kv("03/01/2024"), _kv("2024-04-02")]
    assert cases.dos_cases(1, own_from="2024-03-01", confidence=0.6, position="single", document_date="2024-03-01",
                           kv_rows=rows, visit_document=True) == ["D5 several_dates"]
    assert cases.dos_cases(1, own_from="2024-03-01", confidence=0.95, position="single", document_date="2024-03-01",
                           kv_rows=rows, visit_document=True) == []


def test_member_cases_two_names_in_any_order_count_once():
    rows = [{"value": "DOE, JANE", "accepted": True}, {"value": "Jane Doe", "accepted": True}]
    assert cases.member_cases(name="Jane Doe", dob=None, confidence=0.9, name_rows=rows) == []
    rows.append({"value": "John Roe", "accepted": True})
    assert cases.member_cases(name="Jane Doe", dob=None, confidence=0.9, name_rows=rows) == ["M2 several_names"]
    assert cases.member_cases(name="Jane Doe", dob=None, confidence=0.3, name_rows=[]) == ["M1 low_confidence"]


def test_dos_answer_checks_the_date_and_caps_the_confidence():
    changed = stage.dos_answer({"dos_from": "2024-03-01", "dos_to": None, "confidence": 0.99}, "2024-03-02", None, 0.4)
    assert changed == {"from": "2024-03-01", "to": "2024-03-01", "agrees": False, "confidence": 0.90}
    agreed = stage.dos_answer({"dos_from": "2024-03-02", "confidence": 0.6}, "2024-03-02", None, 0.8)
    assert agreed["agrees"] and agreed["confidence"] == 0.8
    assert stage.dos_answer({"dos_from": "not a date"}, None, None, None) is None
    assert stage.dos_answer({"dos_from": None, "confidence": 0.7}, "2024-03-02", None, 0.4)["from"] is None


def test_member_answer_refuses_a_name_not_on_the_page():
    text = "Patient: Jane Q Doe  DOB 01/02/1950  Guarantor: John Roe"
    ok = stage.member_answer({"patient_name": "Jane Doe", "patient_dob": "1950-01-02", "confidence": 0.8},
                             text, "John Roe", None, 0.4)
    assert ok["name"] == "Jane Doe" and ok["dob"] == "1950-01-02" and not ok["agrees"]
    assert stage.member_answer({"patient_name": "Mary Major"}, text, "John Roe", None, 0.4) is None


def test_final_reads_the_llm_value_only_while_its_extracted_value_is_current():
    dos = {
        1: {"date_of_service_from": "2024-03-02", "date_of_service_to": "2024-03-02", "confidence": 0.4,
            "llm_method": "llm", "llm_dos_from": "2024-03-01", "llm_dos_to": "2024-03-01", "llm_confidence": 0.85,
            "llm_detail": {"based_on": {"from": "2024-03-02", "to": "2024-03-02"}}},
        2: {"date_of_service_from": "2024-05-05", "date_of_service_to": "2024-05-05", "confidence": 0.4,
            "llm_method": "llm", "llm_dos_from": "2024-03-01", "llm_dos_to": "2024-03-01", "llm_confidence": 0.85,
            "llm_detail": {"based_on": {"from": "2024-03-02", "to": "2024-03-02"}}},  # re-extracted since
        3: {"date_of_service_from": "2024-05-05", "llm_method": "extracted"},
    }
    assert values.apply_to_dos(dos) == {1}
    assert dos[1]["date_of_service_from"] == "2024-03-01" and dos[1]["confidence"] == 0.85
    assert dos[2]["date_of_service_from"] == "2024-05-05"

    members = {7: {"extracted_name": "John Roe", "extracted_dob": None, "llm_method": "llm", "llm_name": "Jane Doe",
                   "llm_dob": "1950-01-02", "llm_detail": {"based_on": {"name": "John Roe", "dob": None}}}}
    assert values.apply_to_members(members) == {7: {"name", "dob"}}
    assert members[7]["extracted_name"] == "Jane Doe" and members[7]["extracted_name_raw"] == "John Roe"


def test_memory_store_keeps_the_llm_columns_beside_extracted():
    from common.db.memory_store import MemoryStore

    store = MemoryStore()
    store.upsert_dos(chart_id=1, page_id=5, date_of_service_from="2024-03-02", date_of_service_to=None,
                     date_of_service_from_doclevel=None, date_of_service_to_doclevel=None, confidence=0.4)
    store.set_dos_llm_assist(chart_id=1, page_id=5, llm_dos_from="2024-03-01", llm_dos_to="2024-03-01",
                             llm_confidence=0.85, llm_method="llm", llm_detail={})
    row = store.get_dos_map(1)[5]
    assert row["date_of_service_from"] == "2024-03-02" and row["llm_dos_from"] == "2024-03-01"
    # A new Extracted value drops the stale LLM-assist one.
    store.upsert_dos(chart_id=1, page_id=5, date_of_service_from="2024-03-04", date_of_service_to=None,
                     date_of_service_from_doclevel=None, date_of_service_to_doclevel=None, confidence=0.9)
    assert store.get_dos_map(1)[5].get("llm_method") is None


def test_the_stage_runs_before_final():
    from apps.worker.runner import STAGE_CHAIN

    names = [name for name, _p, _f in STAGE_CHAIN]
    # 2026-12-05 (user): "continuity to take post llm inputs only" -- after DOS, before continuity.
    assert names.index("dos_extract") < names.index("llm_assist") < names.index("continuity")
    assert names.index("llm_assist") < names.index("imaging_final")


def test_review_ui_extracted_switch_picks_llm_or_raw_per_request():
    from app.services import extracted_mode as em
    from app.services.excel_compare import database_algo

    assert "/*LLM*/TRUE AND to_jsonb(m) ->> 'llm_method'" in database_algo._PAGES
    token = em.use("raw")
    try:
        assert "/*LLM*/TRUE" not in em.sql(database_algo._PAGES)
        row = {"llm_method": "llm", "llm_dos_from": "2024-03-01", "date_of_service_from": "2024-03-02",
               "llm_confidence": 0.85, "confidence": 0.4}
        assert em.row_value(row, "llm_dos_from", "date_of_service_from") == "2024-03-02"
        assert em.row_confidence(row) == 0.4
    finally:
        em.reset(token)
    assert em.llm() and em.row_value(row, "llm_dos_from", "date_of_service_from") == "2024-03-01"
    assert em.use("anything else") and em.mode() == "llm"


def test_the_accuracy_view_serves_both_extracted_values():
    from app.services import accuracy_cache

    assert "raw_extracted_name" in accuracy_cache._VIEW and "raw_extracted_name" in accuracy_cache._SELECT_RAW
    assert "raw_extracted_name" not in accuracy_cache._SELECT


def test_provider_cases():
    creds_footer = [{"value": "MD", "accepted": True, "region": "footer"}]
    creds_header = [{"value": "MD", "accepted": True, "region": "header"}]
    unsigned = {"signature_present": False}
    assert cases.provider_cases(signature=unsigned, credential_rows=creds_footer, esig_rows=[], note_end=False) == [
        "P1 credentials_no_signature"]
    # A provider named in the page header is not a signing line.
    assert cases.provider_cases(signature=unsigned, credential_rows=creds_header, esig_rows=[], note_end=False) == []
    assert cases.provider_cases(signature=unsigned, credential_rows=[], esig_rows=[], note_end=True) == [
        "P2 note_end_unsigned"]
    assert cases.provider_cases(signature={"signature_present": True, "confidence": 0.3}, credential_rows=[],
                                esig_rows=[], note_end=True) == ["P3 low_confidence"]
    assert cases.provider_cases(signature=unsigned, credential_rows=[], note_end=False,
                                esig_rows=[{"source": "handwritten_reread", "accepted": True}]) == ["P4 handwritten_unused"]


def test_provider_answer_and_final_overlay():
    text = "Assessment and plan ... Jane Smith MD"
    got = stage.provider_answer({"signed": True, "provider_name": "Jane Smith", "credentials": "MD", "confidence": 0.8},
                                text, False, None, 1.0)
    assert got["signed"] and got["name"] == "Jane Smith" and not got["agrees"] and got["confidence"] == 0.8
    # A name not in the OCR text is dropped; the signature stands.
    assert stage.provider_answer({"signed": True, "provider_name": "Mary Major"}, text, False, None, 1.0)["name"] is None
    assert stage.provider_answer({"signed": "yes"}, text, False, None, 1.0) is None

    rows = {4: {"signature_present": False, "provider_name": None, "llm_method": "llm", "llm_signature_present": True,
                "llm_provider_name": "Jane Smith", "llm_provider_credentials": "MD", "llm_confidence": 0.8,
                "llm_detail": {"based_on": {"signed": False, "name": None}}}}
    assert values.apply_to_signatures(rows) == {4}
    assert rows[4]["signature_present"] is True and rows[4]["signers"] == [{"name": "Jane Smith", "credentials": "MD"}]


def test_one_call_per_page_asks_every_flagged_module():
    page = {"page_name": "p1.png", "id": 1}
    facts = {"provider": {"x": 1}, "dos": {"y": 2}}
    messages = stage.page_messages("chart", page, facts, "some text", "text")
    asked = messages[1]["content"][0]["text"]
    assert asked == "ASK: dos, provider"
    assert "### dos" in messages[0]["content"] and "### provider" in messages[0]["content"]
    assert "### member" not in messages[0]["content"]

    got = {"json": {"dos": {"dos_from": "2024-03-01"}, "provider": "no"}, "model": "m", "tokens": {"in": 5}}
    split = stage.split_answer(got, ["dos", "provider"])
    assert split["dos"]["json"] == {"dos_from": "2024-03-01"}
    assert "error" in split["provider"] and "tokens" not in split["dos"]
    assert stage.split_answer({"error": "HTTP 500"}, ["member"])["member"]["error"] == "HTTP 500"


def test_usage_row_names_the_modules_of_the_call():
    from common import llm_usage

    row = llm_usage.row(3, "extraction", "llm_assist", "gpt-5-mini", {"in": 100, "out": 10}, modules="dos, member")
    assert row["modules"] == "dos, member" and row["module"] == "extraction"
    assert "modules" not in llm_usage.row(3, "blank_junk", "x", "gpt-5-mini", {"in": 1})
