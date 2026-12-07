"""Every log reads IST (2026-12-07, user: "all logs - please ensure in IST"), whatever the host's
timezone: log lines, the daily file's rotation and backup names, review-ui's lines."""
import logging
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core-pipeline"))

UTC_1630 = 1765125000.0  # 2025-12-07 16:30:00 UTC = 22:00 IST


def test_a_core_pipeline_line_is_stamped_in_ist():
    from common.logging_setup import LOG_FORMAT, _ChartAwareFormatter, _ChartContextFilter

    record = logging.LogRecord("x", logging.INFO, "f", 1, "hello", None, None)
    record.created = UTC_1630
    _ChartContextFilter().filter(record)
    assert _ChartAwareFormatter(LOG_FORMAT).format(record).startswith("2025-12-07 22:00:00,")
    assert " IST INFO " in _ChartAwareFormatter(LOG_FORMAT).format(record)


def test_the_daily_file_rolls_at_ist_midnight_and_is_named_by_the_ist_day(tmp_path):
    from common import ist
    from common.logging_setup import _IstDailyFileHandler

    assert ist.next_ist_midnight(UTC_1630) == 1765132200          # 18:30 UTC = 00:00 IST
    assert ist.next_ist_midnight(1765134000) == 1765132200 + 86400  # 19:00 UTC is already the 8th IST
    handler = _IstDailyFileHandler(str(tmp_path / "core-pipeline.log"), when="midnight", interval=1,
                                   backupCount=7, encoding="utf-8", utc=True)
    handler.suffix = "%Y-%m-%d"
    handler.rolloverAt = 1765132200
    handler.stream.write("x\n")
    handler.doRollover()
    handler.close()
    assert sorted(os.listdir(tmp_path)) == ["core-pipeline.log", "core-pipeline.log.2025-12-07"]


def test_review_ui_lines_are_ist():
    sys.path.insert(0, str(ROOT / "review-ui" / "backend"))
    from app.core.logging_setup import ist_struct_time

    assert time.strftime("%Y-%m-%d %H:%M", ist_struct_time(UTC_1630)) == "2025-12-07 22:00"
