#!/usr/bin/env python3
"""Look up a list of chart names in Blob: Run, Batch, location and page count.

Give it a file of chart names (thousands are fine). It walks the folder tree under the
Blob location ONCE -- folders only (Run / Batch / DEID_PNGs), never the page files, and
it stops at each chart folder -- then lists each found chart's folder to count its pages,
32 charts at a time. Nothing is run or changed.

The chart list: .txt / .csv (one name per line, first column) or .xlsx (the
"Folder Name" / "chart_name" column, else the first column).

Chart folders are named A_B. The list may hold the whole name or one half (a RecordID):
it matches A or B exactly (--part first / second / any, default any), never a substring.

Writes ``utilities/output/located_charts_<date>.csv``:
searched, chart_name (the folder), run, batch, location, page_count. A name in several
folders gets one row per folder; a name not found gets NOT FOUND.

Uses the core-pipeline venv and the Azure settings in ``core-pipeline/.env``.

Examples (from core-pipeline, venv active)::

    python ../utilities/locate_charts.py charts.txt
    python ../utilities/locate_charts.py charts.xlsx --blob imaging-pipeline/Raw_Input --out ~/located.csv
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from find_blob_folders import (  # noqa: E402  (loads core-pipeline/.env and its path)
    _CHART_FOLDER,
    DEFAULT_BLOB,
    _child_prefixes,
    _folder_column,
    _silence_sdk,
    split_blob,
)

_RUN = re.compile(r"(?i)^run\s*\d+$")
_BATCH = re.compile(r"(?i)^batch\s*\d+$")
_PAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".pdf")


def read_names(path: Path, column: str | None) -> list[str]:
    """Chart names in file order, blanks and repeats dropped."""
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook

        ws = load_workbook(path).active
        col, start = _folder_column(ws, column)
        raw = [ws.cell(r, col).value for r in range(start, ws.max_row + 1)]
    else:
        with path.open(encoding="utf-8-sig", newline="") as f:
            raw = [row[0] if row else "" for row in csv.reader(f)]
        if raw and raw[0] and not any(ch.isdigit() for ch in str(raw[0])):
            raw = raw[1:]  # a header
    seen: set[str] = set()
    out: list[str] = []
    for value in raw:
        name = _key(value)
        if name and name not in seen:
            seen.add(name)
            out.append(str(value).strip()[:-2] if re.fullmatch(r"\d+\.0", str(value).strip()) else str(value).strip())
    return out


def _key(value: object) -> str:
    """A name as searched: trimmed, case-folded, an Excel number's '.0' dropped."""
    text = str(value or "").strip()
    return (text[:-2] if re.fullmatch(r"\d+\.0", text) else text).casefold()


def find_charts(container: str, prefix: str, wanted: set[str], part: str) -> dict[str, list[str]]:
    """Each wanted name (casefold) -> the chart folders it names, in one walk of the folder tree (folders only).
    A chart folder is A_B: it matches a name equal to the whole name, or (2027-01-02, user: "I will get only 1 part
    ... exact match") to A (``part`` first), B (second) or either (any) -- exactly, never a substring."""
    from common.db.blob_store import get_container_client

    client = get_container_client(container)
    found: dict[str, list[str]] = {name: [] for name in wanted}
    pending, seen = [prefix.strip("/")], set()
    done = 0
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        for child in _child_prefixes(client, current):
            leaf = child.rsplit("/", 1)[-1]
            if _CHART_FOLDER.match(leaf):
                first, _, second = leaf.partition("_")
                keys = {leaf.casefold()}
                if part in ("first", "any"):
                    keys.add(first.casefold())
                if part in ("second", "any"):
                    keys.add(second.casefold())
                for key in keys & wanted:
                    found[key].append(f"{container}/{child}")
                    done += 1
                    if done % 500 == 0:
                        print(f"  {done} found", flush=True)
                continue  # a chart folder holds only pages: never listed here
            pending.append(child)
    return found


def run_and_batch(path: str) -> tuple[str, str]:
    """The Run / Batch folder names in a chart's path (Raw_Input/Run3/Batch2/DEID_PNGs/<chart>)."""
    parts = path.split("/")
    run = next((p for p in parts if _RUN.match(p)), "")
    batch = next((p for p in parts if _BATCH.match(p)), "")
    return run, batch


def page_counts(container: str, folders: list[str], workers: int) -> dict[str, int]:
    """Blob path of each chart folder (container/...) -> its page files (-1 when the listing failed), 32 at a time.
    A multi-page TIFF / PDF counts as one file."""
    from common.db.blob_store import get_container_client

    client = get_container_client(container)

    def one(path: str) -> tuple[str, int]:
        prefix = path.split("/", 1)[1].rstrip("/") + "/"
        try:
            return path, sum(1 for b in client.list_blobs(name_starts_with=prefix)
                             if str(b.name).lower().endswith(_PAGE_SUFFIXES))
        except Exception:  # noqa: BLE001 -- one bad listing leaves that chart's count empty
            return path, -1

    out: dict[str, int] = {}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for i, (path, n) in enumerate(pool.map(one, folders), 1):
            out[path] = n
            if i % 500 == 0:
                print(f"  pages counted for {i} / {len(folders)}", flush=True)
    return out


def main() -> None:
    _silence_sdk()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("charts", type=Path, help="File of chart names (.txt / .csv / .xlsx)")
    ap.add_argument("--blob", default=DEFAULT_BLOB, help=f"Where to search, container/prefix (default {DEFAULT_BLOB})")
    ap.add_argument("--column", help="Excel column holding the names (default Folder Name / chart_name / first)")
    ap.add_argument("--part", choices=("first", "second", "any"), default="any",
                    help="The list holds one half of the A_B folder name: first (A), second (B) or any (default any); "
                         "a full A_B name always matches")
    ap.add_argument("--workers", type=int, default=32, help="Chart folders listed at a time for page counts (default 32)")
    ap.add_argument("--out", type=Path, help="Output CSV (default utilities/output/located_charts_<date>.csv)")
    args = ap.parse_args()

    names = read_names(args.charts, args.column)
    if not names:
        raise SystemExit(f"No chart names in {args.charts}")
    container, prefix = split_blob(args.blob)
    print(f"locating {len(names)} chart(s) under {container}/{prefix} (matching part: {args.part})", flush=True)
    found = find_charts(container, prefix, {_key(n) for n in names}, args.part)
    folders = sorted({p for n in names for p in found.get(_key(n)) or []})
    print(f"found {sum(1 for n in names if found.get(_key(n)))} of {len(names)}; counting pages in "
          f"{len(folders)} folder(s)", flush=True)
    counts = page_counts(container, folders, args.workers)

    out = args.out or HERE / "output" / f"located_charts_{date.today().isoformat()}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    missing = 0
    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["searched", "chart_name", "run", "batch", "location", "page_count"])
        for name in names:
            paths = found.get(_key(name)) or []
            if not paths:
                missing += 1
                w.writerow([name, "", "", "", "NOT FOUND", ""])
            for path in paths:
                n = counts.get(path, -1)
                w.writerow([name, path.rsplit("/", 1)[-1], *run_and_batch(path), path, "ERROR" if n < 0 else n])
    total = sum(n for n in counts.values() if n > 0)
    print(f"not found {missing}; {total:,} pages; saved {out}", flush=True)


if __name__ == "__main__":
    main()
