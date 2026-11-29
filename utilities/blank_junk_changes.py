"""Blank / junk verdicts before and after a rule change, against ground truth (2026-11-29, user).

Read-only. Prints page names, verdicts and rule IDs only -- never page text or the stored reason.

    # 1. before the release (on the VM, from the repo root)
    core-pipeline/.venv/bin/python utilities/blank_junk_changes.py snapshot before.csv
    # 2. deploy, re-run the reviewed charts with skip_ocr: true
    # 3. after
    core-pipeline/.venv/bin/python utilities/blank_junk_changes.py snapshot after.csv
    core-pipeline/.venv/bin/python utilities/blank_junk_changes.py diff before.csv after.csv

``snapshot`` takes chart names after the file; without them, every chart with ground truth
(page_ground_truth). DATABASE_URL comes from the environment or core-pipeline/.env.
"""
from __future__ import annotations

import csv
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ("chart_name", "page_name", "verdict", "rule", "pass_no", "gt")

QUERY = """
SELECT c.chart_name, p.page_name, b.blank_junk_flag, b.junk_subtype, b.pass_no, b.reason,
       g.blank_page, g.junk_page
  FROM chart_list c
  JOIN page_list p ON p.chart_id = c.id
  LEFT JOIN v_page_blank_junk_final b ON b.page_id = p.id
  LEFT JOIN LATERAL (
        SELECT gt.blank_page, gt.junk_page FROM page_ground_truth gt
         WHERE gt.chart_name = c.chart_name
           AND (gt.source_page_id = p.page_name OR gt.page_number::text = split_part(p.page_name, '.', 1))
         ORDER BY (gt.source_page_id = p.page_name) DESC LIMIT 1) g ON TRUE
 WHERE c.chart_name = ANY(%s)
 ORDER BY c.chart_name, p.page_number NULLS LAST, p.page_name
"""


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    env = ROOT / "core-pipeline" / ".env"
    for line in env.read_text(encoding="utf-8").splitlines() if env.is_file() else ():
        if line.startswith("DATABASE_URL="):
            return line.split("=", 1)[1].strip().strip('"')
    sys.exit("DATABASE_URL is not set (environment or core-pipeline/.env)")


def _yes(value: object) -> bool:
    return str(value or "").strip().lower() in {"yes", "y", "true", "1", "t"}


def _verdict(flag: str | None, subtype: str | None) -> str:
    if not flag:
        return "not judged"
    if flag == "not_blank_junk":
        return "Main"
    if flag == "junk":
        return f"Junk / {subtype}" if subtype else "Junk"
    return flag.capitalize()


def _rule(reason: str | None) -> str:
    """The rule ID from the stored reason (the reason itself may quote page text: never printed)."""
    reason = reason or ""
    if reason.startswith("pass1_undone_signed"):
        return "U1"
    found = re.match(r"short_page:(S\d+)", reason)
    if found:
        return found.group(1)
    found = re.match(r"([A-Za-z]+\d*[a-z]?)\b", reason)
    return found.group(1) if found else ""


def _gt(blank: object, junk: object) -> str:
    if blank is None and junk is None:
        return ""
    return "Blank" if _yes(blank) else "Junk" if _yes(junk) else "Main"


def snapshot(out: Path, charts: list[str]) -> None:
    import psycopg

    with psycopg.connect(_database_url()) as conn:
        if not charts:
            charts = [r[0] for r in conn.execute("SELECT DISTINCT chart_name FROM page_ground_truth ORDER BY 1")]
        rows = conn.execute(QUERY, (charts,)).fetchall()
    with out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(FIELDS)
        for chart, page, flag, subtype, pass_no, reason, blank, junk in rows:
            writer.writerow([chart, page, _verdict(flag, subtype), _rule(reason), pass_no or "", _gt(blank, junk)])
    print(f"{len(rows)} pages of {len(charts)} charts -> {out}")


def _family(verdict: str) -> str:
    return "Junk" if verdict.startswith("Junk") else verdict


def diff(before: Path, after: Path) -> None:
    def load(path: Path) -> dict[tuple[str, str], dict[str, str]]:
        with path.open(newline="", encoding="utf-8") as handle:
            return {(r["chart_name"], r["page_name"]): r for r in csv.DictReader(handle)}

    old, new = load(before), load(after)
    changed: dict[str, list[str]] = defaultdict(list)
    better = worse = 0
    for key in sorted(new):
        a, b = old.get(key), new[key]
        if a is None or (a["verdict"], a["rule"]) == (b["verdict"], b["rule"]):
            continue
        if a["verdict"] == b["verdict"]:
            continue  # same verdict, another rule: not a change for the report
        gt = b["gt"]
        mark = ""
        if gt:
            was, now = _family(a["verdict"]) == gt, _family(b["verdict"]) == gt
            mark = " FIXED" if now and not was else " BROKE" if was and not now else ""
            better += mark == " FIXED"
            worse += mark == " BROKE"
        changed[b["rule"] or "-"].append(
            f"  {key[0]} {key[1]}: {a['verdict']} ({a['rule'] or '-'}) -> {b['verdict']} ({b['rule'] or '-'})"
            f"  GT {gt or 'none'}{mark}")
    total = sum(len(v) for v in changed.values())
    print(f"{total} pages changed verdict; against ground truth {better} fixed, {worse} broken")
    for rule in sorted(changed):
        print(f"\n{rule} ({len(changed[rule])})")
        print("\n".join(changed[rule]))


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "snapshot":
        snapshot(Path(sys.argv[2]), sys.argv[3:])
    elif len(sys.argv) == 4 and sys.argv[1] == "diff":
        diff(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        sys.exit(__doc__)
