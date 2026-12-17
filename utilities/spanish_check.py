"""Is a chart / note Spanish? Reads OCR text from the database and says Spanish / Mixed / English (2026-12-17, user).

    # a list of charts: one line per chart
    core-pipeline/.venv/bin/python utilities/spanish_check.py --charts <chart1> <chart2> ...
    core-pipeline/.venv/bin/python utilities/spanish_check.py --chart-list charts.txt --csv spanish.csv

    # one chart, page by page (all pages, or the ones named)
    core-pipeline/.venv/bin/python utilities/spanish_check.py --charts <chart> --pages 3 4 5

    # text files, or a folder of .txt
    core-pipeline/.venv/bin/python utilities/spanish_check.py page3.txt page4.txt

From the database (DATABASE_URL, as core-pipeline reads it; read only): each page's best OCR text -- Azure Document
Intelligence, else Docling, else Tesseract.

Per chart: the first --sample (default 3) pages with enough words to tell are read together -- that call is the
chart's. Every page is also called on its own, and the counts of Spanish / Mixed / English pages are shown beside it.
--chart-list: a text or CSV file, one chart name per line (the first column; a header line "chart..." is skipped).
--pages: those pages only (with one chart, each page is printed). --csv writes one row per chart.

The rule (core-pipeline/modules/ocr/language.py): Spanish when at least 60% of the common function words found are
Spanish and there are at least 12 of them; Mixed from 25%; English below; Unknown when too few words to tell.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core-pipeline"))

from modules.ocr.language import detect, detect_note  # noqa: E402

ENGINES = ("azuredocintel", "docling", "tesseract")
CSV_COLUMNS = ["chart", "language", "spanish_share", "sample_pages", "pages", "spanish_pages", "mixed_pages",
               "english_pages", "unknown_pages", "note"]


def chart_pages(conn, chart_name: str, page_numbers: list[int]) -> list[tuple[str, str]] | None:
    """[(page label, text)] in page order (every page when ``page_numbers`` is empty); None: no such chart."""
    from common.db import get_chart_by_name, get_ocr_texts, list_pages

    chart = get_chart_by_name(conn, chart_name)
    if not chart:
        return None
    chart_id = int(chart["id"])
    pages = sorted(list_pages(conn, chart_id), key=lambda p: int(p.get("page_number") or 0))
    by_engine = {engine: get_ocr_texts(conn, chart_id, engine) for engine in ENGINES}
    wanted = set(page_numbers)
    out = []
    for page in pages:
        number = int(page.get("page_number") or 0)
        if wanted and number not in wanted:
            continue
        text = next((by_engine[e][page["id"]] for e in ENGINES if (by_engine[e].get(page["id"]) or "").strip()), "")
        out.append((f"page {number} ({page['page_name']})", text))
    return out


def chart_row(chart_name: str, pages: list[tuple[str, str]] | None, sample: int) -> dict[str, object]:
    """One chart's call: the first ``sample`` pages with enough words, read together; every page counted on its own."""
    if pages is None:
        return {"chart": chart_name, "language": "not found", "note": "no such chart in the database"}
    calls = [(label, text, detect(text)) for label, text in pages]
    if not any(text.strip() for _, text, _ in calls):
        return {"chart": chart_name, "language": "unknown", "pages": len(calls), "note": "no OCR text"}
    readable = [(label, text) for label, text, call in calls if call.language != "unknown"][:sample]
    picked = readable or [(label, text) for label, text, _ in calls][:sample]
    note = detect_note(text for _, text in picked)
    count = lambda lang: sum(1 for *_, call in calls if call.language == lang)  # noqa: E731
    return {"chart": chart_name, "language": note.language, "spanish_share": f"{note.spanish_share:.0%}",
            "sample_pages": ", ".join(label.split(" (")[0].replace("page ", "") for label, _ in picked),
            "pages": len(calls), "spanish_pages": count("spanish"), "mixed_pages": count("mixed"),
            "english_pages": count("english"), "unknown_pages": count("unknown"), "note": ""}


