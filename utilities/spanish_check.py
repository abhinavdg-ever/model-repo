"""Is a chart / note Spanish? Reads OCR text from the database and says Spanish / Mixed / English (2026-12-17, user).

    # a list of charts: one line per chart
    core-pipeline/.venv/bin/python utilities/spanish_check.py --charts <chart1> <chart2> ...
    core-pipeline/.venv/bin/python utilities/spanish_check.py --chart-list charts.txt --csv spanish.csv
    core-pipeline/.venv/bin/python utilities/spanish_check.py --tags Run7 Batch3 --pages-csv spanish_pages.csv

    # every page of every chart, each marked Spanish or not (2026-12-17, user: "mark pages as Spanish")
    core-pipeline/.venv/bin/python utilities/spanish_check.py --chart-list charts.txt --pages-csv spanish_pages.csv

    # one chart, page by page (all pages, or the ones named)
    core-pipeline/.venv/bin/python utilities/spanish_check.py --charts <chart> --pages 3 4 5

    # text files, or a folder of .txt
    core-pipeline/.venv/bin/python utilities/spanish_check.py page3.txt page4.txt

From the database (DATABASE_URL, as core-pipeline reads it; read only): each page's best OCR text -- Azure Document
Intelligence, else Docling, else Tesseract.

Per chart: the first --sample (default 3) pages with enough words to tell are read together -- that call is the
chart's. Every page is also called on its own, and the counts of Spanish / Mixed / English pages are shown beside it.
--chart-list: a text or CSV file, one chart name per line (the first column; a header line "chart..." is skipped).
--tags: every chart carrying any of these tags (chart_list.tags; the SQL in utilities/sql/charts_by_tag.sql).
--pages: those pages only (with one chart, each page is printed). --csv writes one row per chart; --pages-csv one
row per page with is_spanish (Yes / No) -- a page is Spanish only when it reads Spanish on its own (2026-12-19,
user: "only very strong evidence"; Mixed / Unknown pages of a Spanish chart were counted Spanish before). The chart table lists each chart's Spanish page numbers.

Since 2026-12-19 the pipeline writes the same columns itself (the section_headers stage, every run); this utility
re-checks charts already run, or a list.

Writes to the database (2026-12-17, user: "writes directly to the chart_list"; "--pages write page_list and chart
will anyway be written"), unless --no-write: spanish / mixed / english / unknown --
  * page_list.language for every page read (its own call) and page_list.spanish_share;
  * chart_list.language, the chart's call (with --pages too, from those pages), used only to filter: review-ui's
    Accuracy View leaves Spanish charts out.
A chart not in the database is skipped. The chart's Last Run At (updated_at) is kept when the database lets the
trigger pause (the table owner), as utilities/tag_chart.py does. Needs schema/migrations/2026-12-17.sql.

The rule (core-pipeline/modules/ocr/language.py): Spanish only on very strong evidence -- more than 80% of the
common function words found are Spanish and there are at least 20 Spanish words (2026-12-19; was 60% / 12); Mixed from 25%; English below; Unknown when too few words to tell.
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
               "english_pages", "unknown_pages", "spanish_page_numbers", "note"]
PAGE_COLUMNS = ["chart", "page_number", "page_name", "is_spanish", "language", "spanish_share", "spanish_words",
                "english_words", "spanish_letters"]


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


def page_number_of(label: str) -> str:
    return label.split(" (")[0].replace("page ", "")


def page_name_of(label: str) -> str:
    return label.split(" (", 1)[1].rstrip(")") if " (" in label else label


def page_rows(chart_name: str, pages: list[tuple[str, str]], chart_language: str) -> list[dict[str, object]]:
    """One row per page, marked Spanish when it reads Spanish on its own (``chart_language`` kept for callers)."""
    rows = []
    for label, text in pages:
        call = detect(text)
        spanish = call.language == "spanish"
        rows.append({"chart": chart_name, "page_number": page_number_of(label), "page_name": page_name_of(label),
                     "is_spanish": "Yes" if spanish else "No", "language": call.language,
                     "spanish_share": f"{call.spanish_share:.0%}", "spanish_words": call.spanish_words,
                     "english_words": call.english_words, "spanish_letters": call.spanish_letters})
    return rows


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
            "sample_pages": ", ".join(page_number_of(label) for label, _ in picked),
            "pages": len(calls), "spanish_pages": count("spanish"), "mixed_pages": count("mixed"),
            "english_pages": count("english"), "unknown_pages": count("unknown"),
            "spanish_page_numbers": ", ".join(str(r["page_number"]) for r in page_rows(chart_name, pages, note.language)
                                              if r["is_spanish"] == "Yes"), "note": ""}


CHARTS_BY_TAG = """
SELECT chart_name FROM chart_list
 WHERE source <> 'manifest' AND tags ?| %s::text[]
 ORDER BY chart_name
