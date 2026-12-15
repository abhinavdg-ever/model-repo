"""The blank / junk LLM judge for short pages (2026-11-23, user: BLANK_JUNK_LLM). No network: the
call is replaced. Made-up text only."""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "core-pipeline"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

import modules.blank_junk.stage as stage  # noqa: E402
from modules.blank_junk import llm_judge, method  # noqa: E402

KEEP = {"bert": {"p_keep": 0.9, "p_junk": 0.1, "p_blank": 0.0, "top_junk_label": "",
                 "service": {"flag": "KEEP", "subclass": "", "confidence": 0.9, "decision_reason": "argmax"}}}
NOTE = ("Progress Note\n## Chief Complaint\nmade up cough\n## History of Present Illness\n"
        + "\n".join(f"made up history line {i}" for i in range(30))
        + "\n## Assessment and Plan\nmade up plan line one\nmade up plan line two\n")
SHORT = "made up knee effusion follow up two weeks"


def _run(monkeypatch, texts, answer):
    calls = []
    monkeypatch.setattr(stage, "model_scores", lambda text, docling=None: KEEP)
    monkeypatch.setattr(llm_judge, "ready", lambda: True)

    def fake(chart_id, messages, page_id=None):
        calls.append((chart_id, messages))
        return answer

    monkeypatch.setattr(llm_judge, "judge", fake)
    pages = [{"id": i, "page_name": f"{i}.jpg", "page_number": i} for i in texts]
    inputs = {i: method.PageInputs(text="", pass_no=2) for i in texts}
    for i in texts:
        inputs[i].content_bottom = 0.9 if len(texts[i]) > 400 else 0.12
    rows = stage._classify(pages, texts, set(texts), inputs=inputs, signed_ids=set(), signatures={},
                           find_duplicates=True, chart_id=7)
    return {r["page_id"]: r for r in rows}, calls


def test_pass_two_never_calls_the_llm_it_flags_the_page(monkeypatch):
    # 2026-12-06 (user; Overview stage 9): the short-page judge no longer calls the LLM in blank_junk;
    # the page is flagged (B1 / B2) and the one LLM stage asks it.
    rows, calls = _run(monkeypatch, {1: NOTE, 2: SHORT}, {"verdict": "junk", "confidence": 0.97, "reason": "x"})
    assert calls == []
    for row in rows.values():
        for found in (row.get("votes") or {}).get("llm_flags") or []:
            assert found["code"] in ("B1", "B2") and "text" not in found


def test_a_debatable_short_page_is_a_case_for_the_stage_llm(monkeypatch):
    unsure = {"bert": {"p_keep": 0.35, "p_junk": 0.4, "p_blank": 0.25, "top_junk_label": "",
                       "service": {"flag": "JUNK", "subclass": "", "confidence": 0.4, "decision_reason": "argmax"}}}
    monkeypatch.setattr(stage, "model_scores", lambda text, docling=None: unsure)
    monkeypatch.setattr(llm_judge, "judge", lambda *a, **k: (_ for _ in ()).throw(AssertionError("called")))
    pages = [{"id": i, "page_name": f"{i}.jpg", "page_number": i} for i in (1, 2)]
    texts = {1: NOTE, 2: SHORT}
    inputs = {i: method.PageInputs(text="", pass_no=2) for i in texts}
    for i in texts:
        inputs[i].content_bottom = 0.9 if len(texts[i]) > 400 else 0.12
    rows = {r["page_id"]: r for r in stage._classify(pages, texts, set(texts), inputs=inputs, signed_ids=set(),
                                                      signatures={}, find_duplicates=True, chart_id=7)}
    assert rows[2]["flag"] == "junk" and float(rows[2]["confidence"]) < 0.5
    # 2026-12-12 (user; overhaul doc stage 3): the stage records what the LLM's cases read -- the
    # deciding rule and the model's p(junk), numbers only -- and the case goes to the LLM in the stage.
    from modules.blank_junk import llm_cases

    assert rows[2]["votes"]["p_junk"] == 0.4 and rows[2]["votes"].get("rule")
    case = llm_cases.detect(rows[2], text=SHORT, layout=None, previous_row=rows[1], previous_layout=None,
                            next_row=None, headers=())
    assert case is not None and case.task in ("bj_spill_over", "bj_overturned")
    assert "llm_flags" not in rows[2]["votes"]


