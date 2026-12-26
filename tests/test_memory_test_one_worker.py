"""The one-worker memory test (2026-12-26, user: "Add the memory test you suggested for 1 worker too!"):
MEMORY_PROFILE writes a row per chart released and per model loaded; utilities/memory_report.py reads them."""
from __future__ import annotations

import csv
import importlib.util
import sys
from pathlib import Path

import pytest

from common import memory_profile, memory_release

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def profiling(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_PROFILE", "true")
    monkeypatch.setenv("LOG_TO_FILE", "true")
    monkeypatch.setenv("LOCAL_FILES", "true")
    import common.logging_setup as ls

    monkeypatch.setattr(ls, "resolve_log_dir", lambda: tmp_path)
    return tmp_path


def _csv(folder: Path, stem: str) -> list[dict[str, str]]:
    files = list(folder.glob(f"{stem}.*.csv"))
    assert files, stem
    with open(files[0], newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def test_model_load_row(profiling):
    @memory_profile.records_load("toy_model")
    def load():
        return bytearray(1024)

    assert load() == bytearray(1024)
    rows = _csv(profiling, "memory_models")
    assert rows[-1]["model"] == "toy_model" and rows[-1]["error"] == ""


def test_model_load_off_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("MEMORY_PROFILE", raising=False)
    import common.logging_setup as ls

    monkeypatch.setattr(ls, "resolve_log_dir", lambda: tmp_path)
    assert memory_profile.records_load("x")(lambda: 5)() == 5
    assert not list(tmp_path.glob("memory_*.csv"))


def test_failed_load_is_recorded_and_raises(profiling):
    @memory_profile.records_load("broken")
    def load():
        raise OSError("missing")

    with pytest.raises(OSError):
        load()
    assert _csv(profiling, "memory_models")[-1]["error"] == "OSError"


@pytest.mark.parametrize("release", ["true", "false"])
def test_chart_row_after_release(profiling, monkeypatch, release):
    monkeypatch.setenv("MEMORY_RELEASE", release)
    monkeypatch.setattr("common.config.DB_BACKEND", "postgres")
    memory_release.after_chart("C1", 12)
    row = _csv(profiling, "memory_charts")[-1]
    assert row["chart"] == "C1" and row["pages"] == "12"
    assert set(memory_profile.CHART_COLUMNS) <= set(row)


def test_container_stat_outside_a_container_is_empty_or_numbers():
    split = memory_profile.container_stat()
    assert all(isinstance(v, int) for v in split.values())


def _report_module():
    spec = importlib.util.spec_from_file_location("memory_report", ROOT / "utilities" / "memory_report.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["memory_report"] = module
    spec.loader.exec_module(module)
    return module


def test_report_reads_the_three_files(tmp_path):
    def write(stem, columns, rows):
        with open(tmp_path / f"{stem}.2026-12-27.csv", "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)

    stage = {"spike_mb": "300", "retained_mb": "20", "rss_peak_mb": "4000", "container_peak_mb": "4200",
             "container_anon_mb": "3900", "container_file_mb": "300", "seconds": "12", "concurrent": "1"}
    write("memory_stages", memory_profile.STAGE_COLUMNS,
          [{**stage, "chart": c, "stage": s} for c in ("A", "B") for s in ("ocr_final1", "member_verify")]
          + [{**stage, "chart": "A", "stage": "chart"}])
    write("memory_charts", memory_profile.CHART_COLUMNS,
          [{"chart": c, "pages": "100", "rss_end_mb": "5000", "rss_after_gc_mb": "4800", "rss_after_trim_mb": t}
           for c, t in (("A", "3000"), ("B", "3500"), ("C", "3600"))])
    write("memory_models", memory_profile.MODEL_COLUMNS, [{"model": "gliner", "added_mb": "1100", "seconds": "9"}])
    text = _report_module().report(tmp_path)
    assert "ocr_final1" in text and "member_verify" in text and "chart  " not in text.split("2.")[0]
    assert "+600 MB over 3 charts" in text and "leak" in text
    assert "gliner" in text and "1100" in text
    assert "WARNING" not in text


def test_report_warns_when_stages_overlapped(tmp_path):
    with open(tmp_path / "memory_stages.2026-12-27.csv", "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=memory_profile.STAGE_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerow({"chart": "A", "stage": "ocr_final1", "spike_mb": "1", "concurrent": "2"})
    assert "WARNING" in _report_module().report(tmp_path)


def test_report_with_no_files(tmp_path):
    assert "No memory_*.csv" in _report_module().report(tmp_path)
