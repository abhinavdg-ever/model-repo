"""Quality label post-process: Handwritten + High → Medium; Docling/Tesseract overlap."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core-pipeline"))

from modules.image_preprocess.quality_label_postprocess import (  # noqa: E402
    apply_quality_label_postprocess,
    base_quality_label,
    downgrade_by_ocr_overlap,
    ocr_overlap,
)


def test_base_quality_label():
    assert base_quality_label(0.70) == "high"
    assert base_quality_label(0.69) == "medium"
    assert base_quality_label(0.40) == "medium"
    assert base_quality_label(0.39) == "low"
    assert base_quality_label(None) is None


def test_handwritten_high_becomes_medium():
    assert (
        apply_quality_label_postprocess(
            quality_tag="high",
            quality_score=0.85,
            document_type="handwritten",
        )
        == "medium"
    )


def test_printed_high_stays_high():
    assert (
        apply_quality_label_postprocess(
            quality_tag="high",
            quality_score=0.85,
            document_type="printed",
        )
        == "high"
    )


def test_handwritten_low_unchanged():
    assert (
        apply_quality_label_postprocess(
            quality_tag="low",
            quality_score=0.2,
            document_type="handwritten",
        )
        == "low"
    )


def test_ocr_overlap():
    assert ocr_overlap("Patient Name: John", "patient name john") == 1.0
    assert ocr_overlap("a b c d", "a b x y") == 0.5
    assert ocr_overlap("a b", "") == 0.0
    assert ocr_overlap("", "") is None


def test_downgrade_by_ocr_overlap():
    assert downgrade_by_ocr_overlap("high", 0.50) == "high"
    assert downgrade_by_ocr_overlap("high", 0.49) == "medium"
    assert downgrade_by_ocr_overlap("medium", 0.30) == "low"
    assert downgrade_by_ocr_overlap("low", 0.30) == "low"
    assert downgrade_by_ocr_overlap("high", 0.09) == "low"
    assert downgrade_by_ocr_overlap("high", None) == "high"
    assert downgrade_by_ocr_overlap(None, 0.0) is None


def _row(doc="printed", hw=None, tag="high", legacy=None, hw_method=None):
    return {"document_type": doc, "handwritten_area_pct": hw, "quality_tag": tag,
            "printed_or_handwritten": legacy or doc, "hw_method": hw_method}


SAME = "alpha beta gamma delta epsilon zeta eta theta iota kappa"


def test_azure_rule_rows():
    """2026-12-06 (user; Overview stage 4): the Azure rule, row by row (modules/ocr/routing.py)."""
    from modules.ocr.routing import route

    def r(row, q, docling=SAME, tess=SAME, edges=None):
        d = route(row, quality=q, docling=docling, tesseract=tess, edges=edges)
        return d["row"], d["final_quality"], d["docintel"]

    # 2026-12-08 (user): the screen's Text Match Rate (distinct words, Jaccard). 9 of 10 words: 90%.
    ninety = "alpha beta gamma delta epsilon zeta eta theta iota"
    dice_ninety = "alpha beta gamma delta epsilon zeta eta theta iota other"  # Dice 90%, shown 82%
    assert r(_row(hw=2), "high") == (1, "high", False)
    assert r(_row(hw=2), "high", tess=ninety) == (2, "medium", False)
    assert r(_row(hw=2), "high", tess=dice_ninety) == (3, "low", True)
    assert r(_row(hw=2), "high", tess="alpha beta gamma") == (3, "low", True)
    assert r(_row(hw=2), "high", edges={"top": "missing", "bottom": "match"}) == (3, "low", True)
    assert r(_row(hw=2), "high", docling="") == (3, "low", True)  # no Docling text: always Doc Intel
    assert r(_row(hw=2), "medium") == (4, "medium", True)
    assert r(_row(hw=2), "low") == (4, "low", True)
    assert r(_row(hw=12), "high") == (4, "high", True)  # Mixed
    assert r(_row(doc="handwritten", hw=60), "medium") == (4, "medium", True)
    assert r(_row(doc="form", hw=1), "high") == (4, "high", True)
    assert r(_row(doc="visual", hw=1), "high") == (4, "high", True)
    assert r(_row(doc="uncertain"), "high") == (4, "high", True)
    assert r(_row(doc="blank", hw_method="blank_page"), "low") == (0, "low", False)


def test_the_azure_rule_reads_docling_gibberish_and_its_canon():
    from modules.ocr import routing

    words = ("patient presents with chest pain and shortness of breath since yesterday morning "
             "denies fever cough nausea vomiting diarrhea headache dizziness or recent travel").split()
    clean = " ".join(words)
    noisy = " ".join(w if i % 4 else "qzxw" + w[:2] for i, w in enumerate(words))  # 25% gibberish
    d = routing.route(_row(hw=2), quality="high", docling=noisy, tesseract=noisy)
    assert d["gibberish_rate"]["docling"] > 0.15 and (d["row"], d["docintel"]) == (3, True)
    assert "gibberish" in d["why"]
    d = routing.route(_row(hw=2), quality="high", docling=clean, tesseract=clean)
    assert d["gibberish_rate"]["docling"] == 0.0 and d["row"] == 1
    assert routing.settings() == {"high_at": 0.95, "medium_at": 0.90, "gibberish_max": 0.15}


def test_handwritten_share_decides_printed_or_handwritten():
    """2026-11-14 (user): over 10% handwriting is never Printed, under 10% never Handwritten."""
    from modules.ocr.routing import page_kind

    assert page_kind(_row(hw=12)) == "mixed"
    assert page_kind(_row(hw=45)) == "handwritten"
    assert page_kind(_row(doc="handwritten", hw=5)) == "printed"
    assert page_kind(_row(doc="handwritten")) == "handwritten"
    assert page_kind(_row(doc="form", hw=80)) == "form"
    assert page_kind({"document_type": None, "printed_or_handwritten": "mixed"}) == "mixed"
    from modules.image_preprocess.hw_printed import label_for_document_type

    assert label_for_document_type("PRINTED", 12.0) == "Mixed"
    assert label_for_document_type("HANDWRITTEN", 5.0) == "Printed"
    assert label_for_document_type("PRINTED", 50.0) == "Handwritten"
    assert label_for_document_type("PRINTED", None) == "Printed"


def test_three_engine_regrade_after_doc_intel():
    """< 50% average overlap one level down, < 10% Low -- since 2026-11-29 (user) on every row but 0."""
    from modules.ocr.routing import after_docintel

    d = {"row": 4, "quality_before": "high", "final_quality": "high", "docintel": True}
    assert after_docintel(d, [SAME, SAME, SAME])["final_quality"] == "high"
    assert after_docintel(d, [SAME, SAME, "zzz"])["final_quality"] == "medium"
    assert after_docintel(d, ["aaa", "bbb", "ccc"])["final_quality"] == "low"
    assert after_docintel({"row": 4, "quality_before": "medium", "final_quality": "medium", "docintel": True}, ["alpha", "bravo", "charlie"])["final_quality"] == "low"
    # a page Doc Intel did not read (row 1): its Docling vs Tesseract match decides too
    assert after_docintel({"row": 1, "final_quality": "high", "docintel": False}, [SAME, "zzz", None])["final_quality"] != "high"
    # row 0 (no ink) keeps its grade
    assert after_docintel({"row": 0, "final_quality": "high"}, ["alpha", "bravo", "charlie"])["final_quality"] == "high"


def test_low_page_upgraded_after_doc_intel_and_final_match_rate():
    """2026-11-19 (user): after the three OCRs, a Low page at 50%+ three-way agreement is Medium."""
    from modules.ocr.routing import after_docintel, final_match_rate

    low = {"row": 3, "quality_before": "low", "final_quality": "low", "docintel": True, "overlap": 0.3}
    up = after_docintel(low, [SAME, SAME, SAME])
    assert up["final_quality"] == "medium" and up["low_upgraded"] and final_match_rate(up) == 1.0
    stay = after_docintel(low, ["aaa", "bbb", "ccc"])
    assert stay["final_quality"] == "low" and final_match_rate(stay) == 0.0
    assert final_match_rate({"overlap": 0.4}) == 0.4
    # a page Doc Intel did not read is re-graded on its own engines' match (2026-11-29, user)
    assert after_docintel({"row": 1, "final_quality": "high", "docintel": False}, ["alpha", "bravo", "charlie"])["final_quality"] == "low"


def test_a_missing_top_row_caps_the_match_rate():
    """2026-11-19 (user): Docling missing Tesseract's top / bottom row -> match rate under 90%."""
    from modules.ocr.routing import route

    d = route(_row(hw=2), quality="high", docling=SAME, tesseract=SAME,
              edges={"top": "missing", "bottom": "match"})
    assert (d["row"], d["final_quality"], d["docintel"]) == (3, "low", True)
    assert d["overlap"] < 0.90 and d["overlap_before_edge"] == 1.0
    d = route(_row(hw=2), quality="high", docling=SAME, tesseract=SAME,
              edges={"top": "spacing_fixed", "bottom": "match"})
    assert d["row"] == 1


