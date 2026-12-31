"""Summarise a memory test run (2026-12-26, user: "Add the memory test you suggested for 1 worker").

The test: one worker, one chart at a time, MEMORY_PROFILE=true, a few charts in a row (small, medium, large). The
worker writes ``memory_stages.<date>.csv`` and ``memory_charts.<date>.csv`` in its log folder
(core-pipeline/common/memory_profile.py). This script reads them and prints:

1. **Per stage** (median over the charts): spike (peak - before), retained (after - before), peak, container peak,
   and the container's anon / file split at the stage's peak -- which stage costs what, and whether the growth is
   the process's own memory (anon) or file cache (file, reclaimable).
2. **Chart over chart**: RSS at the end of each chart, after gc.collect, after malloc_trim, and the container. A
   number that keeps climbing after trim from one chart to the next is a leak; one that drops back is
   fragmentation or cache (memory_release handles that).
3. **Model loads** (first use): RSS each model added.

Run on the VM after the test (Command Prompt / bash alike):

    python utilities/memory_report.py core-pipeline/logs            # or a folder of copied CSVs
    python utilities/memory_report.py core-pipeline/logs --date 2026-12-27

Only numbers and stage / chart names are read; no page content is in these files.
"""
from __future__ import annotations

import argparse
import csv
import statistics
import sys
from collections import defaultdict
from pathlib import Path


def _rows(folder: Path, stem: str, day: str | None) -> list[dict[str, str]]:
    files = sorted(folder.glob(f"{stem}.{day}.csv" if day else f"{stem}.*.csv"))
    out: list[dict[str, str]] = []
    for path in files:
        with open(path, newline="", encoding="utf-8") as fh:
            out.extend(csv.DictReader(fh))
    return out


def _num(value: str | None) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


def _median(values: list[float | None]) -> str:
    known = [v for v in values if v is not None]
    return f"{statistics.median(known):,.0f}" if known else "-"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h) for i, h in enumerate(headers)]
    line = lambda cells: "  ".join(c.rjust(w) if i else c.ljust(w) for i, (c, w) in enumerate(zip(cells, widths)))  # noqa: E731
    return "\n".join([line(headers), line(["-" * w for w in widths]), *(line(r) for r in rows)])


def report(folder: Path, day: str | None = None) -> str:
    stages = [r for r in _rows(folder, "memory_stages", day) if r.get("stage") not in ("chart", None)]
    charts = _rows(folder, "memory_charts", day)
    models = _rows(folder, "memory_models", day)
    parts: list[str] = []
    if stages:
        by_stage: dict[str, list[dict[str, str]]] = defaultdict(list)
        order: list[str] = []
        for row in stages:
            if row["stage"] not in by_stage:
                order.append(row["stage"])
            by_stage[row["stage"]].append(row)
        concurrent = any((_num(r.get("concurrent")) or 1) > 1 for r in stages)
        parts.append("1. Per stage (median MB over %d chart run(s))%s" % (
            len({r.get("chart") for r in stages}),
            "  -- WARNING: stages overlapped (BATCH_WORKERS > 1); numbers are mixed" if concurrent else ""))
        parts.append(_table(
            ["stage", "spike", "retained", "rss peak", "container peak", "anon", "file", "seconds"],
            [[s, _median([_num(r["spike_mb"]) for r in by_stage[s]]),
              _median([_num(r["retained_mb"]) for r in by_stage[s]]),
              _median([_num(r["rss_peak_mb"]) for r in by_stage[s]]),
              _median([_num(r["container_peak_mb"]) for r in by_stage[s]]),
              _median([_num(r.get("container_anon_mb")) for r in by_stage[s]]),
              _median([_num(r.get("container_file_mb")) for r in by_stage[s]]),
              _median([_num(r["seconds"]) for r in by_stage[s]])] for s in order]))
        # 2026-12-31 (user: "Can we add CPU profiling too?"): CPU per stage (rows written before then have none).
        if any(r.get("cpu_seconds") not in (None, "") for r in stages):
            limit = next((r.get("cpu_limit_cores") for r in stages if r.get("cpu_limit_cores")), "")
            parts.append("\n1b. CPU per stage (median; cores = CPU seconds / seconds%s)" % (
                f"; limit {limit} cores" if limit else ""))
            parts.append(_table(
                ["stage", "cpu s", "children s", "avg cores", "peak cores", "container cpu s"],
                [[s, _median([_num(r.get("cpu_seconds")) for r in by_stage[s]]),
                  _median([_num(r.get("cpu_children_seconds")) for r in by_stage[s]]),
                  _median([_num(r.get("cpu_avg_cores")) for r in by_stage[s]]),
                  _median([_num(r.get("cpu_peak_cores")) for r in by_stage[s]]),
                  _median([_num(r.get("container_cpu_seconds")) for r in by_stage[s]])] for s in order]))
    if charts:
        parts.append("\n2. Chart over chart (MB; climbing after trim = leak)")
        parts.append(_table(
            ["chart", "pages", "rss end", "after gc", "after trim", "container", "anon", "file"],
            [[r.get("chart", ""), r.get("pages", ""), r.get("rss_end_mb", ""), r.get("rss_after_gc_mb", ""),
              r.get("rss_after_trim_mb", ""), r.get("container_mb", ""), r.get("container_anon_mb", ""),
              r.get("container_file_mb", "")] for r in charts]))
        trims = [_num(r.get("rss_after_trim_mb")) for r in charts]
        trims = [t for t in trims if t is not None]
        if len(trims) >= 3:
            growth = trims[-1] - trims[0]
            parts.append(f"   after-trim RSS moved {growth:+,.0f} MB over {len(trims)} charts"
                         + ("  -> looks like a leak" if growth > 200 else "  -> flat"))
    if models:
        parts.append("\n3. Model loads (first use)")
        parts.append(_table(["model", "added MB", "seconds"],
                            [[r.get("model", ""), r.get("added_mb", ""), r.get("seconds", "")] for r in models]))
    return "\n".join(parts) if parts else f"No memory_*.csv in {folder} (MEMORY_PROFILE=true and LOG_TO_FILE=true?)"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path, help="the worker's log folder (core-pipeline/logs) or copied CSVs")
    parser.add_argument("--date", help="only this day's files (YYYY-MM-DD)")
    args = parser.parse_args(argv)
    print(report(args.folder, args.date))
    return 0


if __name__ == "__main__":
    sys.exit(main())
