"""Card detection report (2026-12-01, user, card steps 1-5): what the card rule saw on every page with a
card word, against ground truth. Read-only; chart / page numbers, group names and gate codes only --
never page text.

    # on the VM, from the repo root, after the reviewed charts ran (staging/blank_junk.json is on disk
    # for 7 days after a run):
    core-pipeline/.venv/bin/python utilities/card_report.py                 # every chart with ground truth
    core-pipeline/.venv/bin/python utilities/card_report.py 56173444_48217940 # some charts
    core-pipeline/.venv/bin/python utilities/card_report.py --page 56173444_48217940:10
    core-pipeline/.venv/bin/python utilities/card_report.py --export cards.csv  # for fitting card step 4

``--export``: one row per page with a card word, or that is a true card, with every clue as a number or a
0 / 1 flag (groups, card-specific kinds, card word, name, barcode, stamp, gates, words, text area, shape,
the strong card on the page before / after) and the true-card flag. No text.

A page is a TRUE card when its ground-truth Blank / Junk label, Page Type or Subtype mentions a card, an
ID, a licence or an insurance card (the label counts printed first let you check that). The pipeline
called it a card when its final blank / junk decision is Cards.
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core-pipeline"))

CARD_TRUTH = re.compile(r"\bcards?\b|\bid\b|identification|licen[cs]e|insurance\s*card|medicare\s*card", re.I)


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    env = ROOT / "core-pipeline" / ".env"
    for line in env.read_text(encoding="utf-8").splitlines() if env.is_file() else ():
        if line.startswith("DATABASE_URL="):
            return line.split("=", 1)[1].strip().strip('"')
    sys.exit("DATABASE_URL is not set (environment or core-pipeline/.env)")


def ground_truth(charts: list[str]) -> tuple[dict[tuple[str, int], dict], list[str]]:
    import psycopg

    with psycopg.connect(_database_url()) as conn:
        if not charts:
            charts = [r[0] for r in conn.execute("SELECT DISTINCT chart_name FROM page_ground_truth ORDER BY 1")]
        rows = conn.execute(
            "SELECT chart_name, page_number, junk_page, page_type, page_subtype FROM page_ground_truth"
            " WHERE chart_name = ANY(%s)", (charts,)).fetchall()
    return {(r[0], int(r[1])): {"junk": r[2] or "", "type": r[3] or "", "subtype": r[4] or ""} for r in rows}, charts


def staging_pages(chart: str) -> dict[int, dict]:
    from common.config import staging_dir

    path = staging_dir(chart) / "blank_junk.json"
    try:
        pages = json.loads(path.read_text(encoding="utf-8")).get("pages") or {}
    except (OSError, ValueError):
        return {}
    out = {}
    for name, page in pages.items():
        number = page.get("page_number")
        if number is None:
            continue
        entry = page.get("pass_2") if isinstance(page.get("pass_2"), dict) else {}
        out[int(number)] = {
            "name": name,
            "decision": (page.get("final") or {}).get("decision") or "",
            "profile": (entry.get("notes") or {}).get("card_profile") or {},
        }
    return out


def is_true_card(gt: dict) -> bool:
    return any(CARD_TRUTH.search(gt.get(k) or "") for k in ("junk", "type", "subtype"))


EXPORT_FLAGS = {
    "group": ("member id", "group number", "payer id", "pharmacy codes", "payer name", "plan words", "card back",
              "stamp", "card-specific: copay table", "card-specific: medicare number"),
    "specific": ("copay table", "medicare number", "rx bin", "rx pcn / grp", "member id format", "plan type",
                 "payer name (puerto rico)"),
    "gate": ("under_2_groups", "no_card_word", "no_name", "too_long", "text_area", "form_words", "letter_words"),
}


def export_row(chart: str, number: int, page: dict, true: bool, neighbours: tuple[dict, dict]) -> dict:
    """One page's clues for fitting (numbers and 0 / 1 only)."""
    prof = page["profile"] or {}
    groups, spec, gates = set(prof.get("groups") or []), set(prof.get("specific") or []), set(prof.get("gates") or [])
    img = prof.get("shape_image") or {}
    txt = prof.get("shape_text") or {}
    items = img.get("items") or [{}]
    row = {
        "chart": chart, "page": number, "true_card": int(true), "called_card": int(page["decision"] == "Cards"),
        "document_type": prof.get("document_type", ""), "rule_runs": int(bool(prof.get("rule_runs", False))),
        "n_groups": prof.get("n_groups", 0), "strong": int(bool(prof.get("strong"))),
        "card_word": int(bool(prof.get("card_word"))), "name": int(bool(prof.get("name"))),
        "barcode": int(bool(prof.get("barcode"))), "stamp": int(bool(prof.get("stamp"))),
        "back_lines": prof.get("back_lines", 0), "words": prof.get("words", ""),
        "text_area_pct": prof.get("text_area_pct", ""),
        "shape_image": img.get("shapes", ""), "shape_aspect": items[0].get("aspect", ""),
        "shape_area_pct": items[0].get("area_pct", ""), "shape_contrast": items[0].get("contrast", ""),
        "shape_text_blocks": txt.get("blocks", ""), "shape_text_card_blocks": txt.get("card_blocks", ""),
        "shape_text_card_like": int(bool(txt.get("card_like"))) if txt else "",
        "prev_strong": int(bool((neighbours[0] or {}).get("strong"))),
        "next_strong": int(bool((neighbours[1] or {}).get("strong"))),
    }
    for kind, names in EXPORT_FLAGS.items():
        have = {"group": groups, "specific": spec, "gate": gates}[kind]
        for name in names:
            row[f"{kind}: {name}"] = int(name in have)
    return row


