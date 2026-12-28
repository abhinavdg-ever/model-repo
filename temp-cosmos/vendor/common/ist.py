"""India Standard Time for everything a person reads in the logs (2026-12-07, user: "all logs -
please ensure in IST").

The containers run in UTC, so ``time.localtime`` / ``date.today()`` are UTC there. Log lines, the
daily log file's rotation and names, the memory profile and run trigger ids use these helpers
instead, so they read IST on any host. Database timestamps stay TIMESTAMPTZ (absolute).
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone

IST_OFFSET_SECONDS = 5 * 3600 + 30 * 60
IST = timezone(timedelta(seconds=IST_OFFSET_SECONDS), "IST")


def now_ist() -> datetime:
    return datetime.now(IST)


def today_ist() -> date:
    return now_ist().date()


def ist_struct_time(seconds: float | None = None) -> time.struct_time:
    """``time.struct_time`` in IST: a ``logging.Formatter.converter``."""
    return time.gmtime((time.time() if seconds is None else seconds) + IST_OFFSET_SECONDS)


def next_ist_midnight(seconds: float) -> int:
    """Epoch seconds of the first IST midnight after ``seconds``."""
    day = 86400
    return int(((int(seconds) + IST_OFFSET_SECONDS) // day + 1) * day - IST_OFFSET_SECONDS)
