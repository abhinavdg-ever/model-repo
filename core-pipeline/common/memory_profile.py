"""RAM and CPU per stage, on demand: ``MEMORY_PROFILE=true`` in .env (or the container environment).

Off (the default) it does nothing: no thread, no file, no log line. On, every chart the
worker / API runs records, for each stage of the chain and for the chart as a whole:

* the process's RSS before, at its peak and after the stage (sampled every
  ``MEMORY_PROFILE_INTERVAL_MS``, default 50), so spike = peak - before and
  retained = after - before;
* the RSS of child processes (tesseract and the like) at their peak;
* the kernel's own high-water mark for the stage (Linux VmHWM, reset at the start of the
  stage), which catches a spike shorter than one sample -- only when the stage ran alone;
* the container's memory (cgroup) at its peak, and its limit;
* CPU (2026-12-31): CPU seconds of the process and of its finished children, average and peak cores used, the
  container's CPU seconds and its CPU limit in cores;
* seconds, and how many stages were running in this process at the time (``concurrent``:
  with BATCH_WORKERS > 1 several charts share one process and its RSS, so for clean
  per-stage numbers run with BATCH_WORKERS=1).

Where it goes:

* one log line per stage (``memory <stage>: before ... peak ... after ... spike ...``), so
  it shows in ``docker compose logs`` and on AKS stdout;
* ``<LOG_DIR>/memory_stages.<date>.csv`` (one row per stage per chart) and
  ``<LOG_DIR>/memory_timeline.<date>.csv`` (one row per second: RSS, children, container,
  the stages running) when ``LOG_TO_FILE`` is on. Dated names, so the 7-day log purge
  removes them like any other log.

Linux reads /proc and /sys/fs/cgroup (no extra package). Elsewhere it uses psutil when
installed, else records what ``resource`` gives (the process peak only).
"""
from __future__ import annotations

import csv
import logging
import os
import sys
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

MB = 1024 * 1024
_TRUE = {"1", "true", "yes", "on"}

STAGE_COLUMNS = (
    "time", "host", "pid", "chart", "pages", "stage", "seconds", "rss_before_mb", "rss_peak_mb",
    "rss_after_mb", "spike_mb", "retained_mb", "hwm_mb", "children_peak_mb", "total_peak_mb",
    "container_before_mb", "container_peak_mb", "container_limit_mb", "concurrent", "error",
    "container_anon_mb", "container_file_mb",
    # 2026-12-30 (user: "Container is 4GB.. process is 6GB"): RSS split at the stage's RSS peak -- anon is the
    # process's own memory (what can run the container out of memory), file the mapped files (model weights,
    # libraries; charged to whichever cgroup first read them), shmem shared memory.
    "rss_anon_peak_mb", "rss_file_peak_mb", "rss_shmem_peak_mb",
    # 2026-12-31 (user: "Can we add CPU profiling too?"): CPU time of this process (all threads) and of its finished
    # child processes (tesseract ...), the average and peak cores used (peak over ~1 s), the container's own CPU
    # time (cgroup) and the cores it may use (its CPU limit, else the machine's count).
    "cpu_seconds", "cpu_children_seconds", "cpu_avg_cores", "cpu_peak_cores", "container_cpu_seconds",
    "cpu_limit_cores",
)
TIMELINE_COLUMNS = ("time", "host", "pid", "rss_mb", "children_mb", "container_mb", "running",
                    "rss_anon_mb", "rss_file_mb", "cpu_cores", "container_cpu_cores")
# 2026-12-26 (user: the one-worker memory test, utilities/memory_report.py): one row per chart once it is
# released (RSS at its end, after gc.collect, after malloc_trim), and one per model loaded.
CHART_COLUMNS = (
    "time", "host", "pid", "chart", "pages", "rss_end_mb", "rss_after_gc_mb", "rss_after_trim_mb",
    "container_mb", "container_anon_mb", "container_file_mb", "models_loaded",
    "rss_anon_end_mb", "rss_file_end_mb", "rss_shmem_end_mb",
)
MODEL_COLUMNS = ("time", "host", "pid", "model", "added_mb", "rss_after_mb", "seconds", "error")


def enabled() -> bool:
    return (os.environ.get("MEMORY_PROFILE") or "").strip().lower() in _TRUE


def _interval() -> float:
    try:
        return max(5, int(os.environ.get("MEMORY_PROFILE_INTERVAL_MS") or 50)) / 1000
    except ValueError:
        return 0.05


