"""Logging configuration, in one place.

Exists because of one specific problem. The pipeline's own logs are per-page
progress lines — `[53688890][37] [Azure DocIntel + Readability] completed (37 of 400)` — and they are how a
long run is watched. The Azure SDKs log **every request and every response
header** through `azure.core.pipeline.policies.http_logging_policy`, at INFO.
Setting the root logger to INFO to see our lines therefore also turns those on,
and a 400-page chart buries its own progress under a few thousand lines of

    Request headers:
        'x-ms-client-request-id': '...'
        'User-Agent': 'azsdk-python-ai-documentintelligence/1.0.2 ...'
    Response headers:
        'Content-Length': '66061'
        ...

The SDK is not misbehaving — that output is genuinely useful when debugging a
403 or a throttle. It is just three orders of magnitude noisier than the thing
it is interleaved with. So it is off by default and one variable away.

File logs (optional, on by default): daily rotation under ``LOG_DIR``
(default ``core-pipeline/logs/``) as ``core-pipeline.log`` + dated backups.
Stdout still works for ``docker compose logs``.

Console lines read ``[chart][page] [stage] status``. Page and stage are
``-`` until a stage binds them. File logs use the same shape, without colour.
"""
from __future__ import annotations

import contextvars
import logging
import os
import re
import sys
import threading
import time
from datetime import date, datetime, timedelta
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Optional

from common.ist import IST, ist_struct_time, next_ist_midnight, today_ist

# Parent loggers: one setLevel covers every child. Azure HTTP dumps, Docling
# convert chatter, RapidOCR model-path INFO, and Hugging Face httpx GETs
# otherwise bury [chart][page] [stage] progress.
NOISY_LOGGERS = (
    "azure",
    "urllib3",
    "msal",
    "docling",
    "rapidocr",
    "RapidOCR",
    "httpx",
    "httpcore",
    "huggingface_hub",
)

# Always quieted, regardless of AZURE_LOG_LEVEL: this logger emits a ~20-line
# WARNING naming all nine credential sources, and then raises a
# ClientAuthenticationError whose message is that same text. Our callers log
# the exception, so the warning is a verbatim duplicate — and the SDK's retry
# policy emits it once per attempt, so one failed blob call produced four
# copies of eighty lines. Errors from it still pass.
ALWAYS_QUIET = ("azure.identity._credentials.chained",)

DEFAULT_AZURE_LOG_LEVEL = "WARNING"
# Times are IST on every host (2026-12-07, user; common/ist.py), marked so a reader never guesses.
LOG_FORMAT = (
    "%(asctime)s IST %(levelname)s [%(proc)s] [%(chart)s][%(page)s] [%(stage)s] %(message)s"
)
# Which process wrote the line (2026-11-10, user): "api", or "worker-<container id>" in a queue
# worker, so lines from several workers in the one log file can be told apart.
_PROCESS_TAG = "api"


def set_process_tag(tag: str) -> str:
    global _PROCESS_TAG
    _PROCESS_TAG = (tag or "").strip() or "api"
    return _PROCESS_TAG
LOG_FORMAT_COLOR = LOG_FORMAT
# 2026-11-07 (user): keep a week. Rotation drops older backups only when a process runs
# across midnight, so purge_old_logs() also checks on the first trigger of each day.
LOG_BACKUP_COUNT = int(os.environ.get("LOG_BACKUP_DAYS") or "7")

# Stable palette for worker tags (not hash()-based — process-stable).
_WORKER_COLORS = (
    "\033[36m",   # cyan
    "\033[33m",   # yellow
    "\033[35m",   # magenta
    "\033[32m",   # green
    "\033[34m",   # blue
    "\033[91m",   # bright red
    "\033[96m",   # bright cyan
    "\033[93m",   # bright yellow
    "\033[95m",   # bright magenta
    "\033[92m",   # bright green
)
_RESET = "\033[0m"
_DIM = "\033[2m"

# Chart currently being processed on this thread / asyncio task. Propagates
# into every log line via ``_ChartContextFilter`` so batch/parallel runs are
# attributable without editing every ``logger.info``.
_current_chart: contextvars.ContextVar[str] = contextvars.ContextVar(
    "pipeline_chart", default=""
)
_current_page: contextvars.ContextVar[str] = contextvars.ContextVar(
    "pipeline_page", default=""
)
_current_stage: contextvars.ContextVar[str] = contextvars.ContextVar(
    "pipeline_stage_label", default=""
)


