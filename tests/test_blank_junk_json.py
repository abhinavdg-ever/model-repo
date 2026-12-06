"""blank_junk.json (2026-11-28, user): one file per chart with each page's stats, every check of
each pass in order, the short page's checks, the model, skips, the duplicate and the final."""
from __future__ import annotations

import json

import modules.blank_junk.stage as stage  # noqa: F401  — puts the blank_junk lib on sys.path

import method  # noqa: E402
from method import PageInputs, decide  # noqa: E402


def _row(page_id, name, inputs):
    v = decide(inputs)
    return stage._row_for({"id": page_id, "page_name": name, "page_number": page_id}, code=v.code,
                          reason=v.reason, confidence=v.confidence, votes=v.votes, strength=v.strength)


def test_one_file_with_checks_stats_skips_and_final(monkeypatch, tmp_path):
    """2026-12-06 (user): one pass (stored as pass 2); an earlier run's pass_1 entries go."""
    monkeypatch.setattr(stage, "staging_dir", lambda chart: tmp_path)
    (tmp_path / stage.DETAIL_FILE).write_text("{}", encoding="utf-8")
    (tmp_path / "blank_junk.json").write_text(json.dumps({
        "version": stage.VOTES_VERSION, "passes_run": [1], "pages": {"1.png": {"pass_1": {"rule": "R0"}}}}),
        encoding="utf-8")
    rows = [_row(1, "1.png", PageInputs(text="Patient: X\n3", pass_no=2, document_type="printed",
                                         edge_lines={"top": 1, "bottom": 1, "body_ink": False})),
            _row(2, "2.png", PageInputs(text="Progress note\n" + "plan follow up " * 30, pass_no=2,
                                         document_type="printed"))]
    stage._write_votes("c", 2, rows, skipped={"3.png": "no_final_ocr_text"})
    body = json.loads((tmp_path / "blank_junk.json").read_text(encoding="utf-8"))
    assert not (tmp_path / stage.DETAIL_FILE).exists()
    assert body["passes_run"] == [2] and "pass_1" not in body["check_order"]
    pages = body["pages"]
    assert list(pages) == ["1.png", "2.png", "3.png"]

    one = pages["1.png"]
    assert "pass_1" not in one
    assert one["final"]["decision"] == "Blank" and one["final"]["rule"] == "R1d" and one["final"]["pass"] == 2
    checks = {c["check"]: c["result"] for c in one["pass_2"]["checks"]}
    assert checks["R1a no ink"] == "no" and checks["R1d one line at the top / bottom"].startswith("fired")
    assert "R2c tiny page" not in checks  # moved to the Short route (S16), 2026-11-29
    assert one["stats"]["text"]["first_line"] == "Patient: X" and one["stats"]["text"]["last_line"] == "3"

    two = pages["2.png"]
    assert two["final"]["pass"] == 2
    names = [c["check"] for c in two["pass_2"]["checks"]]
    assert names == [method.check_label(c) for c in method.PASS2_CHECKS]
    assert "model" in two["pass_2"] and "short_page" in two["pass_2"]
    assert pages["3.png"]["pass_2"].startswith("skipped")
    assert body["check_order"]["pass_2_short"] == [method.check_label(c) for c in method.SHORT_CHECKS]
    assert two["pass_2"]["route"] == "general -> others"
