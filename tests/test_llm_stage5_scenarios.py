"""LLM design stage 5 (2026-12-19, user): member, signature and DOS reasons as scenarios, per-metric budgets, one
batched call per group (5 / 6 / 7), answers in the old blocks' shape. No database, no LLM call."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist import batch, caps, final_stage  # noqa: E402


def final(**kw):
    row = {"blank_junk_flag": "not_blank_junk", "page_type": "Progress Note", "page_subtype": "Office Visit",
           "codability": "Codable", "member_name": "A B", "member_dob": "2000-01-01", "dos_from": "2024-03-01"}
    row.update(kw)
    return row


def test_old_reasons_map_to_scenarios():
    blocks = {"signature": ["last page of the note unsigned"], "dos": ["two strong dates", "low confidence"],
              "member": ["M2", "M1"]}
    got = final_stage.scenario_reasons(1, final(), blocks, encounter_first=False, closes_document=True)
    assert got["signature"] == ["sig.note_end_unsigned"]
    assert got["dos"] == ["dos.two_strong", "dos.low"]
    assert got["member"] == ["mem.two_people", "mem.low_name"]


def test_new_triggers_and_skip():
    first = final_stage.scenario_reasons(1, final(member_name=None), {}, encounter_first=True, closes_document=False)
    assert first == {"member": ["mem.missed_first"]}
    hw = final_stage.scenario_reasons(2, final(handwritten_area_pct=40, member_name=None, member_dob=None), {},
                                      encounter_first=False, closes_document=True)
    assert hw["signature"] == ["sig.handwritten"] and hw["member"] == ["mem.scan_name"]
    lists = final_stage.scenario_reasons(3, final(page_type="Immunization Record"), {}, encounter_first=False,
                                         closes_document=False)
    assert lists == {"dos": ["dos.list_page"]}
    # S7: a signature on a Non-Codable page is Skip -- no reason maps to it, never sent
    assert final_stage.scenario_reasons(4, final(codability="Non-Codable"), {"signature": ["signature on a non-codable page"]},
                                        encounter_first=False, closes_document=False) == {}


def test_budgets_always_first_then_least_sure():
    cands = [caps.Candidate(1, "sig.note_end_unsigned", 0.9), caps.Candidate(2, "sig.low_conf", 0.2),
             caps.Candidate(3, "sig.low_conf", 0.5), caps.Candidate(4, "sig.low_conf", 0.1)]
    sent, held = caps.choose("signature", cands, eligible=4)  # 60% of 4 -> 3, rounded up (2026-12-20)
    assert [c.page_id for c in sent] == [1, 2, 4] and {c.page_id for c, _ in held} == {3}


def test_facts_never_carry_the_manifest_and_take_the_template_names():
    base = {"final_type": "Progress Note > Office Visit", "name_candidates": [{"key": "Patient", "value": "X Y"}],
            "dos_candidates": [{"key": "DOS", "value": "03/01/2024"}], "final_sig_conf": 0.4, "final_dos_conf": 0.7}
    got = final_stage.scenario_facts("dos.low", base, final(handwritten_area_pct=12), next_row=None, missing="none")
    assert got["key"] == "DOS" and got["final_conf"] == 0.7 and got["page_type"] == "Progress Note > Office Visit"
    assert "provided_name" not in got and got["hw_share"] == 12.0


def test_answers_come_back_in_the_old_blocks_shape(monkeypatch):
    def ask_items(group, items, **kw):
        assert group == 6 and items[0].asked == ["sig.low_conf"]
        return {1: {"sig.low_conf": {"json": {"signed": "yes", "provider_name": "Dr X", "credentials": "MD",
                                              "confidence": 0.9, "reason": "r"}, "version": "v6", "model": "m"}}}

    monkeypatch.setattr(batch, "ask_items", ask_items)
    item = batch.Item(page_id=1, asked=["sig.low_conf"], images={"this": Path("x.png")}, as_image=True)
    got = final_stage.ask_scenarios(1, "C", {"signature": [caps.Candidate(1, "sig.low_conf")]}, lambda m, c: item)
    assert got[1]["json"]["signature"]["signed"] == "yes"
    assert got[1]["prompt_version"] == {"signature": "v6"} and got[1]["scenarios"] == {"signature": "sig.low_conf"}


def test_the_chart_call_asks_type_consistency(monkeypatch):
    from modules.llm_assist import encounter_stage, stage

    seen = {}

    def call(messages, chart_id, answers=1, schema=None):
        seen["system"] = messages[0]["content"]
        return {"json": {"changes": [{"page": 3, "to": "Progress Note > Medication List", "reason": "x"}]},
                "model": "m", "tokens": {}}

    monkeypatch.setattr(stage, "call", call)
    got = encounter_stage.ask(1, "Encounter 1 (F2F, Progress Note > Office Visit):\n3 | Medication Record | none | none | Main | no")
    assert "QUESTION: Which pages have a type that breaks their encounter" in seen["system"]
    assert got["json"]["changes"][0]["page"] == 3 and got["prompt_version"]


def test_a_changed_type_sets_codability():
    from modules.llm_assist import encounter_stage

    assert encounter_stage.codability_of("Progress Note", "Medication List")["codability"] == "Codable"


def _dos_row(value, score=0.9, tier="service", region="mid", selected=False, accepted=True, key="Date of Service"):
    return {"value": value, "dos_from": value, "score": score, "tier": tier, "region": region,
            "selected": selected, "accepted": accepted, "key": key}


def test_d4_d9_d8_d5_from_the_extraction_rows():
    sticky = final_stage.dos_source_reasons(final(), [_dos_row("2024-03-01", region="header", selected=True)])
    assert sticky["dos.sticky_header"]["header_date"] == "2024-03-01"
    weak = final_stage.dos_source_reasons(final(), [_dos_row("2024-03-01", tier="weak", score=0.6, selected=True)])
    assert weak["dos.weak_source"] == {"key": "Date of Service", "score": 0.6}
    low = final_stage.dos_source_reasons(final(), [_dos_row("2024-03-01", score=0.2, selected=True)])
    assert "dos.weak_source" in low
    many = final_stage.dos_source_reasons(final(), [_dos_row("2024-03-01", score=0.4), _dos_row("2024-04-01", score=0.3)])
    assert "dos.many_dates" in many
    stay = final_stage.dos_source_reasons(final(page_type="Lab Report", page_subtype=None, dos_to="2024-03-05"),
                                          [_dos_row("2024-03-01", tier="admit", selected=True),
                                           _dos_row("2024-03-05", tier="discharge")])
    assert stay["dos.report_in_stay"] == {"admit": "2024-03-01", "discharge": "2024-03-05"}
    sure = final_stage.dos_source_reasons(final(), [_dos_row("2024-03-01", selected=True)])
    assert sure == {}


def test_s5_a_weak_credential_on_a_closing_page():
    signed = final(signature_present=True, provider_credentials="DR")
    got = final_stage.scenario_reasons(1, signed, {}, encounter_first=False, closes_document=True)
    assert got["signature"] == ["sig.weak_credential"]
    weak = final_stage.weak_credential(final(signature_present=True, provider_credentials="NP"),
                                       [{"value": "NP", "score": 0.3, "selected": True}])
    assert weak == {"token": "NP", "token_conf": 0.3}
    assert final_stage.weak_credential(final(signature_present=True, provider_credentials="MD"),
                                       [{"value": "MD", "score": 0.9, "selected": True}]) is None
    # a middle page is never sent for its signature
    assert final_stage.scenario_reasons(1, signed, {}, encounter_first=False, closes_document=False) == {}


def test_the_new_dos_reasons_reach_scenario_reasons():
    got = final_stage.scenario_reasons(1, final(), {}, encounter_first=False, closes_document=False,
                                       dos_rows=[_dos_row("2024-03-01", region="footer", selected=True)])
    assert got == {"dos": ["dos.sticky_header"]}


def test_a_spanish_page_always_goes():
    cands = [caps.Candidate(1, "sig.low_conf", 0.1), caps.Candidate(2, "sig.low_conf", 0.9),
             caps.Candidate(3, "sig.low_conf", 0.8)]
    sent, _ = caps.choose("signature", cands, eligible=3)  # 60% of 3 -> 2 (2026-12-20)
    assert [c.page_id for c in sent] == [1, 3]
    sent, _ = caps.choose("signature", cands, eligible=3, spanish={2: 0.95})
    assert 2 in {c.page_id for c in sent}  # goes whatever its confidence (and, like Always, uses the slot)


def test_dos_and_duplicates_reason_low_the_rest_use_the_env(monkeypatch):
    from modules.llm_assist import scenarios as sc, stage

    assert sc.group_effort(7) == "low" and sc.group_effort(9) == "low"
    assert sc.group_effort(5) is None and sc.group_effort(1) is None
    sent = []
    monkeypatch.setattr(stage, "call", lambda messages, chart_id, answers=1, schema=None, effort=None:
                        sent.append(effort) or {"json": {"items": []}, "model": "m"})
    item = batch.Item(page_id=1, asked=["dos.low"], text="x")
    batch.ask_batch(7, [item], chart_id=None)
    batch.ask_batch(5, [batch.Item(page_id=1, asked=["mem.low_name"], images={})], chart_id=None)
    assert sent == ["low", None]


def test_chart_sequencing_reads_a_dict_row():
    """2026-12-20 (VM log "stage page_sequencing:1 failed ...: 0"): dict rows, no KeyError 0."""
    from common.db import upsert_chart_sequencing

    class Conn:
        def __init__(self):
            self.sql = []

        def execute(self, sql, params=None):
            self.sql.append(sql)
            return self

        def fetchone(self):
            return {"present": True}

    conn = Conn()
    upsert_chart_sequencing.__wrapped__(conn, 1, chart_name="C", method="v9", confidence=0.9, min_confidence=0.5,
                                        p_out_of_order=0.1, pages_moved=2, main_pages=10) \
        if hasattr(upsert_chart_sequencing, "__wrapped__") else upsert_chart_sequencing(
        conn, 1, chart_name="C", method="v9", confidence=0.9, min_confidence=0.5, p_out_of_order=0.1,
        pages_moved=2, main_pages=10)
    assert any("INSERT INTO chart_sequencing_results" in s for s in conn.sql)


def test_a_stage_starts_with_no_llm_rows_of_an_earlier_run(tmp_path, monkeypatch):
    """2026-12-20 (user: "do we no longer delete the older files and write again?")."""
    import common.config as config
    from apps.worker import runner
    from common import llm_answers, llm_checks

    monkeypatch.setattr(config, "staging_dir", lambda name: tmp_path / name)
    page = {"id": 1, "page_name": "1.png", "page_number": 1}
    llm_checks.record("C", "continuity", [llm_checks.row("continuity", page, "continuity", case="x", sent=True)])
    llm_checks.record("C", "rotation", [llm_checks.row("rotation", page, "rotation", case="R1", sent=True)])
    llm_answers.record("C", "duplicates", {1: {"x": 1}})
    runner._clear_llm_records("C", "continuity")
    runner._clear_llm_records("C", "duplicates")
    from common.csv_file import read_rows
    stages = {r.get("stage") for r in read_rows(llm_checks.path_for("C"))}
    assert stages == {"rotation"} and llm_answers.read("C", "duplicates") == {}


def test_a_full_rerun_keeps_only_pages_and_ocr(tmp_path, monkeypatch):
    """2026-12-20 (user: "just pages and ocr survive?")."""
    import common.config as config
    from apps.worker import runner

    monkeypatch.setattr(config, "chart_dir", lambda name: tmp_path / name)
    root = tmp_path / "C"
    for sub in ("pages", "ocr", "staging", "imaging", "corrected-pages", "debug"):
        (root / sub).mkdir(parents=True)
        (root / sub / "f.txt").write_text("x", encoding="utf-8")
    (root / "loose.json").write_text("{}", encoding="utf-8")
    assert runner._clear_working_folder("C") == 5
    assert sorted(p.name for p in root.iterdir()) == ["ocr", "pages"] and (root / "pages" / "f.txt").is_file()


def test_a_spanish_page_is_not_gibberish():
    """2026-12-20 (user: "Why this readability = No"): a Spanish questionnaire read R4 Sure No against English alone."""
    from modules.ocr.readability import gibberish

    text = ("Escala internacional de síntomas prostáticos Nombre del paciente Fecha de nacimiento Determine sus "
            "síntomas Vaciado incompleto con qué frecuencia ha tenido la sensación de que su vejiga no se vació "
            "completamente después de orinar Frecuencia durante la noche cuántas veces suele levantarse")
    got = gibberish(text)
    assert got["gibberish"] is False and got["dictionary_share"] > 0.7


def test_final_llm_lists_only_the_used_answers():
    """2026-12-20 (user: "I just want the fields LLM was asked about the page in grey")."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))
    from app.store.rows import final_llm_fields

    got = final_llm_fields(dos_from="2024-04-12", dos_to="2024-04-12", specialty="Pulmonology", category="codeable",
                           detail={"dos": {"method": "llm", "confidence": 0.9},
                                   "member": {"method": "rejected", "confidence": 0.3}})
    assert got["used"] == ["dos"] and got["sent"] == ["member"]


