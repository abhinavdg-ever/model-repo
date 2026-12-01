"""Card detection report (2026-12-01, user, card steps 1-5): what the card rule saw on every page with a
card word, against ground truth. Read-only; chart / page numbers, group names and gate codes only --
never page text.

    # on the VM, from the repo root, after the reviewed charts ran (staging/blank_junk.json is on disk
    # for 7 days after a run):
    core-pipeline/.venv/bin/python utilities/card_report.py                 # every chart with ground truth
    core-pipeline/.venv/bin/python utilities/card_report.py 56173444_48217940 # some charts
    core-pipeline/.venv/bin/python utilities/card_report.py --page 56173444_48217940:10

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
            # card_logic = shadow (2026-12-01): v2's own call; None when v2 saw no card word.
            "v2": (entry.get("notes") or {}).get("card_v2"),
        }
    return out


def is_true_card(gt: dict) -> bool:
    return any(CARD_TRUTH.search(gt.get(k) or "") for k in ("junk", "type", "subtype"))


def main(argv: list[str]) -> int:
    only_page = None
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
    differ = []
    v2_tally = Counter()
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
            v2_called = bool(page["v2"]["is_card"]) if page["v2"] else called
            v2_tally[("true" if true else "not") + ("_found" if v2_called else "_missed" if true else "_ok")] += 1
            if v2_called and not true:
                v2_tally["false_card"] += 1
            if v2_called != called:
                differ.append((chart, number, "v1 card" if called else "v1 no", "v2 card" if v2_called else "v2 no",
                               "GT card" if true else f"GT {truth['type'] or truth['junk'] or '-'}",
                               ",".join((page["v2"] or {}).get("groups") or [])))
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
    vf, vm = v2_tally["true_found"], v2_tally["true_missed"]
    print(f"v2 (card_logic shadow): true cards found {vf} / {vf + vm}; false cards {v2_tally['false_card']}")
    print("\nPages where v1 and v2 differ (chart, page, v1, v2, ground truth, v2 groups):")
    for row in differ:
        print("  ", *row)
    print("\nMissed true cards (chart, page, page type, gates, groups):")
    for row in missed:
        print("  ", *row)
    print("\nFalse cards (chart, page, ground-truth page type):")
    for row in false_cards:
        print("  ", *row)
    if no_staging:
        print(f"\nNo staging/blank_junk.json for {len(no_staging)} chart(s) (re-run them; staging is kept 7 days):",
              ", ".join(no_staging[:20]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
