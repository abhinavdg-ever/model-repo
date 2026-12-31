"""MEMORY_PROFILE: off does nothing, on records RAM per stage (core-pipeline/common/memory_profile.py)."""
from __future__ import annotations

import csv
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "core-pipeline"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common import memory_profile  # noqa: E402


def test_off_is_a_no_op(monkeypatch, tmp_path):
    monkeypatch.delenv("MEMORY_PROFILE", raising=False)
    monkeypatch.setenv("LOG_DIR", str(tmp_path))
    window = memory_profile.begin("chart_a", "ocr_prelim:1")
    assert window is None
    assert memory_profile.end(window) is None
    assert list(tmp_path.iterdir()) == []


def test_on_records_a_stage_row(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_PROFILE", "true")
    monkeypatch.setenv("LOG_TO_FILE", "true")
    monkeypatch.setenv("LOG_DIR", str(tmp_path))
    chart = memory_profile.begin("chart_a", "chart", pages=3)
    stage = memory_profile.begin("chart_a", "ocr_prelim:1", pages=3)
    block = bytearray(64 * 1024 * 1024)  # a spike the stage row must see
    block[::4096] = b"x" * len(block[::4096])
    time.sleep(0.2)
    del block
    row = memory_profile.end(stage, error="")
    memory_profile.end(chart)

    assert row is not None and row["stage"] == "ocr_prelim:1" and row["pages"] == 3
    if row["rss_before_mb"] is not None:  # psutil or /proc available
        assert row["spike_mb"] >= 40
    files = sorted(p.name for p in tmp_path.glob("memory_stages.*.csv"))
    assert len(files) == 1
    with (tmp_path / files[0]).open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert [r["stage"] for r in rows] == ["ocr_prelim:1", "chart"]
    assert set(memory_profile.STAGE_COLUMNS) == set(rows[0])


def test_no_file_when_log_to_file_off(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_PROFILE", "true")
    monkeypatch.setenv("LOG_TO_FILE", "false")
    monkeypatch.setenv("LOG_DIR", str(tmp_path))
    row = memory_profile.end(memory_profile.begin("chart_b", "dos_extract:1"))
    assert row is not None
    assert not list(tmp_path.glob("memory_stages.*.csv"))


def test_rss_split_reads_proc_status(monkeypatch, tmp_path):
    # 2026-12-30 (user: "add the RssAnon and RssFile columns"): Linux /proc/self/status, in bytes.
    status = tmp_path / "status"
    status.write_text("Name:\tpython\nVmRSS:\t 6000 kB\nRssAnon:\t 4000 kB\nRssFile:\t 1900 kB\nRssShmem:\t 100 kB\n",
                      encoding="ascii")
    real_open = open
    monkeypatch.setattr("builtins.open", lambda path, *a, **k: real_open(status if path == "/proc/self/status" else path,
                                                                          *a, **k))
    assert memory_profile.rss_split() == {"anon": 4000 * 1024, "file": 1900 * 1024, "shmem": 100 * 1024}


def test_the_stage_row_carries_the_split_columns(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_PROFILE", "true")
    monkeypatch.setenv("LOG_TO_FILE", "true")
    monkeypatch.setenv("LOG_DIR", str(tmp_path))
    monkeypatch.setattr(memory_profile, "rss_split", lambda: {"anon": 3 << 30, "file": 2 << 30, "shmem": 0})
    row = memory_profile.end(memory_profile.begin("chart_c", "dos_extract:1"))
    assert (row["rss_anon_peak_mb"], row["rss_file_peak_mb"], row["rss_shmem_peak_mb"]) == (3072, 2048, 0)


def test_a_file_under_the_old_columns_is_upgraded_not_misaligned(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_PROFILE", "true")
    monkeypatch.setenv("LOG_TO_FILE", "true")
    monkeypatch.setenv("LOG_DIR", str(tmp_path))
    from common.ist import now_ist

    path = tmp_path / f"memory_stages.{now_ist().date().isoformat()}.csv"
    old = memory_profile.STAGE_COLUMNS[:-3]
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=old)
        writer.writeheader()
        writer.writerow({"chart": "chart_old", "stage": "ocr_prelim:1"})
    memory_profile.end(memory_profile.begin("chart_new", "dos_extract:1"))
    with path.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert [r["chart"] for r in rows] == ["chart_old", "chart_new"]
    assert tuple(rows[0]) == memory_profile.STAGE_COLUMNS and rows[0]["rss_anon_peak_mb"] == ""


def test_the_stage_row_carries_cpu(monkeypatch, tmp_path):
    """2026-12-31 (user: "Can we add CPU profiling too?"): CPU seconds, average / peak cores and the limit per stage."""
    monkeypatch.setenv("MEMORY_PROFILE", "true")
    monkeypatch.setenv("LOG_TO_FILE", "false")
    window = memory_profile.begin("chart_a", "ocr_prelim:1")
    started = time.monotonic()
    while time.monotonic() - started < 0.3:
        sum(i * i for i in range(5000))
    row = memory_profile.end(window)
    assert row["cpu_seconds"] > 0.1
    assert row["cpu_avg_cores"] > 0.3
    assert row["cpu_children_seconds"] >= 0
    assert row["cpu_limit_cores"] and row["cpu_limit_cores"] > 0
    assert set(memory_profile.STAGE_COLUMNS) >= {"cpu_seconds", "cpu_avg_cores", "cpu_peak_cores", "cpu_limit_cores"}


def test_cpu_limit_reads_cgroup_v2(monkeypatch):
    import builtins
    from io import StringIO

    real = builtins.open

    def fake(path, *a, **k):
        if str(path) == "/sys/fs/cgroup/cpu.max":
            return StringIO("150000 100000\n")
        return real(path, *a, **k)

    monkeypatch.setattr(builtins, "open", fake)
    assert memory_profile.cpu_limit_cores() == 1.5