def test_final_takes_the_page_type_llm_answer(tmp_path, monkeypatch):
    """2026-12-20 (user: "build it"): the page type LLM's answer is Final's; a one-type encounter keeps its type."""
    import common.config as config
    from common import llm_answers
    from modules.imaging_final.stage import apply_llm_page_types

    monkeypatch.setattr(config, "staging_dir", lambda name: tmp_path / name)
    llm_answers.record("C", "llm_page_type", {
        1: {"method": "llm", "page_type": "Medication Record", "page_subtype": "Prescription Page"},
        2: {"method": "llm", "page_type": "Lab Report", "page_subtype": "Others"},
    })
    rows = {1: {"page_type": "Referral Order", "page_subtype": "Others", "blank_junk_flag": "not_blank_junk"},
            2: {"page_type": "Discharge Summary", "page_subtype": "Others", "blank_junk_flag": "not_blank_junk"},
            3: {"page_type": "Discharge Summary", "page_subtype": "Others", "blank_junk_flag": "not_blank_junk"}}
    cont = {1: {"document_seq": 1}, 2: {"document_seq": 2}, 3: {"document_seq": 2}}
    assert apply_llm_page_types("C", rows, cont) == 1
    assert (rows[1]["page_type"], rows[1]["page_subtype"], rows[1]["continuation_rule"]) == \
        ("Medication Record", "Prescription Page", "llm_page_type")
    assert rows[2]["page_type"] == "Discharge Summary"


