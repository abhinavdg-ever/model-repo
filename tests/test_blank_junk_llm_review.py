"""review_llm_bj (2026-12-05, user): which pages go to the LLM, and the review module's prompt."""
import json

import modules.blank_junk.stage as stage
from modules.blank_junk import llm_review


def _entry(verdict, rule, confidence, p_keep, p_junk, notes=None):
    return {"verdict": verdict, "rule": rule, "confidence": confidence,
            "model": {"p_keep": p_keep, "p_junk": p_junk, "p_blank": 0.0}, "notes": notes or {}}


def test_rules_and_model_disagreeing_or_low_confidence_go_to_review():
    # Page 28's shape: a short-page junk the model keeps at 94%.
    assert stage.review_llm_reasons(_entry("Others", "S6", 0.37, 0.94, 0.03))
    # Page 44's shape: kept by the model service's protocol keep, p(junk) 91%.
    assert stage.review_llm_reasons(_entry("Main", "O1", 0.30, 0.05, 0.91, {"review_required": True}))
    # Agreeing and sure: no review.
    assert stage.review_llm_reasons(_entry("Main", "G6", 0.95, 0.97, 0.02)) == []
    # Measured blanks and duplicates never go.
    assert stage.review_llm_reasons(_entry("Blank", "R1c", 0.2, 0.95, 0.0)) == []
    assert stage.review_llm_reasons(_entry("Duplicate", "duplicate", 0.3, 0.95, 0.0)) == []


def test_the_review_module_sends_previous_current_and_next(tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    votes = {"pages": {
        "1.png": {"page_number": 1, "final": {"decision": "Main", "pass": 2, "review": "ok"}},
        "2.png": {"page_number": 2, "final": {"decision": "Others", "rule": "S6", "pass": 2, "confidence": 0.37,
                                              "review": "review_llm_bj", "review_reasons": ["x"]},
                  "pass_2": {"model": {"p_keep": 0.94, "p_junk": 0.03, "p_blank": 0.03}}},
        "3.png": {"page_number": 3, "final": {"decision": "Main", "pass": 2, "review": "ok"}},
    }}
    (staging / "blank_junk.json").write_text(json.dumps(votes), encoding="utf-8")
    monkeypatch.setattr(llm_review, "staging_dir", lambda chart: staging)
    monkeypatch.setattr(llm_review, "page_texts", lambda chart: {"1.png": "first", "2.png": "second", "3.png": "third"})
    monkeypatch.setattr(llm_review, "image_part", lambda chart, name: None)
    assert llm_review.review_pages(votes) == ["2.png"]
    messages = llm_review.messages("c", votes, "2.png", {"1.png": "first", "2.png": "second", "3.png": "third"})
    text = " ".join(p["text"] for p in messages[1]["content"] if p["type"] == "text")
    assert text.index("PREVIOUS") < text.index("CURRENT") < text.index("NEXT") and "third" in text
    assert "handwritten" in messages[0]["content"]
    monkeypatch.setattr(llm_review, "ask", lambda m: {"verdict": "main", "junk_kind": None, "confidence": 0.9,
                                                       "reason": "diagnoses of its own"})
    result = llm_review.review_chart("c")
    page = result["pages"]["2.png"]
    assert page["agrees_with_rules"] is False and result["disagreements"] == 1
    assert (staging / llm_review.OUTPUT_FILE).is_file()
    dry = llm_review.review_chart("c", dry_run=True)
    assert dry["pages"]["2.png"]["llm"].startswith("dry run")


def test_parse_keeps_the_junk_kind_only_for_junk():
    assert llm_review.parse('{"verdict": "junk", "junk_kind": "Cards", "confidence": 0.8, "reason": "card"}')["junk_kind"] == "Cards"
    assert llm_review.parse('{"verdict": "main", "junk_kind": "Cards", "confidence": 0.8}')["junk_kind"] is None
    assert llm_review.parse("not json") is None


def test_image_only_input_skips_the_ocr_text_where_an_image_is_sent(monkeypatch):
    """2026-12-05 (user): --input image sends the pages' images without their OCR text; a page
    without an image still goes as text."""
    votes = {"pages": {"1.png": {}, "2.png": {}, "3.png": {}}}
    texts = {"1.png": "first", "2.png": "second", "3.png": "third"}
    image = {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA=="}}
    monkeypatch.setattr(llm_review, "image_part", lambda chart, name: None if name == "3.png" else image)
    parts = llm_review.messages("c", votes, "2.png", texts, send="image")[1]["content"]
    sent = " ".join(p["text"] for p in parts if p["type"] == "text")
    assert "first" not in sent and "second" not in sent and "third" in sent
    assert sum(p["type"] == "image_url" for p in parts) == 2
    both = llm_review.messages("c", votes, "2.png", texts, send="both")[1]["content"]
    assert "second" in " ".join(p["text"] for p in both if p["type"] == "text")


def test_cost_uses_the_list_price_without_price_settings(monkeypatch):
    monkeypatch.delenv("PRICE_LLM_GPT_5_MINI_IN_PER_1000", raising=False)
    monkeypatch.delenv("PRICE_LLM_GPT_5_MINI_OUT_PER_1000", raising=False)
    assert llm_review.cost({"in": 4000, "cached_in": 0, "out": 50}, "gpt-5-mini") == round((4000 * 0.00028 + 50 * 0.0022) / 1000, 6)


def test_llm_usage_json_rows_per_call_and_one_overall_row(tmp_path, monkeypatch):
    """2026-12-05 (user): staging/llm_usage.json -- page, module, model, input, output, cost; a
    re-run replaces its own step's rows; the last row is the overall total."""
    from common import llm_usage

    monkeypatch.delenv("PRICE_LLM_GPT_5_MINI_IN_PER_1000", raising=False)
    monkeypatch.delenv("PRICE_LLM_GPT_5_MINI_OUT_PER_1000", raising=False)
    monkeypatch.setattr(llm_usage, "path_for", lambda chart: tmp_path / "llm_usage.json")
    t = {"in": 4000, "cached_in": 1000, "out": 50, "reasoning": 0}
    llm_usage.record("c", "blank_junk", "llm_review", [llm_usage.row(28, "blank_junk", "llm_review", "gpt-5-mini", t)])
    llm_usage.record("c", "blank_junk", "short_page_judge", [llm_usage.row(5, "blank_junk", "short_page_judge", "gpt-5-mini", t)])
    llm_usage.record("c", "blank_junk", "llm_review", [llm_usage.row(44, "blank_junk", "llm_review", "gpt-5-mini", t)])
    body = json.loads((tmp_path / "llm_usage.json").read_text(encoding="utf-8"))
    rows = body["rows"]
    assert [r["page"] for r in rows] == [5, 44, "OVERALL"]
    one = round((3000 * 0.00028 + 1000 * 0.00003 + 50 * 0.0022) / 1000, 6)
    assert rows[0]["cost"] == one and rows[0]["input_tokens"] == 4000 and rows[0]["output_tokens"] == 50
    assert rows[-1]["calls"] == 2 and rows[-1]["input_tokens"] == 8000 and rows[-1]["cost"] == round(2 * one, 6)
    assert rows[0]["module"] == "blank_junk" and rows[0]["model"] == "gpt-5-mini"
