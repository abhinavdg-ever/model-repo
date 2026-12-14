"""The one LLM stage (2026-12-06, user; stage name llm_assist): flags, budget, input form, prompts, answer
checks, and how Final reads it. Made-up values only."""
from __future__ import annotations

from common import llm_flags
from modules.llm_assist import cases, layout, prompts, stage


def test_the_stage_runs_before_final():
    from apps.worker.runner import STAGE_CHAIN

    names = [name for name, _p, _f in STAGE_CHAIN]
    # 2026-12-05 (user): "continuity to take post llm inputs only" -- after DOS, before continuity.
    assert names.index("dos_extract") < names.index("llm_page_type") < names.index("continuity")
    assert names.index("llm_page_type") < names.index("imaging_final")


def test_the_accuracy_view_serves_both_extracted_values():
    from app.services import accuracy_cache

    assert "raw_extracted_name" in accuracy_cache._VIEW and "raw_extracted_name" in accuracy_cache._SELECT_RAW
    assert "raw_extracted_name" not in accuracy_cache._SELECT


def test_usage_row_names_the_modules_of_the_call():
    from common import llm_usage

    row = llm_usage.row(3, "extraction", "llm_assist", "gpt-5-mini", {"in": 100, "out": 10}, modules="dos, member")
    assert row["modules"] == "dos, member" and row["module"] == "extraction"
    assert "modules" not in llm_usage.row(3, "blank_junk", "x", "gpt-5-mini", {"in": 1})


# --- 2026-12-06: the one LLM stage ---------------------------------------------------------------


def _flags(code, confidence):
    return [llm_flags.flag(code, confidence)]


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


def test_confidence_agree_and_change():
    assert stage.combined_confidence(0.6, 0.8, True) == 0.9  # 0.92, at most 0.90 (2026-12-11)
    assert stage.combined_confidence(0.99, 0.8, True) == 0.9  # at most 0.90 unless it was over (2026-12-11)
    assert stage.combined_confidence(0.99, 0.2, False) == 0.45  # +0.25 at most (2026-12-14)
    assert stage.combined_confidence(0.7, 0.2, False) == 0.45  # +0.25 at most (2026-12-14)
    assert stage.stated({}) == 0.5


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