"""


TRIGGER = "trg_chart_list_updated_at"
LANGUAGES = ("spanish", "mixed", "english", "unknown")


def write_languages(conn, rows: list[dict[str, object]]) -> None:
    """chart_list.language for every chart found. Keeps updated_at (Last Run At) when the trigger may pause."""
    import psycopg

    calls = [(str(r["language"]), str(r["chart"])) for r in rows if r["language"] in LANGUAGES]
    if not calls:
        return
    if not hasattr(conn, "transaction"):
        print("chart_list.language not written: Postgres only (DB_BACKEND=postgres or both)")
        return

    def write(pause: bool) -> None:
        with conn.transaction():
            if pause:
                conn.execute(f"ALTER TABLE chart_list DISABLE TRIGGER {TRIGGER}")
            with conn.cursor() as cur:
                cur.executemany("UPDATE chart_list SET language = %s WHERE chart_name = %s", calls)
            if pause:
                conn.execute(f"ALTER TABLE chart_list ENABLE TRIGGER {TRIGGER}")

    try:
        write(pause=True)
        print(f"chart_list.language written for {len(calls)} chart(s)")
    except psycopg.errors.UndefinedColumn:
        raise SystemExit("chart_list has no language column: run schema/migrations/2026-12-17.sql (or migrate.sql)")
    except psycopg.errors.InsufficientPrivilege:
        write(pause=False)
        print(f"chart_list.language written for {len(calls)} chart(s) "
              "(not the table owner: their Last Run At moved to now)")


def write_page_languages(conn, pages: list[dict[str, object]]) -> None:
    """page_list.language (each page's own call) and page_list.spanish_share for every page read."""
    import psycopg

    if not pages or not hasattr(conn, "transaction"):
        return
    calls = [(str(p["language"]), str(p["chart"]), str(p["page_name"]))
             for p in pages]
    try:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.executemany(
                    """UPDATE page_list p SET language = %s
                         FROM chart_list c
                        WHERE c.id = p.chart_id AND c.chart_name = %s AND p.page_name = %s""",
                    calls,
                )
    except psycopg.errors.UndefinedColumn:
        raise SystemExit("page_list has no language column: run schema/migrations/2026-12-17.sql (or migrate.sql)")
    shares = [(float(str(p["spanish_share"]).rstrip("%")) / 100, str(p["chart"]), str(p["page_name"]))
              for p in pages if str(p.get("spanish_share") or "").rstrip("%").replace(".", "", 1).isdigit()]
    try:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.executemany(
                    """UPDATE page_list p SET spanish_share = %s
                         FROM chart_list c
                        WHERE c.id = p.chart_id AND c.chart_name = %s AND p.page_name = %s""",
                    shares,
                )
    except psycopg.errors.UndefinedColumn:
        print("page_list.spanish_share not written: run schema/migrations/2026-12-19.sql (or migrate.sql)")
    print(f"page_list.language written for {len(calls)} page(s), "
          f"{sum(1 for c in calls if c[0] == 'spanish')} Spanish")


def chart_names(args: argparse.Namespace, conn=None) -> list[str]:
    names = list(args.charts or [])
    if getattr(args, "tags", None) and conn is not None:
        names += [r["chart_name"] for r in conn.execute(CHARTS_BY_TAG, (list(args.tags),)).fetchall()]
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
    parser.add_argument("--tags", nargs="*", default=[], help="every chart carrying any of these tags")
    parser.add_argument("--csv", help="write one row per chart to this CSV")
    parser.add_argument("--pages-csv", help="write one row per page, marked Spanish or not, to this CSV")
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--no-write", action="store_true", help="do not write chart_list.language")
    args = parser.parse_args()
    names = chart_names(args)
    if bool(names or args.tags) == bool(args.files):
        parser.error("give --charts / --chart-list / --tags, or text files / folders (not both)")

    if args.files:
        print_pages(texts_from_files(args.files))
        return

    from common.db import connect

    rows = []
    pages_out: list[dict[str, object]] = []
    with connect() as conn:
        if args.tags:
            names = chart_names(args, conn)
            if not names:
                raise SystemExit(f"No charts tagged {', '.join(args.tags)}.")
        if len(names) == 1 and args.pages:
            pages = chart_pages(conn, names[0], args.pages)
            if pages is None:
                raise SystemExit(f"No chart named {names[0]!r} in the database.")
            print_pages(pages)
            if not args.no_write:
                row = chart_row(names[0], pages, args.sample)
                write_languages(conn, [row])
                write_page_languages(conn, page_rows(names[0], pages, str(row["language"])))
            return
        for name in names:
            pages = chart_pages(conn, name, args.pages)
            row = chart_row(name, pages, args.sample)
            rows.append(row)
            if pages:
                pages_out += page_rows(name, pages, str(row["language"]))
        if not args.no_write:
            write_languages(conn, rows)
            write_page_languages(conn, pages_out)

    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print(f"{'chart':32} {'language':10} {'spanish':>7}  {'pages':>5}  {'es':>4} {'mix':>4} {'en':>4} {'?':>4}  sample")
        for r in rows:
            print(f"{str(r['chart']):32} {str(r['language']):10} {str(r.get('spanish_share', '')):>7}  "
                  f"{str(r.get('pages', '')):>5}  {str(r.get('spanish_pages', '')):>4} {str(r.get('mixed_pages', '')):>4} "
                  f"{str(r.get('english_pages', '')):>4} {str(r.get('unknown_pages', '')):>4}  "
                  f"{r.get('sample_pages') or r.get('note') or ''}")
            if r.get("spanish_page_numbers"):
                print(f"{'':32} Spanish pages: {r['spanish_page_numbers']}")
        spanish = sum(1 for r in rows if r["language"] == "spanish")
        print(f"\n{len(rows)} charts: {spanish} Spanish, {sum(1 for r in rows if r['language'] == 'mixed')} Mixed, "
              f"{sum(1 for r in rows if r['language'] == 'english')} English")
    if args.csv:
        with open(Path(args.csv).expanduser(), "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        print(f"Wrote {args.csv}")
    if args.pages_csv:
        with open(Path(args.pages_csv).expanduser(), "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=PAGE_COLUMNS)
            writer.writeheader()
            writer.writerows(pages_out)
        print(f"Wrote {args.pages_csv}: {len(pages_out)} pages, "
              f"{sum(1 for r in pages_out if r['is_spanish'] == 'Yes')} Spanish")


if __name__ == "__main__":
    main()