def test_text_unsure_pages():
    from modules.ocr.routing import text_unsure

    assert not text_unsure(_row(hw=2, tag="high"))
    assert text_unsure(_row(hw=2, tag="low")) and text_unsure(_row(hw=20))
    assert text_unsure(_row(doc="visual")) and text_unsure(_row(doc="form")) and text_unsure(_row(doc="uncertain"))
    assert not text_unsure(_row(doc="blank"))
    assert not text_unsure(_row(doc="handwritten", hw_method="blank_page"))


def test_route_pages_stores_the_row_and_never_regrades_twice():
    import json

    from common.db.memory_store import MemoryStore
    from modules.ocr.stage_final2 import route_pages

    store = MemoryStore()
    for page_id, tess in ((1, SAME), (2, "alpha beta gamma delta epsilon zeta eta")):
        store.upsert_quality(chart_id=1, page_id=page_id, printed_or_handwritten="printed",
                             quality_tag="high", document_type="printed", review_required=False)
        store.upsert_ocr_result(chart_id=1, page_id=page_id, ocr_type="docling", raw_text=json.dumps({"content": SAME}))
        store.upsert_ocr_result(chart_id=1, page_id=page_id, ocr_type="tesseract", raw_text=tess)
    for _ in range(2):
        decisions = route_pages(store, 1)
        assert {pid: d["row"] for pid, d in decisions.items()} == {1: 1, 2: 3}
    quality = store.get_quality_map(1)
    assert quality[2]["quality_tag"] == "low"
    assert quality[2]["quality_detail"]["routing"]["quality_before"] == "high"


def test_the_match_rate_is_the_ocr_screens_and_ignores_markup():
    """2026-11-29 (user; chart 70081224 page 25: 34% in Rejection Rules, 85% on the OCR screen): the
    same words in three engines are a 100% match, Doc Intel's HTML table tags left out."""
    from modules.ocr.routing import three_way_overlap

    rows = ["benzonatate 200 mg capsule", "metformin 1000 mg tablet", "omeprazole 20 mg capsule"]
    tess = "\n".join(f"{r} 05/12/24 filled" for r in rows)
    azure = "<table>" + "".join(f"<tr><td>{r}</td><td>05/12/24</td><td>filled</td></tr>" for r in rows) + "</table>"
    docling = "\n".join(f"| {r} | 05/12/24 | filled |" for r in rows)
    assert three_way_overlap([tess, docling, azure]) == 1.0
