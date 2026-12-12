"""The one LLM stage (2026-12-06, user; stage name llm_assist): flags, budget, input form, prompts, answer
checks, and how Final reads it. Made-up values only."""
from __future__ import annotations

from common import llm_flags
from modules.llm_assist import cases, layout, prompts, stage, values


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
    assert names.index("dos_extract") < names.index("llm_page_type") < names.index("continuity")
    assert names.index("llm_page_type") < names.index("imaging_final")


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


def test_provider_answer_and_final_overlay():
    text = "Assessment and plan ... Jane Smith MD"
    got = stage.provider_answer({"signed": True, "provider_name": "Jane Smith", "credentials": "MD", "confidence": 0.8,
                                 "position": "end"}, text, False, None, 1.0)
    assert got["signed"] and got["name"] == "Jane Smith" and not got["agrees"] and got["confidence"] == 1.0  # 2026-12-08: the higher of the LLM (0.8) and the previous (1.0)
    # A name not in the OCR text is dropped; the signature stands.
    # 2026-12-09: a signature the page itself does not show (no signature words, the name not at its end) is refused.
    assert stage.provider_answer({"signed": True, "provider_name": "Mary Major"}, text, False, None, 1.0) is None
    assert stage.provider_answer({"signed": "yes"}, text, False, None, 1.0) is None

    rows = {4: {"signature_present": False, "provider_name": None, "llm_method": "llm", "llm_signature_present": True,
                "llm_provider_name": "Jane Smith", "llm_provider_credentials": "MD", "llm_confidence": 0.8,
                "llm_detail": {"based_on": {"signed": False, "name": None}}}}
    assert values.apply_to_signatures(rows) == {4}
    assert rows[4]["signature_present"] is True and rows[4]["signers"] == [{"name": "Jane Smith", "credentials": "MD"}]


def test_usage_row_names_the_modules_of_the_call():
    from common import llm_usage

    row = llm_usage.row(3, "extraction", "llm_assist", "gpt-5-mini", {"in": 100, "out": 10}, modules="dos, member")
    assert row["modules"] == "dos, member" and row["module"] == "extraction"
    assert "modules" not in llm_usage.row(3, "blank_junk", "x", "gpt-5-mini", {"in": 1})


# --- 2026-12-06: the one LLM stage ---------------------------------------------------------------


def _flags(code, confidence):
    return [llm_flags.flag(code, confidence)]


def test_plan_asks_switched_on_modules_within_the_budget_worst_first():
    flagged = {1: {"dos": _flags("D1", 0.55)}, 2: {"member": _flags("M1", 0.10)},
               3: {"provider": _flags("P1", None), "dos": _flags("D5", 0.60)}, 4: {"blank_junk": _flags("B2", 0.2)},
               5: {"member": _flags("M1", 0.70)}}
    on = {"readability": True, "blank_junk": False, "dos": True, "member": True, "provider": True}
    got = stage.plan(flagged, on, total_pages=8, budget_pct=25)
    assert got["budget"] == 2
    # member 0.10 is at or under 50%: outside the limit; the limit (2) takes 3 (a missing one reads
    # 0.5) then 1 (0.55)
    assert got["send"] == {2: ["member"], 3: ["dos", "provider"], 1: ["dos"]}
    assert got["over_budget"] == {5: ["member"]}
    assert got["off"] == {4: ["blank_junk"]}
    assert stage.plan(flagged, on, total_pages=8, budget_pct=0)["send"] == {2: ["member"]}
    assert len(stage.plan(flagged, on, total_pages=8, budget_pct=100)["send"]) == 4
    # 2026-12-09 (user: "For provider, member and page also <50% ... Combined call for all the metrics
    # flagged"): a page type / DOS / member / provider flag at or under 50% sends the page whatever the
    # limit, every flagged metric in its one call
    flagged[1] = {"dos": _flags("D1", 0.35), "member": _flags("M1", 0.9)}
    got = stage.plan(flagged, on, total_pages=8, budget_pct=0)
    assert got["send"][1] == ["dos", "member"] and 1 not in got["over_budget"]
    flagged[6] = {"provider": _flags("P2", 0.4), "dos": _flags("D2", 0.8)}
    assert stage.plan(flagged, on, total_pages=8, budget_pct=0)["send"][6] == ["dos", "provider"]