def test_llm_assist_rows_show_the_needed_answer_both_confidences_and_flag_numbers(tmp_path, monkeypatch):
    """2026-12-20 (user): Not Found in the answer; llm_confidence beside final_confidence; flag numbers by page."""
    import common.config as config
    from common import llm_checks, llm_flags

    monkeypatch.setattr(config, "staging_dir", lambda name: tmp_path / name)
    page = {"id": 4, "page_number": 4, "page_name": "4.png"}
    llm_flags.record("C", "dos", {4: [llm_flags.flag("D1", 0.45)]}, {4: 4})
    row = llm_checks.row("llm_final", page, "dos", case="dos: dos.low", sent=True,
                         answer={"json": {"not_found": True, "wrong_because": "signature_date", "confidence": 0.93},
                                 "tokens": {"in": 10, "out": 2}},
                         method="not_found", confidence=0.7, agrees=True)
    assert row["llm_answer"] == "dos=Not Found" and row["llm_confidence"] == 0.93 and row["input_tokens"] == 10
    member = llm_checks.row("llm_final", page, "member", sent=True, answer={"json": {"names": [], "dobs": ["1946-04-24"]}})
    assert member["llm_answer"] == "member_name=Not Found; member_dob=1946-04-24"
    got = llm_checks.assist_rows("C", [row])[0]
    assert (got["llm_confidence"], got["final_confidence"]) == (0.93, 0.7)
    # 2026-12-20 (user: "#cases flagged and case as list"): the question's own cases only.
    both = llm_checks.row("llm_final", page, "member", sent=True,
                          case="dos: dos.low dos.sticky_header member: mem.missed_first mem.scan_name")
    got = llm_checks.assist_rows("C", [both])[0]
    assert (got["cases_flagged"], got["cases"]) == (2, "mem.missed_first, mem.scan_name")