def chart_names(args: argparse.Namespace) -> list[str]:
    names = list(args.charts or [])
    if args.chart_list:
        with open(Path(args.chart_list).expanduser(), newline="", encoding="utf-8-sig") as handle:
            for i, row in enumerate(csv.reader(handle)):
                name = (row[0] if row else "").strip()
                if not name or (i == 0 and name.lower().startswith("chart")):
                    continue
                names.append(name)
    return list(dict.fromkeys(names))


def texts_from_files(paths: list[str]) -> list[tuple[str, str]]:
    files: list[Path] = []
    for raw in paths:
        path = Path(raw).expanduser()
        files.extend(sorted(path.glob("*.txt")) if path.is_dir() else [path])
    return [(f.name, f.read_text(encoding="utf-8", errors="replace")) for f in files]


def print_pages(pages: list[tuple[str, str]]) -> None:
    for label, text in pages:
        call = detect(text)
        print(f"{label:40} {call.language:8} Spanish {call.spanish_share:6.0%}  "
              f"(es {call.spanish_words}, en {call.english_words}, accents {call.spanish_letters})")
    note = detect_note(text for _, text in pages)
    print("-" * 90)
    print(f"{'ALL PAGES READ TOGETHER':40} {note.language.upper():8} Spanish {note.spanish_share:6.0%}  "
          f"(es {note.spanish_words}, en {note.english_words}, accents {note.spanish_letters})")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="*", help="text files or folders of .txt (instead of charts)")
    parser.add_argument("--charts", nargs="*", default=[], help="chart names")
    parser.add_argument("--chart-list", help="file with one chart name per line (txt or csv, first column)")
    parser.add_argument("--pages", nargs="*", type=int, default=[], help="page numbers only (default: every page)")
    parser.add_argument("--sample", type=int, default=3, help="pages read together for a chart's call (default 3)")
    parser.add_argument("--csv", help="write one row per chart to this CSV")
    parser.add_argument("--json", action="store_true", help="print JSON")
    args = parser.parse_args()
    names = chart_names(args)
    if bool(names) == bool(args.files):
        parser.error("give --charts / --chart-list, or text files / folders (not both)")

    if args.files:
        print_pages(texts_from_files(args.files))
        return

    from common.db import connect

    rows = []
    with connect() as conn:
        if len(names) == 1 and args.pages:
            pages = chart_pages(conn, names[0], args.pages)
            if pages is None:
                raise SystemExit(f"No chart named {names[0]!r} in the database.")
            print_pages(pages)
            return
        for name in names:
            rows.append(chart_row(name, chart_pages(conn, name, args.pages), args.sample))

    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print(f"{'chart':32} {'language':10} {'spanish':>7}  {'pages':>5}  {'es':>4} {'mix':>4} {'en':>4} {'?':>4}  sample")
        for r in rows:
            print(f"{str(r['chart']):32} {str(r['language']):10} {str(r.get('spanish_share', '')):>7}  "
                  f"{str(r.get('pages', '')):>5}  {str(r.get('spanish_pages', '')):>4} {str(r.get('mixed_pages', '')):>4} "
                  f"{str(r.get('english_pages', '')):>4} {str(r.get('unknown_pages', '')):>4}  "
                  f"{r.get('sample_pages') or r.get('note') or ''}")
        spanish = sum(1 for r in rows if r["language"] == "spanish")
        print(f"\n{len(rows)} charts: {spanish} Spanish, {sum(1 for r in rows if r['language'] == 'mixed')} Mixed, "
              f"{sum(1 for r in rows if r['language'] == 'english')} English")
    if args.csv:
        with open(Path(args.csv).expanduser(), "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        print(f"Wrote {args.csv}")


if __name__ == "__main__":
    main()