def test_worst_confidence_reads_a_missing_one_as_half():
    assert stage.worst_confidence({"provider": _flags("P1", None)}) == 0.5
    assert stage.worst_confidence({"dos": _flags("D1", 0.3), "provider": _flags("P1", None)}) == 0.3


def test_the_image_goes_for_readability_provider_or_a_handwritten_page():
    assert stage.wants_image(["readability"], "printed", True)
    assert stage.wants_image(["dos", "provider"], "printed", True)
    assert stage.wants_image(["dos"], "handwritten", True) and stage.wants_image(["dos"], "Mixed", True)
    assert stage.wants_image(["dos"], "printed", False)  # no text at all
    assert not stage.wants_image(["dos", "member"], "printed", True)


def test_flags_line_carries_codes_and_numbers_only():
    flags = {"dos": [llm_flags.flag("D5", 0.42, dates=3)], "member": _flags("M1", 0.2)}
    assert stage.flags_line(flags, ["dos", "member"]) == "D5 (confidence 0.42, dates 3); M1 (confidence 0.2)"
    assert stage.flags_line(flags, ["provider"]) == "none"


def test_candidates_are_numbered_accepted_first():
    rows = [{"key": "Printed", "value": "2024-01-09", "accepted": False},
            {"key": "DOS", "value": "2024-01-02", "accepted": True, "sentence": "x" * 500}]
    got = stage.candidates(rows, "key", "value", "sentence")
    assert [c["n"] for c in got] == [1, 2] and got[0]["key"] == "DOS" and len(got[0]["sentence"]) == 240


def test_the_system_prompt_is_fixed_and_filled_from_the_extractor_keys():
    text = prompts.system_prompt()
    assert "<<" not in text and text == prompts.system_prompt()
    for block in ("### readability", "### blank_junk", "### dos", "### member", "### provider"):
        assert block in text