def test_the_word_signature_without_a_signature_asks_the_signature_llm():
    """2026-12-20 (user): S8 -- "Signature" printed, no provider signature in Final."""
    from modules.llm_assist.final_stage import scenario_reasons

    row = {"signature_present": False, "codability": "Codable", "page_type": "Progress Note"}
    got = scenario_reasons(1, row, {}, encounter_first=False, closes_document=False, page_text="Provider Signature: ____")
    assert "sig.word_no_sig" in got.get("signature", [])
    signed = scenario_reasons(1, {**row, "signature_present": True}, {}, encounter_first=False, closes_document=False,
                              page_text="Provider Signature: Dr A")
    assert "sig.word_no_sig" not in signed.get("signature", [])


def test_a_handwritten_page_keeps_the_member_the_llm_read_off_the_image():
    """2026-12-20 (user; page 8: handwritten "Wilson Clark", DOB "Jul. 14 - 47", OCR missed both)."""
    from modules.llm_assist.final_stage import check_member

    found = {"names": ["Wilson Clark"], "dobs": ["1947-07-14"], "confidence": 0.97, "reason": "read"}
    member = {"provided_name": "Sandra Wilson Clark", "provided_dob": "1947-07-14"}
    text = "Paciente W C Fecha Nacimiento Jul 14 47"  # 2026-12-29: a one-letter misread now counts, so the OCR has no name
    assert check_member(found, {}, member, text)["names"] == 0
    got = check_member(found, {}, member, text, read_from_image=True)
    assert got["names"] == 1 and got["dob"] == "1947-07-14"