def _mb(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(value / MB, 1)


# --------------------------------------------------------------------------- readers

_PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
_PROC = Path("/proc/self/statm").exists()

try:  # optional, only used off Linux
    import psutil  # type: ignore
except ImportError:  # pragma: no cover
    psutil = None


def _statm_rss(pid: str = "self") -> Optional[int]:
    try:
        with open(f"/proc/{pid}/statm", encoding="ascii") as fh:
            return int(fh.read().split()[1]) * _PAGE
    except (OSError, ValueError, IndexError):
        return None


def rss_split() -> dict[str, int]:
    """This process's RSS split (Linux /proc/self/status RssAnon / RssFile / RssShmem) in bytes; {} elsewhere."""
    names = {"RssAnon:": "anon", "RssFile:": "file", "RssShmem:": "shmem"}
    out: dict[str, int] = {}
    try:
        with open("/proc/self/status", encoding="ascii") as fh:
            for line in fh:
                key = line.split(None, 1)[0] if line.strip() else ""
                if key in names:
                    out[names[key]] = int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return {}
    return out


def _child_pids() -> list[str]:
    """Every descendant of this process (/proc/<pid>/task/<tid>/children, recursively)."""
    found: list[str] = []
    todo = [str(os.getpid())]
    while todo:
        pid = todo.pop()
        try:
            tasks = os.listdir(f"/proc/{pid}/task")
        except OSError:
            continue
        for tid in tasks:
            try:
                with open(f"/proc/{pid}/task/{tid}/children", encoding="ascii") as fh:
                    kids = fh.read().split()
            except OSError:
                continue
            found.extend(kids)
            todo.extend(kids)
    return found


def process_rss() -> Optional[int]:
    if _PROC:
        return _statm_rss()
    if psutil is not None:
        try:
            return psutil.Process().memory_info().rss
        except Exception:  # noqa: BLE001
            return None
    return None


def children_rss() -> int:
    if _PROC:
        return sum(_statm_rss(pid) or 0 for pid in _child_pids())
    if psutil is not None:
        try:
            return sum(c.memory_info().rss for c in psutil.Process().children(recursive=True))
        except Exception:  # noqa: BLE001
            return 0
    return 0


def _read_int(path: str) -> Optional[int]:
    try:
        with open(path, encoding="ascii") as fh:
            raw = fh.read().strip()
        return None if raw == "max" else int(raw)
    except (OSError, ValueError):
        return None


def container_bytes() -> Optional[int]:
    """The container's memory (cgroup v2, else v1), or None outside one."""
    value = _read_int("/sys/fs/cgroup/memory.current")
    return value if value is not None else _read_int("/sys/fs/cgroup/memory/memory.usage_in_bytes")


def container_stat() -> dict[str, int]:
    """The container's anonymous (process heap, the part that counts) and file-cache (reclaimable) bytes,
    from memory.stat (cgroup v2 anon / file, v1 total_rss / total_cache); {} outside a container."""
    names = {"anon": "anon", "file": "file", "total_rss": "anon", "total_cache": "file"}
    out: dict[str, int] = {}
    for path in ("/sys/fs/cgroup/memory.stat", "/sys/fs/cgroup/memory/memory.stat"):
        try:
            with open(path, encoding="ascii") as fh:
                for line in fh:
                    key, _, value = line.partition(" ")
                    if key in names and names[key] not in out:
                        out[names[key]] = int(value)
        except (OSError, ValueError):
            continue
        if out:
            break
    return out


def container_limit() -> Optional[int]:
    value = _read_int("/sys/fs/cgroup/memory.max")
    if value is None:
        value = _read_int("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    return None if value is None or value >= 1 << 60 else value


# --------------------------------------------------------------------------- CPU

def cpu_times() -> tuple[float, float]:
    """(this process's user + system seconds, its finished children's user + system seconds)."""
    t = os.times()
    return t.user + t.system, t.children_user + t.children_system


def container_cpu_seconds() -> Optional[float]:
    """CPU seconds the container has used (cgroup v2 cpu.stat usage_usec, v1 cpuacct.usage), None outside one."""
    try:
        with open("/sys/fs/cgroup/cpu.stat", encoding="ascii") as fh:
            for line in fh:
                key, _, value = line.partition(" ")
                if key == "usage_usec":
                    return int(value) / 1e6
    except (OSError, ValueError):
        pass
    value = _read_int("/sys/fs/cgroup/cpuacct/cpuacct.usage")
    return None if value is None else value / 1e9


def cpu_limit_cores() -> Optional[float]:
    """The cores the container may use (cgroup v2 cpu.max, v1 cfs quota / period), else the machine's CPU count."""
    try:
        with open("/sys/fs/cgroup/cpu.max", encoding="ascii") as fh:
            quota, period = (fh.read().split() + ["100000"])[:2]
        if quota != "max":
            return round(int(quota) / int(period), 2)
    except (OSError, ValueError):
        pass
    quota, period = _read_int("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"), _read_int("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
    if quota and period and quota > 0:
        return round(quota / period, 2)
    return float(os.cpu_count() or 0) or None


def _reset_hwm() -> bool:
    try:
        with open("/proc/self/clear_refs", "w", encoding="ascii") as fh:
            fh.write("5")
        return True
    except OSError:
        return False


def _read_hwm() -> Optional[int]:
    try:
        with open("/proc/self/status", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    if not _PROC:
        try:
            import resource
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            return peak if sys.platform == "darwin" else peak * 1024
        except Exception:  # noqa: BLE001
            return None
    return None


# --------------------------------------------------------------------------- windows

class Window:
    """One stage (or the whole chart) being measured."""

    def __init__(self, chart: str, stage: str, pages: Any) -> None:
        self.chart, self.stage, self.pages = chart, stage, pages
        self.started = time.monotonic()
        self.rss_before = process_rss()
        self.container_before = container_bytes()
        self.rss_peak = self.rss_before or 0
        self.children_peak = 0
        self.total_peak = self.rss_peak
        self.container_peak = self.container_before or 0
        self.container_at_peak: dict[str, int] = {}
        self.rss_at_peak: dict[str, int] = rss_split()
        self.concurrent = 1
        self.alone = True
        self.hwm_reset = False
        self.cpu_before, self.cpu_children_before = cpu_times()
        self.container_cpu_before = container_cpu_seconds()
        self.cpu_peak = 0.0


_LOCK = threading.Lock()
_OPEN: dict[int, Window] = {}
_SAMPLER: Optional[threading.Thread] = None


def _sample_once() -> dict[str, Optional[int]]:
    rss = process_rss()
    kids = children_rss()
    cg = container_bytes()
    with _LOCK:
        windows = list(_OPEN.values())
        for w in windows:
            w.concurrent = max(w.concurrent, len(windows))
            if rss is not None:
                if rss > w.rss_peak:
                    w.rss_moved = True
                w.rss_peak = max(w.rss_peak, rss)
                w.total_peak = max(w.total_peak, rss + kids)
            w.children_peak = max(w.children_peak, kids)
            if cg is not None and cg > w.container_peak:
                w.container_peak = cg
                w.peak_moved = True
        moved = [w for w in windows if getattr(w, "peak_moved", False)]
        rss_moved = [w for w in windows if getattr(w, "rss_moved", False)]
    if moved:  # anon / file read only when a container peak moved, not every sample
        split = container_stat()
        with _LOCK:
            for w in moved:
                w.container_at_peak, w.peak_moved = split, False
    if rss_moved:  # the RSS split, only when an RSS peak moved
        own = rss_split()
        with _LOCK:
            for w in rss_moved:
                w.rss_at_peak, w.rss_moved = own, False
    return {"rss": rss, "kids": kids, "cg": cg}


def _sampler_loop() -> None:
    interval = _interval()
    next_line = 0.0
    last_wall, last_cpu, last_cg_cpu = time.monotonic(), sum(cpu_times()), container_cpu_seconds()
    while True:
        values = _sample_once()
        now = time.monotonic()
        if now >= next_line:
            next_line = now + 1.0
            # Cores used over the last ~second: this process + its finished children, and the whole container.
            cpu, cg_cpu, span = sum(cpu_times()), container_cpu_seconds(), max(now - last_wall, 1e-3)
            cores = round((cpu - last_cpu) / span, 2)
            cg_cores = None if cg_cpu is None or last_cg_cpu is None else round((cg_cpu - last_cg_cpu) / span, 2)
            last_wall, last_cpu, last_cg_cpu = now, cpu, cg_cpu
            with _LOCK:
                for w in _OPEN.values():
                    w.cpu_peak = max(w.cpu_peak, cores)
                running = ";".join(sorted(f"{w.chart}/{w.stage}" for w in _OPEN.values()
                                          if w.stage != "chart"))
            if running:  # idle seconds are not worth a line
                own = rss_split()
                _append("memory_timeline", TIMELINE_COLUMNS, {
                    "rss_mb": _mb(values["rss"]), "children_mb": _mb(values["kids"]),
                    "container_mb": _mb(values["cg"]), "running": running,
                    "rss_anon_mb": _mb(own.get("anon")), "rss_file_mb": _mb(own.get("file")),
                    "cpu_cores": cores, "container_cpu_cores": cg_cores,
                })
        time.sleep(interval)


def _ensure_sampler() -> None:
    global _SAMPLER
    with _LOCK:
        if _SAMPLER is None or not _SAMPLER.is_alive():
            _SAMPLER = threading.Thread(target=_sampler_loop, name="memory-profile", daemon=True)
            _SAMPLER.start()


def begin(chart: str, stage: str, *, pages: Any = None) -> Optional[Window]:
    """Start measuring; None (and nothing done) when MEMORY_PROFILE is off. Never raises."""
    if not enabled():
        return None
    try:
        _ensure_sampler()
        window = Window(chart, stage, pages)
        with _LOCK:
            if stage != "chart":
                # The kernel high-water mark is process-wide: it counts for a stage only while
                # no other stage runs in this process.
                running = [w for w in _OPEN.values() if w.stage != "chart"]
                for w in running:
                    w.alone = False
                window.alone = not running
                if window.alone:
                    window.hwm_reset = _reset_hwm()
            _OPEN[id(window)] = window
        return window
    except Exception as exc:  # noqa: BLE001 -- measuring must never break a run
        logger.debug("memory profile: begin failed: %s", exc)
        return None


def end(window: Optional[Window], *, error: str = "") -> Optional[dict[str, Any]]:
    """Stop measuring: log the line, append the CSV row, return the row. Never raises."""
    if window is None:
        return None
    try:
        _sample_once()
        with _LOCK:
            _OPEN.pop(id(window), None)
        after = process_rss()
        hwm = _read_hwm() if (window.hwm_reset and window.alone) else None
        peak = max(window.rss_peak, hwm or 0, after or 0)
        before = window.rss_before
        seconds = time.monotonic() - window.started
        cpu_now, children_now = cpu_times()
        cpu_used, children_used = cpu_now - window.cpu_before, children_now - window.cpu_children_before
        cg_cpu = container_cpu_seconds()
        row = {
            "chart": window.chart, "pages": window.pages if window.pages is not None else "",
            "stage": window.stage, "seconds": round(seconds, 2),
            "rss_before_mb": _mb(before), "rss_peak_mb": _mb(peak), "rss_after_mb": _mb(after),
            "spike_mb": _mb(peak - before) if before is not None else None,
            "retained_mb": _mb(after - before) if before is not None and after is not None else None,
            "hwm_mb": _mb(hwm), "children_peak_mb": _mb(window.children_peak),
            "total_peak_mb": _mb(max(window.total_peak, peak)),
            "container_before_mb": _mb(window.container_before),
            "container_peak_mb": _mb(window.container_peak or None),
            "container_limit_mb": _mb(container_limit()),
            "concurrent": window.concurrent, "error": (error or "")[:200],
            "container_anon_mb": _mb(window.container_at_peak.get("anon")),
            "container_file_mb": _mb(window.container_at_peak.get("file")),
            "rss_anon_peak_mb": _mb(window.rss_at_peak.get("anon")),
            "rss_file_peak_mb": _mb(window.rss_at_peak.get("file")),
            "rss_shmem_peak_mb": _mb(window.rss_at_peak.get("shmem")),
            "cpu_seconds": round(cpu_used, 2), "cpu_children_seconds": round(children_used, 2),
            "cpu_avg_cores": round((cpu_used + children_used) / seconds, 2) if seconds > 0 else None,
            "cpu_peak_cores": round(window.cpu_peak, 2) or None,
            "container_cpu_seconds": (round(cg_cpu - window.container_cpu_before, 2)
                                      if cg_cpu is not None and window.container_cpu_before is not None else None),
            "cpu_limit_cores": cpu_limit_cores(),
        }
        logger.info(
            "memory %s: before %s MB, peak %s (anon %s, file %s), after %s, spike %s, retained %s, children %s, "
            "container peak %s MB, %ss; cpu %ss + children %ss (avg %s cores, peak %s, limit %s)%s",
            window.stage, row["rss_before_mb"], row["rss_peak_mb"], row["rss_anon_peak_mb"], row["rss_file_peak_mb"],
            row["rss_after_mb"], row["spike_mb"], row["retained_mb"], row["children_peak_mb"],
            row["container_peak_mb"], row["seconds"], row["cpu_seconds"], row["cpu_children_seconds"],
            row["cpu_avg_cores"], row["cpu_peak_cores"], row["cpu_limit_cores"],
            "" if window.concurrent <= 1 else f" ({window.concurrent} running in this process)",
        )
        _append("memory_stages", STAGE_COLUMNS, row)
        return row
    except Exception as exc:  # noqa: BLE001
        logger.debug("memory profile: end failed: %s", exc)
        return None


# --------------------------------------------------------------------------- models and charts

_MODELS_LOADED: list[str] = []


def records_load(name: str):
    """Decorate a model loader: with MEMORY_PROFILE on, each call writes a memory_models row (RSS it added,
    seconds). Off, the loader runs as it is. Other threads allocating meanwhile count too -- read it on a
    one-worker run."""
    import functools

    def wrap(fn):
        @functools.wraps(fn)
        def inner(*args, **kwargs):
            if not enabled():
                return fn(*args, **kwargs)
            before, started, error = process_rss(), time.monotonic(), ""
            try:
                return fn(*args, **kwargs)
            except BaseException as exc:
                error = type(exc).__name__
                raise
            finally:
                try:
                    after = process_rss()
                    _MODELS_LOADED.append(name)
                    row = {"model": name, "rss_after_mb": _mb(after),
                           "added_mb": _mb(after - before) if None not in (after, before) else None,
                           "seconds": round(time.monotonic() - started, 2), "error": error}
                    logger.info("memory model %s: +%s MB in %ss", name, row["added_mb"], row["seconds"])
                    _append("memory_models", MODEL_COLUMNS, row)
                except Exception:  # noqa: BLE001
                    pass
        return inner
    return wrap


def chart_released(chart: str, pages: Any, rss_end: Optional[int], rss_after_gc: Optional[int],
                   rss_after_trim: Optional[int]) -> Optional[dict[str, Any]]:
    """The memory_charts row for one chart (common/memory_release.after_chart). Never raises."""
    if not enabled():
        return None
    try:
        split = container_stat()
        row = {"chart": chart, "pages": pages if pages is not None else "", "rss_end_mb": _mb(rss_end),
               "rss_after_gc_mb": _mb(rss_after_gc), "rss_after_trim_mb": _mb(rss_after_trim),
               "container_mb": _mb(container_bytes()), "container_anon_mb": _mb(split.get("anon")),
               "container_file_mb": _mb(split.get("file")), "models_loaded": ";".join(_MODELS_LOADED)}
        own = rss_split()
        row.update({"rss_anon_end_mb": _mb(own.get("anon")), "rss_file_end_mb": _mb(own.get("file")),
                    "rss_shmem_end_mb": _mb(own.get("shmem"))})
        logger.info("memory chart %s released: end %s MB, after gc %s, after trim %s, container %s",
                    chart, row["rss_end_mb"], row["rss_after_gc_mb"], row["rss_after_trim_mb"], row["container_mb"])
        _append("memory_charts", CHART_COLUMNS, row)
        return row
    except Exception as exc:  # noqa: BLE001
        logger.debug("memory profile: chart row failed: %s", exc)
        return None


# --------------------------------------------------------------------------- files

_FILE_LOCK = threading.Lock()


def _to_file() -> bool:
    if (os.environ.get("LOCAL_FILES") or "true").strip().lower() not in _TRUE:
        return False
    return (os.environ.get("LOG_TO_FILE") or "true").strip().lower() in _TRUE


def _upgrade_header(path: Path, columns: tuple[str, ...]) -> None:
    """A file started today under older columns is rewritten under the new ones (its rows kept, new columns
    empty), so a release mid-day never misaligns rows (2026-12-30: the RSS split columns)."""
    with path.open(encoding="utf-8", newline="") as fh:
        header = next(csv.reader(fh), None)
    if header is None or tuple(header) == tuple(columns):
        return
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def _append(stem: str, columns: tuple[str, ...], row: dict[str, Any]) -> None:
    if not _to_file():
        return
    try:
        from common.logging_setup import resolve_log_dir

        folder = resolve_log_dir()
        folder.mkdir(parents=True, exist_ok=True)
        from common.ist import now_ist

        path = folder / f"{stem}.{now_ist().date().isoformat()}.csv"
        full = {"time": now_ist().isoformat(timespec="milliseconds"),
                "host": os.environ.get("HOSTNAME") or "", "pid": os.getpid(), **row}
        with _FILE_LOCK:
            new = not path.exists()
            if not new:
                _upgrade_header(path, columns)
            with path.open("a", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
                if new:
                    writer.writeheader()
                writer.writerow(full)
    except Exception as exc:  # noqa: BLE001
        logger.debug("memory profile: could not write %s: %s", stem, exc)