def test_usage_is_recorded_and_the_answer_parsed(monkeypatch):
    from apps.worker import usage

    monkeypatch.setattr(llm_judge, "settings", lambda: {"enabled": True, "endpoint": "https://made-up", "key": "k",
                                                       "deployment": "gpt-made-up", "api_version": "2024-10-21"})
    monkeypatch.setattr(llm_judge, "_post", lambda url, key, body: {
        "choices": [{"message": {"content": '{"verdict": "main", "confidence": 0.8, "reason": "plan continued"}'}}],
        "usage": {"prompt_tokens": 900, "completion_tokens": 30, "prompt_tokens_details": {"cached_tokens": 100}}})
    usage.take_llm(99)
    out = llm_judge.judge(99, llm_judge.prompt(NOTE, None, SHORT, [method.Line(SHORT, 0.05, 0.07)]), page_id=5)
    assert out == {"verdict": "main", "confidence": 0.8, "reason": "plan continued",
                   # 2026-12-05 (user): the tokens go with the answer, for staging/llm_usage.json.
                   "model": "gpt-made-up", "tokens": {"in": 900, "cached_in": 100, "out": 30, "reasoning": 0}}
    # 2026-12-06 (user): on the page's page_usage row too.
    assert usage.take_llm(99) == [{"deployment": "gpt-made-up", "page_id": 5, "outcome": "ok", "modules": ["blank_junk"], "cases": [],
                                   "in": 900, "cached_in": 100, "out": 30, "reasoning": 0}]


def test_off_or_unconfigured_is_reported_without_the_key(monkeypatch):
    monkeypatch.setattr(llm_judge, "settings", lambda: {"enabled": True, "endpoint": "", "key": "secret",
                                                       "deployment": "", "api_version": "x"})
    s = llm_judge.status()
    assert s["ready"] is False and "AZURE_OPENAI_ENDPOINT" in s["reason"] and "secret" not in str(s)
    assert llm_judge.parse("not json") is None and llm_judge.parse('{"verdict": "maybe"}') is None


def test_a_gpt5_deployment_gets_the_reasoning_parameters():
    """2026-11-23 (user): gpt-5-mini on Azure OpenAI -- no temperature, max_completion_tokens with
    room for the reasoning, a reasoning effort; older models keep temperature 0 / max_tokens."""
    body = llm_judge.request_body([], "gpt-5-mini", "minimal")
    assert "temperature" not in body and "max_tokens" not in body
    assert body["max_completion_tokens"] >= 1000 and body["reasoning_effort"] == "minimal"
    old = llm_judge.request_body([], "gpt-4o-mini")
    assert old["temperature"] == 0 and old["max_tokens"] == 200 and "reasoning_effort" not in old


CARD = ("Benefit Award Card # 8101 3360 3004 6207 Name: Jane Q Sample For Pharmacist: 1-877-889-6510 "
        "Rx Claims: OptumRx UnitedHealthcare UCard Member ID 903710875-00 "
        "RxBIN 610097 RxPCN 9999 RxGRP COS Optum Health Networks")


def test_b3_an_unsure_card_goes_to_the_llm(monkeypatch):
    # 2026-12-10 (user: "all card junk hits but not sure should go to LLM for check"): the card rule
    # junks the visual page, the model says 99.4% keep -- B3, though the page is not short.
    keep = {"bert": {"p_keep": 0.994, "p_junk": 0.006, "p_blank": 0.0, "top_junk_label": "",
                     "service": {"flag": "KEEP", "subclass": "", "confidence": 0.994, "decision_reason": "argmax"}}}
    monkeypatch.setattr(stage, "model_scores", lambda text, docling=None: keep)
    monkeypatch.setattr(llm_judge, "judge", lambda *a, **k: (_ for _ in ()).throw(AssertionError("called")))
    pages = [{"id": i, "page_name": f"{i}.jpg", "page_number": i} for i in (1, 2)]
    texts = {1: NOTE, 2: CARD}
    inputs = {1: method.PageInputs(text="", pass_no=2), 2: method.PageInputs(text="", pass_no=2, document_type="visual")}
    for i in texts:
        inputs[i].content_bottom = 0.9
    rows = {r["page_id"]: r for r in stage._classify(pages, texts, set(texts), inputs=inputs, signed_ids=set(),
                                                      signatures={}, find_duplicates=True, chart_id=7)}
    assert rows[2]["flag"] == "junk" and rows[2]["code"] == 10  # Junk / Cards
    from modules.blank_junk import llm_cases

    case = llm_cases.detect(rows[2], text=CARD, layout=None, previous_row=rows[1], previous_layout=None,
                            next_row=None, headers=())
    assert case.task == "bj_card" and case.images == ("this",)
    assert llm_cases.checked("bj_card", {"verdict": "not_card", "confidence": 0.8})["flag"] == "not_blank_junk"