def test_readability_answers_keep_their_tokens(tmp_path, monkeypatch):
    """2026-12-20 (user: "readability llm cost still not logged")."""
    from modules.llm_assist import batch
    from modules.ocr import readability_llm

    image = tmp_path / "1.png"
    image.write_bytes(b"x")
    monkeypatch.setattr("common.config.page_image_path", lambda chart, name: image)
    monkeypatch.setattr(batch, "ask_items", lambda group, items, **k: {
        items[0].page_id: {items[0].asked[0]: {"json": {"readable": True, "confidence": 0.9}, "version": "v",
                                               "model": "m", "tokens": {"in": 100, "out": 10}}}})
    got = readability_llm.ask_all(1, "C", {1: {"page_name": "1.png"}}, {1: {"code": "Q1", "match": 0.3}}, {1: {}})
    assert got[1]["tokens"] == {"in": 100, "out": 10}


def test_the_member_name_is_shown_as_the_llm_read_it_without_added_words():
    """2026-12-20 (user): "Wilson Clark" stays "Wilson Clark" against the manifest's "Sandra Wilson Clark"."""
    from modules.llm_assist.final_stage import check_member

    member = {"provided_name": "Sandra Wilson Clark"}
    got = check_member({"names": ["Wilson Clark"], "dobs": [], "confidence": 0.9}, {}, member, "Patient: Wilson Clark")
    assert got["match"] is True and got["name"] == "Wilson Clark"
    fixed = check_member({"names": ["Clark, Sandra Wilson"], "dobs": [], "confidence": 0.9}, {}, member,
                         "Patient: Clark, Sandra Wilson")
    assert fixed["name"] == "Sandra Wilson Clark"


