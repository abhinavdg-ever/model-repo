"""Plain-English staging files (2026-11-29, user): every staging JSON starts with 'about' and a
'summary' (status, rule, probability, features in words); STAGING_DEBUG sends staging/ out."""
from __future__ import annotations

import json

import modules.blank_junk.stage as stage  # noqa: F401  — puts the blank_junk lib on sys.path

from common import staging_files as sf
from method import PageInputs, decide  # noqa: E402


def _row(page_id, name, inputs):
    v = decide(inputs)
    return stage._row_for({"id": page_id, "page_name": name, "page_number": page_id}, code=v.code,
                          reason=v.reason, confidence=v.confidence, votes=v.votes, strength=v.strength)


def test_helpers():
    assert sf.pct(0.934) == "93%" and sf.pct(42.0) == "42%" and sf.pct(None) is None
    assert sf.yes_no(True) == "Yes" and sf.yes_no(0) == "No" and sf.yes_no(None) is None
    assert sf.drop_empty({"a": None, "b": 0, "c": [], "d": "x"}) == {"b": 0, "d": "x"}
    body = sf.with_summary({"pages": {}, "version": 1, "chart_name": "c"}, {"what": "w"}, [{"page": "1"}])
    assert list(body) == ["version", "chart_name", "about", "summary", "pages"]


def test_blank_junk_summary(monkeypatch, tmp_path):
    monkeypatch.setattr(stage, "staging_dir", lambda chart: tmp_path)
    rows = [_row(1, "1.png", PageInputs(text="Patient: X\n3", pass_no=1, document_type="printed",
                                         edge_lines={"top": 1, "bottom": 1, "body_ink": False}))]
    stage._write_votes("c", 1, rows, skipped={"2.png": "handwritten"})
    body = json.loads((tmp_path / "blank_junk.json").read_text(encoding="utf-8"))
    assert list(body)[:5] == ["version", "chart_name", "updated_at", "about", "summary"]
    assert "pages" in body and body["pages"]["1.png"]["final"]["rule"] == "R1d"
    one, two = body["summary"]
    assert one["status"] == "Blank" and one["rule"] == "R1d"
    assert one["rule_meaning"] == "one line at the top / bottom"
    assert one["probability"].endswith("%") and one["decided_in"] == "pass 1"
    assert one["features"]["Words"] >= 1
    assert two["status"] == "Not judged" and two["why"].startswith("skipped: handwritten")


def test_readability_summary():
    from modules.ocr import readability

    pages = [{"id": 1, "page_name": "1.png", "page_number": 1}, {"id": 2, "page_name": "2.png", "page_number": 2},
             {"id": 3, "page_name": "3.png", "page_number": 3}]
    decisions = {
        1: {"final_quality": "high", "final_ocr": "azuredocintel",
            "readability": {"is_readable": True, "rule": "R1", "confidence": 0.93, "review": False,
                            "reason": "R1: text score 0.88", "profile": {"best_engine": "azuredocintel", "tokens": 240,
                                                                        "dictionary_share": 0.91, "text_score": 0.88}}},
        2: {"final_quality": "low",
            "readability": {"is_readable": False, "rule": "R2", "confidence": 0.8, "review": True,
                            "reason": "R2: not visible", "profile": {"best_engine": "docling", "tokens": 5}}},
        3: {"readability": {"error": "ValueError: bad image"}},
    }
    quality = {2: {"is_visible": False, "quality_detail": json.dumps({"confidences": {"visibility": 0.95}})}}
    one, two, three = readability.staging_rows(pages, decisions, quality)
    assert one["is_readable"] == "Yes" and one["rule"] == "R1" and one["probability"] == "93%"
    assert one["features"]["Dictionary words"] == "91%" and one["features"]["Words read"] == 240
    assert two["is_readable"] == "No" and two["review"] == "Yes"
    assert two["features"]["Visibility model"] == "not visible (95%)"
    assert three["is_readable"] == "Not measured"


