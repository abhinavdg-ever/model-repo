"""Is a note Spanish? Reads the OCR text of a few pages and says Spanish / Mixed / English (2026-12-17, user).

    core-pipeline/.venv/bin/python utilities/spanish_check.py --chart <chart_name> --pages 3 4 5
    core-pipeline/.venv/bin/python utilities/spanish_check.py --chart <chart_name>            # every page
    core-pipeline/.venv/bin/python utilities/spanish_check.py page3.txt page4.txt              # text files
    core-pipeline/.venv/bin/python utilities/spanish_check.py ~/Desktop/note_texts/            # a folder of .txt

From the database (DATABASE_URL, as core-pipeline reads it; read only): each page's best OCR text -- Azure Document
Intelligence, else Docling, else Tesseract. Prints each page's call and the note's (the pages read together), with
the share of Spanish function words and the counts behind it. --json prints the same as JSON.

The rule (core-pipeline/modules/ocr/language.py): Spanish when at least 60% of the common function words found are
Spanish and there are at least 12 of them; Mixed from 25%; English below; Unknown when too few words to tell.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core-pipeline"))

from modules.ocr.language import detect, detect_note  # noqa: E402

ENGINES = ("azuredocintel", "docling", "tesseract")


def texts_from_db(chart_name: str, page_numbers: list[int]) -> list[tuple[str, str]]:
    """[(page label, text)] for the chart's pages (all when ``page_numbers`` is empty), in page order."""
    from common.db import connect, get_chart_by_name, get_ocr_texts, list_pages

    with connect() as conn:
        chart = get_chart_by_name(conn, chart_name)
        if not chart:
            raise SystemExit(f"No chart named {chart_name!r} in the database.")
        chart_id = int(chart["id"])
        pages = sorted(list_pages(conn, chart_id), key=lambda p: int(p.get("page_number") or 0))
        by_engine = {engine: get_ocr_texts(conn, chart_id, engine) for engine in ENGINES}
    wanted = set(page_numbers)
    out = []
    for page in pages:
        number = int(page.get("page_number") or 0)
        if wanted and number not in wanted:
            continue
        text = next((by_engine[e].get(page["id"]) for e in ENGINES if (by_engine[e].get(page["id"]) or "").strip()), "")
        out.append((f"page {number} ({page['page_name']})", text or ""))
    missing = wanted - {int(p.get("page_number") or 0) for p in pages}
    if missing:
        print(f"Not in the chart: pages {sorted(missing)}", file=sys.stderr)
    return out


def texts_from_files(paths: list[str]) -> list[tuple[str, str]]:
    files: list[Path] = []
    for raw in paths:
        path = Path(raw).expanduser()
        files.extend(sorted(path.glob("*.txt")) if path.is_dir() else [path])
    return [(f.name, f.read_text(encoding="utf-8", errors="replace")) for f in files]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="*", help="text files or folders of .txt (instead of --chart)")
    parser.add_argument("--chart", help="chart name; reads the pages' OCR text from the database")
    parser.add_argument("--pages", nargs="*", type=int, default=[], help="page numbers (default: every page)")
    parser.add_argument("--json", action="store_true", help="print JSON")
    args = parser.parse_args()
    if bool(args.chart) == bool(args.files):
        parser.error("give --chart, or text files / folders (not both)")

    pages = texts_from_db(args.chart, args.pages) if args.chart else texts_from_files(args.files)
    if not pages:
        raise SystemExit("No pages to read.")
    per_page = [(label, detect(text)) for label, text in pages]
    note = detect_note(text for _, text in pages)

    if args.json:
        print(json.dumps({"pages": [{"page": label, **call.as_dict()} for label, call in per_page],
                          "note": note.as_dict()}, indent=2))
        return
    for label, call in per_page:
        print(f"{label:40} {call.language:8} Spanish {call.spanish_share:6.0%}  "
              f"(es {call.spanish_words}, en {call.english_words}, accents {call.spanish_letters})")
    print("-" * 90)
    print(f"{'NOTE':40} {note.language.upper():8} Spanish {note.spanish_share:6.0%}  "
          f"(es {note.spanish_words}, en {note.english_words}, accents {note.spanish_letters})")


if __name__ == "__main__":
    main()
