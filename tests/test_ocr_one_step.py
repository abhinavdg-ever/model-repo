"""One OCR step, the Azure rule's measures, section headers on both engines and the same-engine
rule (2026-12-06, user; Overview step 7). Made-up text only; no OCR engine, no database."""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "core-pipeline"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from modules.ocr import gibberish, same_engine  # noqa: E402
from modules.ocr.edge_check import lines_match, spacing_fix  # noqa: E402

CLEAN = ("The patient presents today with chest pain and shortness of breath since yesterday morning "
         "and denies fever cough nausea vomiting or recent travel")


def test_the_gibberish_rate_is_one_definition():
    assert gibberish.rate(CLEAN)["rate"] == 0.0
    garbled = " ".join(w if i % 2 else "xq" + w + "zv" for i, w in enumerate(CLEAN.split()))
    assert gibberish.rate(garbled)["rate"] >= 0.4
    assert gibberish.is_gibberish("pa#ient") and not gibberish.is_gibberish("patient")
    assert gibberish.tokens("DOB: 01/02/1950, Name.") == ["DOB", "Name"]  # digits out, end punctuation off
    assert gibberish.rate("too few words here")["rate"] is None


def test_the_spacing_fix_changes_spacing_only():
    tess = "Patient Name: Jane Paul\nDate of Birth 01/02/1950\nSomething else here"
    doc = "  Patient Name: JanePaul\nDate ofBirth 01/02/1950\nSomething other here\n"
    fixed, n = spacing_fix(doc, tess)
    assert n == 2
    assert fixed == "  Patient Name: Jane Paul\nDate of Birth 01/02/1950\nSomething other here\n"
    assert spacing_fix("same words here", "same words here") == ("same words here", 0)


def test_first_and_last_lines_match_unless_one_is_missing():
    assert lines_match({"top": "match", "bottom": "spacing_fixed"})
    assert lines_match(None) and lines_match({"top": "skipped", "bottom": "match"})
    assert not lines_match({"top": "missing", "bottom": "match"})


def test_the_same_engine_rule_is_doc_intel_first():
    assert same_engine.ORDER == ("azuredocintel", "docling", "tesseract")
    both = {"azuredocintel": "a", "docling": "b", "tesseract": "c"}
    assert same_engine.shared([both, {"docling": "x", "tesseract": "y"}]) == "docling"
    assert same_engine.shared([both, both]) == "azuredocintel"
    assert same_engine.shared([both, {"azuredocintel": "  "}]) is None
    assert same_engine.shared([]) is None and same_engine.best({"tesseract": "t"}) == "tesseract"


def test_every_comparison_uses_the_one_rule():
    from modules.blank_junk import stage as bj_stage
    from modules.continuity import dup_check
    from modules.llm_assist import layout

    assert bj_stage.SAME_ENGINE_ORDER == dup_check.ENGINES == layout.ENGINES == same_engine.ORDER


def test_continuity_compares_two_pages_on_one_engine():
    from modules.continuity.engine import PageInput, pair_view, text_lines

    def view(text):
        return (text, text_lines(text), [{"text": text.split()[0]}])

    a = PageInput(page_id=1, text="azure a", engine="azuredocintel",
                  by_engine={"azuredocintel": view("azure a"), "docling": view("docling a")})
    b = PageInput(page_id=2, text="docling b", engine="docling", by_engine={"docling": view("docling b")})
    va, vb = pair_view(a, b)
    assert (va.text, va.engine, va.section_headers) == ("docling a", "docling", [{"text": "docling"}])
    assert vb is b and a.text == "azure a"  # the page itself is not changed
    c = PageInput(page_id=3, text="azure c", engine="azuredocintel", by_engine={"azuredocintel": view("azure c")})
    assert pair_view(a, c) == (a, c)
    assert pair_view(a, PageInput(page_id=4, text="old")) == (a, PageInput(page_id=4, text="old"))


def test_final_ocr_1_runs_right_after_tesseract():
    from apps.worker.runner import STAGE_CHAIN
    from apps.worker.targets import CHAIN
    from common.db.memory_store import DEFAULT_PIPELINE_STAGES

    names = [f"{n}:{p}" for n, p, _ in STAGE_CHAIN]
    assert names[2:5] == ["ocr_prelim:1", "ocr_final1:1", "ocr_final2:1"] and "blank_junk:1" not in names
    assert list(CHAIN) == names
    seqs = {(r["stage_name"], r["pass_no"]): r["seq"] for r in DEFAULT_PIPELINE_STAGES}
    assert seqs[("ocr_prelim", 1)] < seqs[("ocr_final1", 1)] < seqs[("ocr_final2", 1)]
    schema = (REPO / "schema" / "schema.sql").read_text(encoding="utf-8")
    assert "('ocr_final1',       1,  25," in schema


def test_section_headers_are_kept_on_both_engines(monkeypatch):
    """Doc Intel's headers are no longer mirrored onto Docling: each engine's text gets its own."""
    from contextlib import contextmanager, nullcontext
    from types import SimpleNamespace

    from modules.ocr import stage_section_headers as stage

    def refresh(page, *, kind, use_minilm):
        return {**page, "section_headers": [{"text": f"{kind} header"}]}

    docs = {"final1": {"pages": [{"fileName": "1.png", "content": "docling text",
                                  "section_header_candidates": [{"text": "x"}]}]},
            "final2": {"pages": [{"fileName": "1.png", "content": "azure text",
                                  "section_header_candidates": [{"text": "y"}]}]}}
    ctx = SimpleNamespace(chart_name="c", pages=[{"id": 1, "page_name": "1.png"}], todo={1}, done=1,
                          skipped=0, errors=0)

    @contextmanager
    def run_ctx(*a, **k):
        yield ctx

    written, synced = {}, {}
    monkeypatch.setattr(stage, "stage_run", run_ctx)
    monkeypatch.setattr(stage, "connect", nullcontext)
    monkeypatch.setattr(stage, "_load_json", lambda path: docs["final1" if "final1" in path.name else "final2"])
    monkeypatch.setattr(stage, "refresh_page_headers", refresh)
    monkeypatch.setattr(stage, "_sync_db_page", lambda conn, **k: synced.__setitem__(k["ocr_type"], k["page_doc"]))
    for name in ("mark_processing", "mark_completed", "mark_skipped", "mark_failed"):
        monkeypatch.setattr(stage, name, lambda *a, **k: None)
    monkeypatch.setattr(stage, "write_final1_json", lambda chart, pages, model: written.__setitem__("final1", pages))
    monkeypatch.setattr(stage, "write_final2_json", lambda chart, pages: written.__setitem__("final2", pages))
    stage.run(1)
    assert written["final1"][0]["section_headers"] == [{"text": "final1 header"}]
    assert written["final2"][0]["section_headers"] == [{"text": "final2 header"}]
    assert synced["docling"]["section_headers"] == [{"text": "final1 header"}]
    assert synced["azuredocintel"]["section_headers"] == [{"text": "final2 header"}]