def set_current_chart(chart_name: Optional[str]) -> contextvars.Token:
    """Bind the chart name into ``[chart][page]`` for this context."""
    return _current_chart.set((chart_name or "").strip())


def reset_current_chart(token: contextvars.Token) -> None:
    _current_chart.reset(token)


def set_current_page(page_no: Optional[object]) -> contextvars.Token:
    """Bind the page number into ``[chart][page]`` for this context."""
    text = "" if page_no is None else str(page_no).strip()
    return _current_page.set(text)


def reset_current_page(token: contextvars.Token) -> None:
    _current_page.reset(token)


def set_current_stage(label: Optional[str]) -> contextvars.Token:
    """Bind the stage name into ``[stage]`` for this context."""
    return _current_stage.set((label or "").strip())


def reset_current_stage(token: contextvars.Token) -> None:
    _current_stage.reset(token)


def _chart_tag() -> str:
    return _current_chart.get() or "-"


def _page_tag() -> str:
    return _current_page.get() or "-"


def _stage_tag() -> str:
    return _current_stage.get() or "-"


def _bind_record(record: logging.LogRecord) -> None:
    if not hasattr(record, "proc"):
        record.proc = _PROCESS_TAG
    if not hasattr(record, "chart"):
        record.chart = _chart_tag()
    if not hasattr(record, "page"):
        record.page = _page_tag()
    if not hasattr(record, "stage"):
        record.stage = _stage_tag()


class _ChartContextFilter(logging.Filter):
    """Inject chart, page, and stage so the format string always has them."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.proc = _PROCESS_TAG
        record.chart = _chart_tag()
        record.page = _page_tag()
        record.stage = _stage_tag()
        return True


def azure_log_level() -> int:
    """`AZURE_LOG_LEVEL`, defaulting to WARNING. An unknown value is WARNING.

    Set it to INFO or DEBUG to get the request/response dump back when
    diagnosing an auth failure or a throttle.
    """
    raw = (os.environ.get("AZURE_LOG_LEVEL") or DEFAULT_AZURE_LOG_LEVEL).strip().upper()
    level = logging.getLevelName(raw)
    # getLevelName returns the string "Level <x>" for anything it does not know.
    return level if isinstance(level, int) else logging.WARNING


def quiet_noisy_loggers() -> int:
    """Raise the SDK loggers' level. Returns the level applied, for logging it."""
    level = azure_log_level()
    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(level)
    for name in ALWAYS_QUIET:
        # Quiet by default, but honour a deliberate request for MORE detail.
        # Levels are numeric and ascend with severity (DEBUG 10 < ERROR 40), so
        # "more verbose than the default" is a LOWER number — max() would have
        # pinned this at ERROR forever and silently ignored AZURE_LOG_LEVEL=DEBUG.
        logging.getLogger(name).setLevel(
            level if level < logging.WARNING else logging.ERROR
        )
    return level


