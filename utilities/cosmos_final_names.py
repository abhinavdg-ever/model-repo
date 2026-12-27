#!/usr/bin/env python3
"""Check (and fix) field names in Cosmos page documents: ``imaging_final`` and ``imaging_final_llm`` must use the
same names -- the Cosmos names in core-pipeline/common/db/cosmos_store.py FINAL_TO_COSMOS (e.g. ``quality``, not
``quality_tag``; ``codeable``, not ``codability``).

Documents written before that rename still carry the old (Postgres) names; readers accept both, but the data is
mixed. This reports, per field, every key and how many pages carry it, the old names still in use, and keys found
in only one of the two; ``--fix`` renames the old keys in place (an old key next to its new one: the new one wins).

    cd core-pipeline && source .venv/bin/activate
    python ../utilities/cosmos_final_names.py                         # report, every chart
    python ../utilities/cosmos_final_names.py --chart-list charts.txt # report, these charts
    python ../utilities/cosmos_final_names.py --fix                   # rename old keys in place

Expected difference, not an error: ``member_match`` and ``llm_detail`` exist only in imaging_final_llm.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CORE = HERE.parent / "core-pipeline"
sys.path.insert(0, str(CORE))
sys.path.insert(0, str(HERE))

try:
    from dotenv import load_dotenv

    load_dotenv(CORE / ".env", override=True)
except ImportError:
    pass

FIELDS = ("imaging_final", "imaging_final_llm")
ONLY_LLM = {"member_match", "llm_detail"}


def renamed(row: dict[str, Any], old_to_new: dict[str, str]) -> dict[str, Any]:
    """Old keys -> new; when both are present the new key's value is kept."""
    out = {k: v for k, v in row.items() if k not in old_to_new}
    for old, new in old_to_new.items():
        if old in row and new not in out:
            out[new] = row[old]
    return out


def main(argv: list[str] | None = None) -> int:
    from migrate_postgres_to_cosmos import read_chart_list

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--chart-list", metavar="FILE", help="only the charts in this .txt")
    ap.add_argument("--fix", action="store_true", help="rename the old keys in place")
    args = ap.parse_args(argv)

    from common.db.cosmos_store import FINAL_TO_COSMOS, _containers

    pages = _containers()["pages"]
    names = read_chart_list(args.chart_list) if args.chart_list else None
    keys = {f: Counter() for f in FIELDS}
    docs_with_old = fixed = scanned = 0
    query = "SELECT c.id, c.chart_name FROM c WHERE IS_DEFINED(c.imaging_final) OR IS_DEFINED(c.imaging_final_llm)"
    if names:
        refs = [r for n in names for r in pages.query_items(query, partition_key=n)]
    else:
        refs = list(pages.query_items(query, enable_cross_partition_query=True))
    for ref in refs:
        doc = pages.read_item(ref["id"], partition_key=ref["chart_name"])
        scanned += 1
        changed = False
        for f in FIELDS:
            row = doc.get(f)
            if not isinstance(row, dict):
                continue
            keys[f].update(row.keys())
            if any(old in row for old in FINAL_TO_COSMOS):
                changed = True
                if args.fix:
                    doc[f] = renamed(row, FINAL_TO_COSMOS)
        if changed:
            docs_with_old += 1
            if args.fix:
                pages.replace_item(doc["id"], doc)
                fixed += 1

    print(f"{scanned} page document(s) with a Final")
    for f in FIELDS:
        print(f"\n{f}: {len(keys[f])} key(s)")
        for k, n in sorted(keys[f].items()):
            flag = "  <- old name, should be " + FINAL_TO_COSMOS[k] if k in FINAL_TO_COSMOS else ""
            print(f"  {k:34} {n:>7}{flag}")
    a, b = set(keys["imaging_final"]), set(keys["imaging_final_llm"])
    only_final = sorted(a - b)
    only_llm = sorted(b - a - ONLY_LLM)
    print(f"\nonly in imaging_final: {only_final or 'none'}")
    print(f"only in imaging_final_llm (besides {', '.join(sorted(ONLY_LLM))}): {only_llm or 'none'}")
    print(f"documents with old names: {docs_with_old}" + (f", fixed: {fixed}" if args.fix else " (run with --fix)"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
