#!/usr/bin/env python3
"""Find a list of charts in Blob and batch-run them, grouped by folder.

Give it a file of chart names (thousands are fine) and a Blob location. It walks the
folder tree under that location ONCE. It lists only the virtual folders (Run / Batch /
DEID_PNGs), never the page files, and stops at each chart folder, so 7,000 charts
take a few hundred listing calls, not 7,000 searches. Charts are then grouped by the
folder that holds them, and each group goes to POST /api/charts/batch-run as one
chart_list (split into chunks of --chunk).

The chart list: .txt / .csv (one name per line, first column) or .xlsx (the
"Folder Name" / "chart_name" column, else the first column).

Counts each chart's pages (one listing per chart, 32 in parallel; --no-pages to skip) and
writes ``utilities/output/find_and_batch_run_<date>.csv`` with each chart's location
(NOT FOUND / several places), page count and the trigger id the API returned.

Uses the core-pipeline venv and the Azure settings in ``core-pipeline/.env``;
``ORCHESTRATOR_API_KEY`` from there too, sent when it is set.

Examples (from core-pipeline, venv active)::

    # see what it would send, nothing started
    python ../utilities/find_and_batch_run.py charts.txt --dry-run

    # run them on the VM's API, results to Processed/<RunN of each folder>
    python ../utilities/find_and_batch_run.py charts.xlsx --api http://localhost:8001 --skip-completed

    python ../utilities/find_and_batch_run.py charts.csv --blob imaging-pipeline/Raw_Input/Run4 \\
        --output-path Processed/Run4 --chunk 300 --skip-ocr
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from find_blob_folders import (  # noqa: E402  (loads core-pipeline/.env and its path)
    DEFAULT_BLOB,
    _folder_column,
    _silence_sdk,
    find_folders,
    split_blob,
)

_RUN = re.compile(r"(?i)^run\d+$")
_PAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".tif", ".tiff")


def _page_number(name: str, fallback: int) -> int:
    """The page number in a page file's name (7.jpg, page_007.png -> 7), else its place in the folder."""
    digits = re.findall(r"\d+", Path(name).stem)
    return int(digits[-1]) if digits else fallback


def list_pages(container: str, folders: list[str], workers: int) -> dict[str, list[tuple[int, str]]]:
    """Blob path of each chart folder (container/...) -> its page images as (page number, file name), sorted, listed in
    parallel (one listing per chart, ``workers`` at a time); None when the listing failed. A multi-page TIFF is one
    file."""
    from concurrent.futures import ThreadPoolExecutor

    from common.db.blob_store import get_container_client

    client = get_container_client(container)

    def one(path: str):
        prefix = path.split("/", 1)[1].rstrip("/") + "/"
        try:
            files = sorted(str(b.name)[len(prefix):] for b in client.list_blobs(name_starts_with=prefix)
                           if str(b.name).lower().endswith(_PAGE_SUFFIXES))
        except Exception:  # noqa: BLE001 -- one bad listing leaves that chart's pages empty
            return path, None
        return path, sorted((_page_number(f, i), f) for i, f in enumerate(files, 1))

    out: dict = {}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for i, (path, n) in enumerate(pool.map(one, folders), 1):
            out[path] = n
            if i % 500 == 0:
                print(f"  pages counted for {i} / {len(folders)} chart(s)", flush=True)
    return out


def read_names(path: Path, column: str | None) -> list[str]:
    """Chart names in file order, blanks and repeats dropped."""
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook

        ws = load_workbook(path, read_only=False).active
        col, start = _folder_column(ws, column)
        raw = [ws.cell(r, col).value for r in range(start, ws.max_row + 1)]
    else:
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        raw = [row[0] if row else "" for row in rows]
        if raw and raw[0] and not any(ch.isdigit() for ch in str(raw[0])):
            raw = raw[1:]  # a header
    seen: set[str] = set()
    out: list[str] = []
    for value in raw:
        name = str(value or "").strip()
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            out.append(name)
    return out


def default_output(input_path: str) -> str:
    """Processed/<RunN> from the input folder (Raw_Input/Run3/Batch2/DEID_PNGs -> Processed/Run3), else Processed."""
    run = next((part for part in input_path.split("/") if _RUN.match(part)), None)
    return f"Processed/{run}" if run else "Processed"


def post(api: str, body: dict, key: str | None) -> dict:
    req = urllib.request.Request(f"{api.rstrip('/')}/api/charts/batch-run", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **({"X-API-Key": key} if key else {})},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as err:
        return {"error": f"HTTP {err.code}: {err.read().decode(errors='replace')[:500]}"}
    except urllib.error.URLError as err:
        return {"error": str(err.reason)}