def test_messages_ask_flags_facts_page_and_give():
    image = {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA", "detail": "high"}}
    msgs = stage.messages(["dos", "provider"], "D1 (confidence 0.3)", {"dos": {"candidates": []}}, image=image, text=None)
    parts = msgs[1]["content"]
    assert parts[0]["text"].startswith("ASK: dos, provider. Answer with exactly these top-level keys") and parts[1]["text"] == "FLAGS: D1 (confidence 0.3)"
    assert parts[2]["text"].startswith("FACTS") and image in parts
    assert parts[-1]["text"].startswith("Give: dos:") and "provider:" in parts[-1]["text"]
    assert sum(1 for p in parts if p.get("type") == "image_url") == 1
    # blank / junk: previous, current and next page as layout text.
    msgs = stage.messages(["blank_junk"], "B2", {}, image=None, text=("[text] b", "docling"),
                          previous=("[text] a", "docling"), following=("[text] c", "docling"))
    texts = [p["text"] for p in msgs[1]["content"]]
    assert any(t.startswith("PREVIOUS PAGE") for t in texts) and any(t.startswith("NEXT PAGE") for t in texts)
    assert any(t.startswith("CURRENT PAGE -- full layout text (Docling") for t in texts)


def test_split_answer_per_module():
    got = {"json": {"dos": {"dos_from": "2024-03-01"}, "provider": "no"}, "model": "m", "tokens": {"in": 5}}
    split = stage.split_answer(got, ["dos", "provider"])
    assert split["dos"]["json"] == {"dos_from": "2024-03-01"}
    assert "error" in split["provider"] and "tokens" not in split["dos"]
    assert stage.split_answer({"error": "HTTP 500"}, ["member"])["member"]["error"] == "HTTP 500"


def test_confidence_agree_and_change():
    assert stage.combined_confidence(0.6, 0.8, True) == 0.9  # 0.92, at most 0.90 (2026-12-11)
    assert stage.combined_confidence(0.99, 0.8, True) == 0.9  # at most 0.90 unless it was over (2026-12-11)
    assert stage.combined_confidence(0.99, 0.2, False) == 0.4  # +0.20 at most (2026-12-11)
    assert stage.combined_confidence(0.7, 0.2, False) == 0.4  # +0.20 at most (2026-12-11)
    assert stage.stated({}) == 0.5


def test_readability_no_needs_a_visible_cause():
    no = stage.readability_answer({"readable": False, "cause": "faint", "confidence": 0.8}, True, 0.6)
    assert no["is_readable"] is False and no["cause"] == "faint" and not no["agrees"] and no["confidence"] == 0.8
    guess = stage.readability_answer({"readable": False, "cause": None, "confidence": 0.9}, False, 0.6)
    assert guess["is_readable"] is True and guess["confidence"] == 0.7 and guess["review"]
    yes = stage.readability_answer({"readable": True, "confidence": 0.6}, True, 0.8)
    assert yes["agrees"] and yes["confidence"] == 0.9 and yes["method"] == "llm"
    assert stage.readability_answer({"readable": "yes"}, True, 0.5) is None


def test_blank_junk_answer_maps_verdict_and_subtype():
    got = stage.blank_junk_answer({"verdict": "junk", "junk_subtype": "fax", "confidence": 0.8}, "not_blank_junk", 0.4)
    assert got == {"flag": "junk", "junk_subtype": "Letter/Fax", "agrees": False, "confidence": 0.6}  # 0.40 + 0.20
    assert stage.blank_junk_answer({"verdict": "junk", "junk_subtype": "made up"}, "junk", 0.4)["junk_subtype"] == "Others"
    main = stage.blank_junk_answer({"verdict": "main", "confidence": 0.3}, None, 0.45)
    assert main["flag"] == "not_blank_junk" and main["agrees"] and main["confidence"] == 0.45  # agrees with an unsure 0.45: no compounding (2026-12-09)
    assert stage.blank_junk_answer({"verdict": "maybe"}, "junk", 0.4) is None


def test_dos_answer_takes_a_candidate_or_a_date_on_the_page():
    numbered = [{"n": 1, "dos_from": "2024-03-01", "key": "DOS", "tier": "service"},
                {"n": 2, "dos_from": "2024-03-09", "key": "Visit Date", "tier": "service"}]
    by_number = stage.dos_answer({"dos_from": None, "candidate": 2, "confidence": 0.8}, "2024-03-01", None, 0.3, numbered, "")
    assert by_number["from"] == "2024-03-09" and by_number["candidate"] == 2 and not by_number["agrees"]
    on_page = stage.dos_answer({"dos_from": "2024-04-05", "confidence": 0.7,
                                "proof": {"key": "Date of Service", "line": "Date of Service: 04/05/2024"}}, None, None, None, numbered,
                               "Date of Service: 04/05/2024")
    assert on_page["from"] == "2024-04-05" and on_page["to"] == "2024-04-05"
    assert stage.dos_answer({"dos_from": "2024-04-06"}, None, None, None, numbered, "Date of Service: 04/05/2024") is None
    assert stage.dos_answer({"dos_from": "not a date"}, None, None, None, numbered, "") is None
    agreed = stage.dos_answer({"dos_from": "2024-03-01", "confidence": 0.6}, "2024-03-01", None, 0.8, numbered, "")
    assert agreed["agrees"] and agreed["confidence"] == 0.8  # 0.90, less 0.10: several dates on offer
    assert stage.dos_answer({"dos_from": None, "confidence": 0.7}, "2024-03-02", None, 0.4, numbered, "")["from"] is None


def test_member_answer_refuses_a_name_not_on_the_page():
    text = "Patient: Jane Q Doe  DOB 01/02/1950  Guarantor: John Roe"
    ok = stage.member_answer({"patient_name": "Jane Doe", "patient_dob": "1950-01-02", "confidence": 0.8},
                             text, "John Roe", None, 0.4)
    assert ok["name"] == "Jane Doe" and ok["dob"] == "1950-01-02" and not ok["agrees"]
    assert stage.member_answer({"patient_name": "Mary Major"}, text, "John Roe", None, 0.4) is None
    # Handwritten page: a name the OCR missed is accepted when it is a known candidate.
    assert stage.member_answer({"patient_name": "Mary Major"}, text, None, None, 0.4, ("Major, Mary",))["name"] == "Mary Major"


def test_member_ambiguous_keeps_extracted_and_lists_both_names():
    got = stage.member_answer({"ambiguous": True, "matches_requested": "unclear",
                               "names": [{"name": "Jane Doe", "dob": "1950-01-02"}, {"name": "J Doe", "dob": None}]},
                              "", "Jane Doe", "1950-01-02", 0.9)
    assert got["ambiguous"] and got["name"] == "Jane Doe" and got["confidence"] == 0.6 and len(got["names"]) == 2
    assert stage.member_answer({"same_person": "unclear"}, "", "Jane Doe", None, 0.3)["confidence"] == 0.3


def test_provider_signature_in_the_middle_is_not_the_page_signature():
    got = stage.provider_answer({"signed": True, "provider_name": "Jane Smith", "position": "middle", "confidence": 0.9},
                                "Jane Smith MD", True, "Jane Smith", 0.5)
    assert got["signed"] is False and got["name"] is None and not got["agrees"]


def test_layout_text_engine_order_and_shared_engine():
    import json

    raws = {"azuredocintel": None, "docling": json.dumps({"markdown": "# Progress Note\n| a | b |\n|---|---|\nplain line"}),
            "tesseract": "line one\nline two"}
    text, engine = layout.layout_text(raws)
    assert engine == "docling"
    assert "[section_header] Progress Note" in text and "[table]" in text and "| a | b |" in text
    assert layout.layout_text(raws, "tesseract") == ("[text] line one\n[text] line two", "tesseract")
    assert layout.shared_engine([raws, {"tesseract": "x"}]) == "tesseract"
    assert layout.best_engine({}) is None


def test_flags_file_replaces_a_module_section(tmp_path, monkeypatch):
    from common import config

    monkeypatch.setattr(config, "staging_dir", lambda chart: tmp_path / chart / "staging")
    llm_flags.record("c1", "dos", {5: _flags("D1", 0.3), 6: []})
    llm_flags.record("c1", "member", {5: _flags("M1", 0.2)})
    assert llm_flags.read("c1") == {5: {"dos": _flags("D1", 0.3), "member": _flags("M1", 0.2)}}
    llm_flags.record("c1", "dos", {})
    assert llm_flags.read("c1") == {5: {"member": _flags("M1", 0.2)}}


def test_final_reads_the_llm_readability_only_when_answered():
    from modules.imaging_final.stage import readability_llm

    q = {"quality_detail": {"readability_llm": {"is_readable": False, "confidence": 0.8, "method": "llm"}}}
    assert readability_llm(q) == {"is_readable": False, "confidence": 0.8}
    assert readability_llm({"quality_detail": '{"readability_llm": {"method": "rules", "is_readable": true}}'}) == {}
    assert readability_llm({}) == {}


def test_status_names_every_module_and_the_budget():
    got = stage.status()
    assert set(got["modules"]) == {"readability", "blank_junk", "dos", "member", "provider", "page_type", "rotation", "continuity"}
    assert "budget_pct" in got and "key" not in got