def test_chart_llm_cost_splits_each_call_over_its_types():
    """2026-12-20 (user: "chart_name as row, types as columns")."""
    from decimal import Decimal

    from apps.worker import usage

    calls = [{"deployment": "gpt-6-luna", "types": ["dos"], "modules": ["dos"], "in": 1000, "cached_in": 0, "out": 0,
              "reasoning": 0},
             {"deployment": "gpt-6-luna", "types": ["page_type"], "modules": [], "in": 1000, "cached_in": 0, "out": 0,
              "reasoning": 0},
             {"deployment": "gpt-6-luna", "types": ["chart"], "modules": [], "in": 1000, "cached_in": 0, "out": 0,
              "reasoning": 0}]
    row = usage.chart_cost_row({"chart_id": 1, "chart_name": "C", "pages": 9, "docintel_cost": Decimal("0.01")}, calls)
    assert row["pages"] == 9 and row["llm_calls"] == 3
    assert row["dos_cost"] == row["page_type_cost"] == row["encounter_cost"] > 0
    assert row["llm_cost"] == row["dos_cost"] * 3 and row["total_cost"] == row["llm_cost"] + Decimal("0.01")


def test_a_handwritten_page_with_no_dos_signature_or_dob_asks_the_llm():
    """2026-12-20 (user: "Handwritten page DOS not found -> LLM not sent? ... same with provider and member")."""
    import inspect

    from modules.llm_assist import final_stage, stage

    src = inspect.getsource(final_stage)
    assert 'dos.append("dos.handwritten")' in src and "    if handwritten:\n        mem.append(\"mem.scan_name\")" in src
    assert "read_from_image" in inspect.signature(stage.dos_answer).parameters
    # A date read off the image is kept though the OCR text does not hold it.
    got = stage.dos_answer({"dos_from": "2024-03-15"}, None, None, None, [], "illegible scrawl",
                           read_from_image=True)
    assert got and got.get("from") == "2024-03-15"
    assert stage.dos_answer({"dos_from": "2024-03-15"}, None, None, None, [], "illegible scrawl") is None


def test_a_visual_or_diagnostic_study_page_keeps_a_dos_with_no_key():
    """2026-12-20 (user: "For EKG and all - please ensure Date is fetched from the chart")."""
    from modules.llm_assist import final_stage, stage

    assert final_stage.dos_from_image("visual", {})
    assert final_stage.dos_from_image("printed", {"page_type": "Lab Report > Diagnostic Study > Electrocardiogram (EKG/ECG) Report"})
    assert not final_stage.dos_from_image("printed", {"page_type": "Progress Note"})
    text = "Vent rate 72 bpm\n03/15/2024 10:42\nSinus rhythm"
    kept = stage.dos_answer({"dos_from": "2024-03-15"}, None, None, None, [], text, read_from_image=True)
    assert kept and kept.get("from") == "2024-03-15" and "no_proof" not in kept
    assert "no_proof" in (stage.dos_answer({"dos_from": "2024-03-15"}, None, None, None, [], text) or {"no_proof": 1})


def test_a_partial_run_keeps_the_chart_cost_of_types_it_did_not_ask():
    """2026-12-20 (user: "doublecheck if llm_usage is correct and not undercounting"): an only / run_through run
    no longer replaces the chart's whole LLM cost with its own part."""
    import common.db as db

    seen = []

    class Conn:
        def execute(self, sql, params=None):
            seen.append(sql)

    row = {"chart_id": 1, "chart_name": "C", "pages": 9, "llm_calls": 2, "dos_cost": 0.1, "member_cost": 0.0,
           "llm_cost": 0.1, "docintel_cost": 0.0, "total_cost": 0.1}
    db.upsert_chart_llm_cost.__wrapped__(Conn(), {**row, "partial": True}) if hasattr(db.upsert_chart_llm_cost, "__wrapped__") \
        else db.upsert_chart_llm_cost(Conn(), {**row, "partial": True})
    sql = seen[-1]
    assert "member_cost = CASE WHEN EXCLUDED.member_cost > 0" in sql and "llm_calls = chart_llm_cost.llm_calls +" in sql
    assert "llm_cost = (CASE" in sql and "partial" not in sql.split("VALUES")[0]
    seen.clear()
    db.upsert_chart_llm_cost.__wrapped__(Conn(), dict(row)) if hasattr(db.upsert_chart_llm_cost, "__wrapped__") \
        else db.upsert_chart_llm_cost(Conn(), dict(row))
    assert "member_cost = EXCLUDED.member_cost" in seen[-1] and "llm_cost = EXCLUDED.llm_cost" in seen[-1]