def test_page_type_summary_keywords_and_model():
    from modules.page_classify import stage as pc

    entry = {
        "page_number": 3, "page_type": "Progress Note", "page_subtype": "Others", "confidence": 0.87,
        "decided_by": "model", "needs_review": False, "ocr_source": "final2",
        "axes": {"specialty": "Cardiology", "specialty_confidence": 0.7, "codeability": "Codable",
                 "codeability_confidence": 0.9,
                 "leaf": {"how": "agree",
                          "model_top": [{"path": "Progress Note", "score": 0.87}, {"path": "Lab", "score": 0.05}],
                          "keyword_top": [{"path": "Progress Note", "score": 4.0}],
                          "hits": {"Progress Note": {"deciding": {"progress note": "title"},
                                                     "good_to_have": {"assessment": "body"}}}}},
    }
    row = pc._summary_row("3.png", entry)
    assert row["page_type"] == "Progress Note / Others" and row["probability"] == "87%"
    assert row["decided_by"] == "model and keywords agree"
    assert row["model_top_3"][0] == {"type": "Progress Note", "probability": "87%"}
    kinds = {k["keyword"]: k["kind"] for k in row["keywords_found"]}
    assert kinds == {"progress note": "deciding word (decides on its own)", "assessment": "supporting word"}
    assert row["codability"] == {"value": "Codable", "probability": "90%"}


def test_continuity_summary():
    from modules.continuity import stage as cs

    pairs = [{"p1": "1.png", "p2": "2.png", "p1_kind": "main", "p2_kind": "main",
              "rules": {"score": 4.0, "level": "high", "decision": "Break"},
              "model": {"p_break": 0.91}, "final_decision": "Break", "decided_by": "rules",
              "text_continuity": {"ends_mid_sentence": False, "starts_mid_thought": False,
                                  "word_similarity": 0.1, "text_model_p_break": 0.8}},
             {"p1": "1.png", "p2": "3.png", "against": "last content page before it"}]
    pages = {"1.png": {"this_to_next": {"because": ["different DOS +3"]}}}
    rows = cs._summary_rows(pairs, pages, {"2.png": {"confidence": 0.9, "review_required": False}})
    assert len(rows) == 1
    row = rows[0]
    assert row["result"] == "New document starts at 2.png" and row["probability"] == "90%"
    assert row["model_chance_of_break"] == "91%" and row["text_model_chance_of_break"] == "80%"
    assert row["reasons"] == ["different DOS +3"] and row["text_flow"]["A ends mid-sentence"] == "No"


def test_staging_debug_sends_staging(monkeypatch):
    from apps.worker.jobs import export_chart

    monkeypatch.delenv("STAGING_DEBUG", raising=False)
    assert "staging" not in export_chart.subdirs_for(export_chart.SKIP_ORIG_PAGES)
    monkeypatch.setenv("STAGING_DEBUG", "true")
    assert export_chart.subdirs_for(export_chart.SKIP_ORIG_PAGES)[-1] == "staging"
    assert "staging" in export_chart.subdirs_for(export_chart.ALL_FILES)


def test_rotation_summary():
    from modules.image_preprocess import stage as ip

    page = {"page_number": 1, "osd": {"rotation": 180, "confidence": 4.2}, "opencv": {"rotation": 180, "letters": 300, "lines": 20},
            "agree": True, "read": {"english_share": 0.82, "reads": True},
            "decision": {"turn": 180, "mirrored": False, "tilt": 1.2, "method": "osd+read", "confidence": 0.93}}
    row = ip._rotation_row("1.png", page)
    assert row["status"] == "Turned 180 degrees, Tilted +1.2 degrees" and row["probability"] == "93%"
    assert row["detectors_agree"] == "Yes" and row["features"]["English words at the chosen turn"] == "82%"
    assert ip._rotation_row("2.png", {"page_number": 2, "error": "bad image"})["status"] == "Not measured"
    upright = {**page, "decision": {"turn": 0, "mirrored": False, "tilt": 0.1, "method": "osd", "confidence": 0.9}}
    assert ip._rotation_row("3.png", upright)["status"] == "Upright"