def resolve_log_dir() -> Path:
    """Directory for daily log files. ``LOG_DIR`` overrides the default."""
    raw = (os.environ.get("LOG_DIR") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path(__file__).resolve().parents[1] / "logs"


_PURGE_LOCK = threading.Lock()
_PURGE_MARK = ".last_purge"
_DATED_NAME = re.compile(r"(\d{4}-\d{2}-\d{2})")
# cosmos_mirror_failed.tsv: failed DB_BACKEND=both copies, until the next sync (common/db/cosmos_store).
_KEEP_FILES = {"README.md", _PURGE_MARK, "cosmos_mirror_failed.tsv"}


def purge_old_logs(days: int | None = None, *, today: date | None = None, force: bool = False) -> list[Path]:
    """Delete files in the log folder older than ``days`` (LOG_BACKUP_DAYS, default 7):
    a dated file (``core-pipeline.log.2026-10-07``) by the date in its name, any other file
    by its last change. Lines of ``rotation.log`` older than that are dropped too.

    Runs once a day: the first call of the day leaves ``.last_purge`` with the date and
    later calls that day return at once (``force`` skips the check). Never raises.
    """
    days = LOG_BACKUP_COUNT if days is None else days
    today = today or today_ist()
    cutoff = today - timedelta(days=max(1, days))
    log_dir = resolve_log_dir()
    removed: list[Path] = []
    if not _flag("LOCAL_FILES", True):  # nothing written locally, so nothing to purge (no mark)
        return removed
    with _PURGE_LOCK:
        mark = log_dir / _PURGE_MARK
        try:
            if not force and mark.read_text(encoding="utf-8").strip() == today.isoformat():
                return removed
        except OSError:
            pass
        if not log_dir.is_dir():
            return removed
        active = {"core-pipeline.log", "rotation.log", "run_stats.jsonl",
                  "run_stats_charts.csv", "run_stats_hourly.csv"}
        for path in log_dir.iterdir():
            if not path.is_file() or path.name in _KEEP_FILES or path.name.startswith("._"):
                continue
            try:
                found = _DATED_NAME.search(path.name)
                if found:
                    day = date.fromisoformat(found.group(1))
                elif path.name in active:
                    continue
                else:
                    day = datetime.fromtimestamp(path.stat().st_mtime, IST).date()
                if day < cutoff:
                    path.unlink()
                    removed.append(path)
            except (OSError, ValueError):
                continue
        _trim_dated_lines(log_dir / "rotation.log", cutoff)
        try:
            mark.write_text(today.isoformat() + "\n", encoding="utf-8")
        except OSError:
            pass
    if removed:
        logging.getLogger("core-pipeline").info(
            "Log purge: removed %d file(s) older than %d days", len(removed), days)
    return removed


def _trim_dated_lines(path: Path, cutoff: date) -> None:
    """Drop lines of an appended log whose leading date (``2026-11-04T...``) is before ``cutoff``."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError:
        return
    kept = [line for line in lines if not ((m := _DATED_NAME.match(line)) and m.group(1) < cutoff.isoformat())]
    if len(kept) != len(lines):
        try:
            path.write_text("".join(kept), encoding="utf-8")
        except OSError:
            pass


def _flag(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().casefold() not in {"0", "false", "no", "off"}


def _color_enabled(stream: object) -> bool:
    """LOG_COLOR=true|false|auto (default auto: tty, or true under Docker)."""
    raw = (os.environ.get("LOG_COLOR") or "auto").strip().casefold()
    if raw in {"0", "false", "no", "off"}:
        return False
    if raw in {"1", "true", "yes", "on"}:
        return True
    # auto
    if os.environ.get("NO_COLOR"):
        return False
    try:
        return bool(getattr(stream, "isatty", lambda: False)())
    except Exception:
        return False


def _worker_color(name: str) -> str:
    if not name or name in {"MainThread", "asyncio_0"}:
        return f"{_DIM}{name or '-'}{_RESET}"
    idx = sum(ord(c) for c in name) % len(_WORKER_COLORS)
    return f"{_WORKER_COLORS[idx]}{name}{_RESET}"


# 2026-12-08 (user: "Not able to understand a log"): the punctuation the messages use, in ASCII.
# The file is UTF-8, but an editor that opens it as Windows ANSI (WinSCP) shows an em dash as
# "â€"". Names and page text keep their own letters; only these symbols change.
ASCII_PUNCTUATION = str.maketrans({
    "\u2014": "-", "\u2013": "-", "\u2212": "-", "\u2192": "->", "\u2190": "<-", "\u21d2": "=>",
    "\u2265": ">=", "\u2264": "<=", "\u2260": "!=", "\u00d7": "x", "\u2026": "...", "\u00b7": "-",
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2022": "*", "\u00a0": " ",
})


def ascii_punctuation(text: str) -> str:
    return text.translate(ASCII_PUNCTUATION)


class _WorkerColorFormatter(logging.Formatter):
    """Colour only the worker/thread tag; rest of the line stays normal."""

    converter = staticmethod(ist_struct_time)

    def format(self, record: logging.LogRecord) -> str:
        _bind_record(record)
        record.worker_colored = _worker_color(getattr(record, "threadName", "") or "-")
        return ascii_punctuation(super().format(record))


class _ChartAwareFormatter(logging.Formatter):
    """Plain formatter that never KeyErrors on missing ``chart``."""

    converter = staticmethod(ist_struct_time)

    def format(self, record: logging.LogRecord) -> str:
        return ascii_punctuation(super().format(record))


class _IstDailyFileHandler(TimedRotatingFileHandler):
    """Rotates at IST midnight and names each backup by its IST day (``core-pipeline.log.2026-12-07``),
    whatever the host's timezone (the containers run in UTC)."""

    def computeRollover(self, currentTime: int) -> int:  # noqa: N802 - logging's name
        return next_ist_midnight(currentTime)

    def rotation_filename(self, default_name: str) -> str:
        day = time.strftime(self.suffix, ist_struct_time(self.rolloverAt - self.interval))
        return super().rotation_filename(f"{self.baseFilename}.{day}")

    def format(self, record: logging.LogRecord) -> str:
        _bind_record(record)
        return super().format(record)


def set_worker_name(label: str) -> str:
    """Rename the current thread for log lines (e.g. ``batch-2``, ``page-0``)."""
    name = (label or "").strip() or "worker"
    threading.current_thread().name = name
    return name


def _attach_daily_file_handler(level: int) -> Path | None:
    """Write ``logs/core-pipeline.log``, rotate at midnight to dated backups."""
    if not _flag("LOG_TO_FILE", True) or not _flag("LOCAL_FILES", True):
        return None

    log_dir = resolve_log_dir()
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None

    path = log_dir / "core-pipeline.log"
    absolute = str(path.resolve())
    root = logging.getLogger()
    for handler in root.handlers:
        if isinstance(handler, TimedRotatingFileHandler) and getattr(
            handler, "baseFilename", None
        ) == absolute:
            return path

    handler = _IstDailyFileHandler(
        absolute,
        when="midnight",
        interval=1,
        backupCount=max(1, LOG_BACKUP_COUNT),
        encoding="utf-8",
        utc=True,  # no local-DST adjustment: the rollover is IST midnight (computeRollover)
    )
    handler.suffix = "%Y-%m-%d"
    handler.setLevel(level)
    handler.setFormatter(_ChartAwareFormatter(LOG_FORMAT))
    handler.addFilter(_ChartContextFilter())
    root.addHandler(handler)
    return path


def _ensure_chart_filter(handler: logging.Handler) -> None:
    if not any(isinstance(f, _ChartContextFilter) for f in handler.filters):
        handler.addFilter(_ChartContextFilter())


def _configure_stream_handlers(level: int) -> None:
    """Ensure stdout/stderr handlers show worker names (+ colour when enabled)."""
    root = logging.getLogger()
    color = _color_enabled(sys.stderr)
    fmt: logging.Formatter = (
        _WorkerColorFormatter(LOG_FORMAT_COLOR)
        if color
        else _ChartAwareFormatter(LOG_FORMAT)
    )
    for handler in root.handlers:
        if isinstance(handler, TimedRotatingFileHandler):
            # File handler already got the filter at attach time; keep format plain.
            _ensure_chart_filter(handler)
            continue
        if isinstance(handler, logging.StreamHandler):
            handler.setFormatter(fmt)
            handler.setLevel(level)
            _ensure_chart_filter(handler)


def configure_logging(level: int = logging.INFO) -> None:
    """Root logger at `level`, SDK loggers quieted, optional daily file log.

    Call once, at process start, before anything logs.
    """
    # Every formatter in the process (uvicorn's access lines too) writes IST times.
    logging.Formatter.converter = staticmethod(ist_struct_time)
    logging.basicConfig(
        level=level,
        format=LOG_FORMAT,
    )
    # basicConfig is a no-op when the root logger already has a handler — which
    # it does under pytest, and under anything that configured logging before
    # we were imported. Without this the requested level is silently ignored
    # and the pipeline's progress lines never appear. Setting the level
    # directly does not disturb whatever handlers are already installed.
    root = logging.getLogger()
    root.setLevel(level)
    # basicConfig's default handler has no chart filter / %(chart)s yet.
    for handler in root.handlers:
        _ensure_chart_filter(handler)
        if isinstance(handler, logging.StreamHandler) and not isinstance(
            handler, TimedRotatingFileHandler
        ):
            if not isinstance(handler.formatter, _WorkerColorFormatter):
                handler.setFormatter(_ChartAwareFormatter(LOG_FORMAT))
    quiet_noisy_loggers()

    log_path = _attach_daily_file_handler(level)
    _configure_stream_handlers(level)
    if log_path is not None:
        logging.getLogger("core-pipeline").info(
            "Daily file log: %s (rotates at midnight, keep %d days)",
            log_path,
            LOG_BACKUP_COUNT,
        )