def test_print_stamp_member_answer_reads_at_most_medium():
    # 2027-01-02 (user: "can these pages be made a bit lower on confidence?"): mem.print_stamp caps the member answer.
    page = "Printed on 01/02/2025 Sample Alex X1, 05/15/1940\nPatient Name: Alex Sample\nDOB: 05/15/1940"
    member = {"provided_name": "Alex Sample", "provided_dob": "1940-05-15"}
    found = {"names": ["Alex Sample"], "dobs": ["1940-05-15"], "confidence": 0.95}
    final = {"confidences": {"member_name": 0.85}}
    plain = final_stage.check_member(found, final, member, page)
    capped = final_stage.check_member(found, final, member, page, print_stamp=True)
    assert plain["confidence"] == 0.9 and capped["confidence"] == final_stage.PRINT_STAMP_MEMBER_CAP


def test_a_handwritten_sure_no_page_still_goes_for_member_dos_signature():
    """2027-01-02 (user): a very bad page (readability Sure No) that is handwritten still goes to the member, DOS and
    signature LLM; a printed Sure No page still never goes."""
    from modules.llm_assist import final_stage as fs

    assert fs.sure_no_handwritten({"handwritten_area_pct": 60}, "")
    assert fs.sure_no_handwritten({"handwritten_area_pct": 5}, "Handwritten")
    assert not fs.sure_no_handwritten({"handwritten_area_pct": 5}, "Printed")
    assert fs.SURE_NO_HANDWRITTEN_METRICS == {"member", "dos", "signature"}


def test_the_handwritten_readability_prompt_judges_how_much_reads():
    import json
    from pathlib import Path

    canon = Path(__file__).resolve().parents[1] / "core-pipeline/resources/canon/llm_scenarios.json"
    text = json.dumps(json.loads(canon.read_text(encoding="utf-8")))
    assert "Handwriting alone is no reason for not readable" in text


def test_an_llm_answer_of_the_same_l1_without_l2_keeps_finals_l2():
    """2027-01-02 (user: "LLM is converting some genuine L2s into Others saying it is continue")."""
    from modules.llm_assist import final_stage as fs

    row = {"page_type": "Progress Note", "page_subtype": "Lab and Imaging Results"}
    for sub in ("Others", None, ""):
        values, _ = fs.page_type_change(1, row, {"page_type": "Progress Note", "page_subtype": sub, "confidence": 0.9},
                                        "", {}, ({}, {}, {}))
        assert values.get("page_subtype") == "Lab and Imaging Results"
    values, _ = fs.page_type_change(1, row, {"page_type": "Progress Note", "page_subtype": "Signature",
                                             "confidence": 0.9}, "", {}, ({}, {}, {}))
    assert values.get("page_subtype") == "Signature"  # a real L2 from the LLM still applies


def test_the_encounter_check_never_clears_an_l2_with_a_bare_l1():
    from modules.llm_assist import encounter_stage as es

    finals = {10: {"page_type": "Progress Note", "page_subtype": "Signature"}}
    kept, refused = es.check([{"page": 1, "to": "Progress Note", "reason": "continues the note"}], {1: 10}, finals, {})
    assert kept == {} and refused and "L2 kept" in refused[0]["why"]
