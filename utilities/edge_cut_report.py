#!/usr/bin/env python3
"""Which pages already in the database the edge-cut check (readability E1, 2026-12-05) would
call cut, and how readability called them. Reads only; prints numbers, never page text.

Uses each page's stored layout: Final OCR 2 (Azure) lines when Azure read it, else Final OCR 1
word boxes; the page image too when it is still in the chart's working folder.

    cd core-pipeline && source .venv/bin/activate
    python ../utilities/edge_cut_report.py                      # every chart
    python ../utilities/edge_cut_report.py --chart 70086373_56514575
    python ../utilities/edge_cut_report.py --run R2 --batch B4 --all-pages

Default output: the pages measured strong or weak (strong = E1 Not readable on the next run).
Needs DATABASE_URL (env or core-pipeline/.env).
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "core-pipeline"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

try:
    from dotenv import load_dotenv

    load_dotenv(CORE / ".env")
except ImportError:
    pass

from common.config import page_image_path  # noqa: E402
from common.db import connect  # noqa: E402
from modules.ocr.edge_cut import measure_page  # noqa: E402

_PAGES = """
SELECT c.chart_name AS chart, p.page_name, p.page_number AS page,
       (SELECT o.raw_text FROM ocr_results o WHERE o.page_id = p.id AND o.ocr_type = 'azuredocintel' LIMIT 1) AS azure,
       (SELECT o.raw_text FROM ocr_results o WHERE o.page_id = p.id AND o.ocr_type = 'docling' LIMIT 1) AS docling,
       to_jsonb(q) ->> 'is_readable' AS readable, to_jsonb(q) ->> 'readability_rule' AS rule
  FROM page_list p
  JOIN chart_list c ON c.id = p.chart_id
  LEFT JOIN ocr_quality_results q ON q.page_id = p.id
 WHERE (%(chart)s::text IS NULL OR c.chart_name = %(chart)s)
   AND (%(run)s::text IS NULL OR c.run_id = %(run)s)
   AND (%(batch)s::text IS NULL OR c.batch_id = %(batch)s)
 ORDER BY c.chart_name, p.page_number
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--chart")
    ap.add_argument("--run")
    ap.add_argument("--batch")
    ap.add_argument("--all-pages", action="store_true", help="print every page, not only strong / weak")
    args = ap.parse_args()
    counts: Counter = Counter()
    with connect() as conn:
        rows = conn.execute(_PAGES, {"chart": args.chart, "run": args.run, "batch": args.batch}).fetchall()
    print("chart\tpage\tstrength\tside\tlines\ttouching\tbroken\timage_ink\tsource\treadable_now\trule_now")
    for row in rows:
        image = page_image_path(row["chart"], row["page_name"])
        out = measure_page(azure_raw=row["azure"], docling_raw=row["docling"],
                           image_path=image if image.is_file() else None)
        strength = out.get("strength") if out.get("measured") else "not measured"
        counts[strength] += 1
        if args.all_pages or strength in ("strong", "weak"):
            ink = out.get("image_confirmed")
            print("\t".join(str(v) for v in (
                row["chart"], row["page"], strength, out.get("side") or "", out.get("lines") or "",
                out.get("touching") if out.get("touching") is not None else "",
                out.get("broken") if out.get("broken") is not None else "",
                "" if ink is None else f"{ink:.0%}", out.get("source") or "", row["readable"] or "", row["rule"] or "")))
    print("\n" + ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())), f"(pages: {len(rows)})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