def main(argv: list[str]) -> int:
    only_page = None
    export = None
    if "--export" in argv:
        at = argv.index("--export")
        export = Path(argv[at + 1])
        argv = argv[:at] + argv[at + 2:]
    exported: list[dict] = []
    if "--page" in argv:
        at = argv.index("--page")
        only_page = argv[at + 1]
        argv = argv[:at] + argv[at + 2:]
    gt, charts = ground_truth(argv)
    labels = Counter(v["junk"].strip() for v in gt.values())
    print("Ground-truth Blank / Junk labels (value: pages):", dict(labels.most_common(15)))

    tally = Counter()
    gates = {True: Counter(), False: Counter()}
    groups = {True: Counter(), False: Counter()}
    missed, false_cards, no_staging = [], [], []

    for chart in charts:
        pages = staging_pages(chart)
        if not pages:
            no_staging.append(chart)
            continue
        for number, page in sorted(pages.items()):
            truth = gt.get((chart, number))
            if truth is None:
                continue
            true = is_true_card(truth)
            called = page["decision"] == "Cards"
            prof = page["profile"]
            if export is not None and (prof or true):
                neighbours = ((pages.get(number - 1) or {}).get("profile") or {},
                              (pages.get(number + 1) or {}).get("profile") or {})
                exported.append(export_row(chart, number, page, true, neighbours))
            if only_page and only_page != f"{chart}:{number}":
                continue
            if only_page:
                print(json.dumps({"chart": chart, "page": number, "true_card": true, "decision": page["decision"],
                                  "card_profile": prof}, indent=1))
            tally[("true" if true else "not") + ("_found" if called else "_missed" if true else "_ok")] += 1
            if called and not true:
                tally["false_card"] += 1
                false_cards.append((chart, number, truth["type"] or truth["junk"] or "-"))
            if prof:
                for g in prof.get("gates") or ["passed"]:
                    gates[true][g] += 1
                if not prof.get("rule_runs", True):
                    gates[true]["rule_not_run (page type / short page)"] += 1
                for g in prof.get("groups") or []:
                    groups[true][g] += 1
                # Card step 3: the shape measures, as clues.
                shape_img = prof.get("shape_image") or {}
                shape_txt = prof.get("shape_text") or {}
                if shape_img.get("shapes"):
                    groups[true][f"shape: image {min(2, shape_img['shapes'])}"] += 1
                if shape_txt.get("card_like"):
                    groups[true]["shape: text blocks"] += 1
                for code in prof.get("specific") or []:
                    groups[true][f"specific: {code}"] += 1
            if true and not called:
                missed.append((chart, number, prof.get("document_type", "?"),
                               ",".join(prof.get("gates") or []) or ("no card words" if not prof else "passed"),
                               prof.get("n_groups", 0)))
    print("\nPages:", dict(tally))
    found, miss = tally["true_found"], tally["true_missed"]
    print(f"True cards found {found} / {found + miss}; false cards {tally['false_card']}")
    for true in (True, False):
        print(f"\nGates on {'TRUE cards' if true else 'non-cards with a card word'}:", dict(gates[true].most_common()))
        print("  clues seen (groups, card-specific kinds, shape):", dict(groups[true].most_common()))
    print("\nMissed true cards (chart, page, page type, gates, groups):")
    for row in missed:
        print("  ", *row)
    print("\nFalse cards (chart, page, ground-truth page type):")
    for row in false_cards:
        print("  ", *row)
    if export is not None:
        import csv

        if exported:
            with export.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(exported[0]))
                writer.writeheader()
                writer.writerows(exported)
        print(f"\nExported {len(exported)} page(s) -> {export}")
    if no_staging:
        print(f"\nNo staging/blank_junk.json for {len(no_staging)} chart(s) (re-run them; staging is kept 7 days):",
              ", ".join(no_staging[:20]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
