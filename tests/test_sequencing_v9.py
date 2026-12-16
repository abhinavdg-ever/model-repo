"""Sequencing v9 (2026-12-16, user's sequence-9_base drop): the trained page-order model; since 2026-12-16 the only one.

The golden part compares with the research code's answers on made-up charts (tests/sequencing_v9_golden); it needs
torch + transformers and the tiny golden seam weights, so it is skipped where those are not installed. The rest needs
no model: a missing model or an error keeps the scan order and says why.
"""
import json
from pathlib import Path

import pytest

GOLDEN = Path(__file__).resolve().parent / "sequencing_v9_golden"


def _golden_ready() -> bool:
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
    except ImportError:
        return False
    seam = GOLDEN / "models" / "seam"
    return (GOLDEN / "models" / "model.joblib").is_file() and any(seam.glob("*.safetensors"))


golden = pytest.mark.skipif(not _golden_ready(), reason="torch / transformers or the golden model files not here")


@golden
def test_same_answer_as_the_research_code(tmp_path):
    import sys

    sys.path.insert(0, str(GOLDEN))
    from golden_images import draw
    from modules.sequencing_v9 import Page, load

    v9 = load(GOLDEN / "models")
    for name, want in json.loads((GOLDEN / "charts.json").read_text(encoding="utf-8")).items():
        pages = [Page(page_name=p["name"], page_number=p["number"], text=p["final2"]["content"], row=p["row"],
                      final2=p["final2"], image=draw(p["letterhead"], tmp_path / p["name"])) for p in want["pages"]]
        got = v9.order_pages(pages, name)
        assert got.order == want["order"], name
        assert got.p_out_of_order == pytest.approx(want["p"], abs=1e-6) and got.margin == want["margin"], name
        assert set(got.confidence) == set(got.order) and all(0.0 <= c <= 1.0 for c in got.confidence.values())


def test_missing_model_is_named(tmp_path):
    from modules.sequencing_v9 import load, missing_files

    assert len(missing_files(tmp_path)) == 2
    with pytest.raises(FileNotFoundError):
        load(tmp_path)


def _call(monkeypatch, tmp_path):
    from common import config
    from modules.sequencing_v9 import model_repo

    monkeypatch.setattr(config, "SEQUENCING_MODEL_DIR", tmp_path / "v9")
    pages = [{"id": 1, "page_name": "1.jpg", "page_number": 1}, {"id": 2, "page_name": "2.jpg", "page_number": 2}]
    return model_repo.run_v9("chart", pages, {1: "a", 2: "b"}, {}, {})


def test_no_model_keeps_the_scan_order(monkeypatch, tmp_path):
    """2026-12-16 (user: "remove the older sequencing and replace with this"): no rules to fall back on -- the
    scan order, marked 'scan', and the summary names the missing files."""
    from modules.sequencing.stage import scan_order

    found, summary = _call(monkeypatch, tmp_path)
    assert found == {} and summary["ran"] is False and "model files missing" in summary["reason"]
    pages = [{"id": 7, "page_number": 3}, {"id": 5, "page_number": 1}, {"id": 6, "page_number": 2}]
    order = scan_order(pages, junk_seq={6: 1})
    assert {pid: a["sequence_position"] for pid, a in order.items()} == {5: 1, 7: 2}
    assert all(a["sequence_method"] == "scan" and a["sequence_confidence"] is None for a in order.values())


def test_health_names_the_missing_model(monkeypatch, tmp_path):
    from common import capabilities, config

    monkeypatch.setattr(config, "SEQUENCING_MODEL_DIR", tmp_path / "v9")
    status = capabilities._sequencing_status()
    assert status["ready"] is False and "scan order kept" in status["reason"]


def test_confidence_is_the_weaker_link():
    """2026-12-16 update: a page's confidence is the weaker of its links in (not calibrated)."""
    from modules.sequencing_v9.model import page_confidence

    link = {(3, 1): 0.9, (1, 2): 0.4, (2, 5): 0.7}  # 5 -> 4 was never proposed
    assert page_confidence([3, 1, 2, 5, 4], link) == {3: 0.9, 1: 0.4, 2: 0.4, 5: 0.0, 4: 0.0}
    assert page_confidence([7], link) == {}


def test_blank_and_junk_pages_have_their_own_series():
    from modules.sequencing.stage import junk_sequences

    pages = [{"id": i, "page_number": n} for i, n in ((10, 4), (11, 1), (12, 2), (13, 3), (14, 5))]
    verdicts = {11: "junk", 12: "not_blank_junk", 13: "duplicate", 14: "blank", 10: "not_blank_junk"}
    # J1, J2 ... in page order, the duplicate included (2026-10-25, user); Main pages are not.
    assert junk_sequences(pages, verdicts) == {11: 1, 13: 2, 14: 3}


@pytest.mark.parametrize("v9_ran", [True, False])
def test_the_stage_writes_v9s_order_or_the_scan_order(monkeypatch, tmp_path, v9_ran):
    """The whole stage on the in-memory store: v9's order (faked here) when it ran, else the scan order."""
    import csv

    from common import config
    from common import db
    from common.db import (connect, disable_skip_db_write, enable_skip_db_write, init_page_stages, list_pages,
                           upsert_chart, upsert_ocr_result, upsert_pages)
    from modules.sequencing import stage

    monkeypatch.setattr(config, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(stage, "connect", db.connect)
    store = enable_skip_db_write(reset=True)
    try:
        with connect() as conn:
            cid = int(upsert_chart(conn, chart_name="chart_s", source="local")["id"])
            upsert_pages(conn, cid, [{"page_name": f"{n}.jpg", "page_number": n} for n in (1, 2, 3)])
            pages = list_pages(conn, cid)
            init_page_stages(conn, cid)
            for p in pages:
                upsert_ocr_result(conn, chart_id=cid, page_id=p["id"], ocr_type="azuredocintel",
                                  raw_text=f"page {p['page_number']}")
        ids = {p["page_number"]: p["id"] for p in pages}

        def fake_v9(chart_name, pages_, texts, verdicts, final_rows):
            assert set(texts) == set(ids.values())
            if not v9_ran:
                return {}, {"ran": False, "reason": "model files missing: x"}
            order = {ids[3]: 1, ids[1]: 2, ids[2]: 3}
            return ({pid: {"sequence_position": k, "sequence_method": "v9", "sequence_confidence": 0.5,
                           "sequence_review_flag": pid == ids[3]} for pid, k in order.items()}, {"ran": True})

        monkeypatch.setattr(stage, "run_v9", fake_v9)
        result = stage.run(cid, force=True)
        rows = {r["page_id"]: r for r in store.sequencing.values()}
        want = {ids[3]: 1, ids[1]: 2, ids[2]: 3} if v9_ran else {ids[1]: 1, ids[2]: 2, ids[3]: 3}
        assert {pid: rows[pid]["seq"] for pid in ids.values()} == want
        assert {rows[pid]["sequence_method"] for pid in ids.values()} == ({"v9"} if v9_ran else {"scan"})
        assert result["sequencing_v9"]["ran"] is v9_ran
        with open(result["sequencing_csv"], newline="", encoding="utf-8") as handle:
            assert len(list(csv.DictReader(handle))) == 3
    finally:
        disable_skip_db_write()
