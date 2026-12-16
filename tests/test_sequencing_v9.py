"""Sequencing v9 (2026-12-16, user's sequence-9_base drop): the trained page-order model, shadow by default.

The golden part compares with the research code's answers on made-up charts (tests/sequencing_v9_golden); it needs
torch + transformers and the tiny golden seam weights, so it is skipped where those are not installed. The rest needs
no model: a missing model or an error keeps the rules' order and says why.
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


def _call(monkeypatch, tmp_path, mode):
    from common import config
    from modules.sequencing_v9 import model_repo

    monkeypatch.setattr(config, "SEQUENCING_V9_MODE", mode)
    monkeypatch.setattr(config, "SEQUENCING_V9_MODEL_DIR", tmp_path / "v9")
    pages = [{"id": 1, "page_name": "1.jpg", "page_number": 1}, {"id": 2, "page_name": "2.jpg", "page_number": 2}]
    rules = [{"page_id": 1, "sequence_position": 1}, {"page_id": 2, "sequence_position": 2}]
    summary = model_repo.run_v9("chart", pages, {1: "a", 2: "b"}, {}, {}, rules)
    return summary, rules


def test_off_does_not_run(monkeypatch, tmp_path):
    summary, _ = _call(monkeypatch, tmp_path, "off")
    assert summary == {"mode": "off"}


@pytest.mark.parametrize("mode", ["shadow", "on"])
def test_no_model_on_the_machine_keeps_the_rules_order(monkeypatch, tmp_path, mode):
    summary, rules = _call(monkeypatch, tmp_path, mode)
    assert summary["ran"] is False and "model files missing" in summary["reason"]
    assert [r["sequence_position"] for r in rules] == [1, 2] and "sequence_method" not in rules[0]



def test_default_mode_is_shadow():
    from pathlib import Path as _P

    source = (_P(__file__).resolve().parents[1] / "core-pipeline" / "common" / "config.py").read_text(encoding="utf-8")
    assert 'os.environ.get("SEQUENCING_V9_MODE") or "shadow"' in source


def test_confidence_is_the_weaker_link():
    """2026-12-16 update: a page's confidence is the weaker of its links in (not calibrated)."""
    from modules.sequencing_v9.model import page_confidence

    link = {(3, 1): 0.9, (1, 2): 0.4, (2, 5): 0.7}  # 5 -> 4 was never proposed
    assert page_confidence([3, 1, 2, 5, 4], link) == {3: 0.9, 1: 0.4, 2: 0.4, 5: 0.0, 4: 0.0}
    assert page_confidence([7], link) == {}