def main() -> None:
    _silence_sdk()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("charts", type=Path, help="File of chart names (.txt / .csv / .xlsx)")
    ap.add_argument("--blob", default=DEFAULT_BLOB, help=f"Where to search, container/prefix (default {DEFAULT_BLOB})")
    ap.add_argument("--column", help="Excel column holding the names (default Folder Name / chart_name / first)")
    ap.add_argument("--api", default="http://localhost:8001", help="core-pipeline API (default http://localhost:8001)")
    ap.add_argument("--output-path", help="Processed folder for every group (default Processed/<RunN of the folder>)")
    ap.add_argument("--chunk", type=int, default=500, help="Charts per batch-run call (default 500)")
    ap.add_argument("--skip-completed", action="store_true", help="Skip charts already finished")
    ap.add_argument("--skip-ocr", action="store_true", help="Reuse existing OCR (no Azure Document Intelligence bill)")
    ap.add_argument("--run-through", help="Stop after this stage")
    ap.add_argument("--only", nargs="+", help="Run only these stages")
    ap.add_argument("--dry-run", action="store_true", help="Locate and print the calls; start nothing")
    ap.add_argument("--no-pages", action="store_true", help="Do not count each chart's pages (faster)")
    ap.add_argument("--page-workers", type=int, default=32, help="Parallel page listings (default 32)")
    args = ap.parse_args()

    names = read_names(args.charts, args.column)
    if not names:
        raise SystemExit(f"No chart names in {args.charts}")
    container, prefix = split_blob(args.blob)
    print(f"locating {len(names)} chart(s) under {container}/{prefix} (folders only, one walk)", flush=True)
    done = 0

    def on_found(_name: str, _paths: list[str]) -> None:
        nonlocal done
        done += 1
        if done % 250 == 0:
            print(f"  {done} found", flush=True)

    found = find_folders(container, prefix, {n.casefold() for n in names}, on_found)

    groups: dict[str, list[str]] = {}
    location: dict[str, str] = {}
    for name in names:
        paths = found.get(name.casefold()) or []
        if not paths:
            location[name] = "NOT FOUND"
            continue
        location[name] = " | ".join(paths)
        # Several places: the first is run; the CSV lists them all.
        parent = paths[0].split("/", 1)[1].rsplit("/", 1)[0]
        groups.setdefault(parent, []).append(paths[0].rsplit("/", 1)[1])
    missing = sum(1 for v in location.values() if v == "NOT FOUND")
    twice = sum(1 for v in location.values() if " | " in v)
    print(f"found {len(names) - missing}, not found {missing}, in several places {twice}; "
          f"{len(groups)} folder(s)", flush=True)

    # 2027-01-02 (user: "get the page numbers too"): each chart's page count, listed in parallel.
    pages: dict[str, int] = {}
    page_files: dict = {}
    if not args.no_pages:
        firsts = [(found.get(n.casefold()) or [None])[0] for n in names]
        folders = [f for f in firsts if f]
        print(f"counting pages of {len(folders)} chart(s), {args.page_workers} at a time", flush=True)
        listed = list_pages(container, folders, args.page_workers)
        page_files = {n.casefold(): listed[f] for n, f in zip(names, firsts) if f}
        pages = {k: (-1 if v is None else len(v)) for k, v in page_files.items()}
        counted = [v for v in pages.values() if v >= 0]
        print(f"pages: {sum(counted):,} in {len(counted)} chart(s)"
              f"{f', {len(pages) - len(counted)} could not be listed' if len(counted) < len(pages) else ''}", flush=True)

    key = os.environ.get("ORCHESTRATOR_API_KEY") or None
    run_of: dict[str, str] = {}
    calls = 0
    for input_path, charts in sorted(groups.items()):
        for i in range(0, len(charts), max(1, args.chunk)):
            part = charts[i:i + max(1, args.chunk)]
            body = {"input_type": "blob", "container_name": container, "input_path": input_path,
                    "output_path": args.output_path or default_output(input_path), "chart_list": part,
                    "skip_completed": args.skip_completed, "skip_ocr": args.skip_ocr}
            if args.run_through:
                body["run_through"] = args.run_through
            if args.only:
                body["only"] = args.only
            calls += 1
            n_pages = sum(max(pages.get(c.casefold(), 0), 0) for c in part)
            label = (f"[{calls}] {input_path}: {len(part)} chart(s){f', {n_pages:,} pages' if pages else ''} "
                     f"-> {body['output_path']}")
            if args.dry_run:
                print(f"{label} (dry run)", flush=True)
                continue
            got = post(args.api, body, key)
            run_id = str(got.get("trigger_id") or got.get("error") or "")
            print(f"{label}: trigger {run_id or json.dumps(got)[:200]}, queued {got.get('charts_queued')}, "
                  f"missing {got.get('charts_missing')}, skipped {got.get('charts_skipped_completed')}", flush=True)
            for chart in part:
                run_of[chart.casefold()] = run_id

    out_dir = HERE / "output"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"find_and_batch_run_{date.today().isoformat()}.csv"
    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["chart_name", "location", "pages", "trigger_id"])
        for name in names:
            n = pages.get(name.casefold())
            w.writerow([name, location[name], "" if n is None else ("ERROR" if n < 0 else n),
                        run_of.get(name.casefold(), "")])
    if not args.no_pages:
        # 2027-01-02 (user: "the downloaded csv needs the page number"): one row per page.
        per_page = out_dir / f"find_and_batch_run_pages_{date.today().isoformat()}.csv"
        with per_page.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["chart_name", "page_number", "page_file", "location"])
            for name in names:
                for number, file in page_files.get(name.casefold()) or []:
                    w.writerow([name, number, file, location[name].split(" | ")[0]])
        print(f"saved {per_page}", flush=True)
    print(f"{calls} batch-run call(s){' (dry run)' if args.dry_run else ''}; saved {out}", flush=True)


if __name__ == "__main__":
    main()
