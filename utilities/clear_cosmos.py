#!/usr/bin/env python3
"""One-time: empty the Cosmos DB containers (documents only; containers, partition keys and indexing stay).

Default: the pipeline's data -- ``charts``, ``pages``, ``runs``. Add the others explicitly:

    cd core-pipeline && source .venv/bin/activate          # Windows: .venv\\Scripts\\activate.bat
    python ../utilities/clear_cosmos.py                                   # count only (default)
    python ../utilities/clear_cosmos.py --yes                             # delete charts, pages, runs
    python ../utilities/clear_cosmos.py --yes --also manifest ground_truth metrics users   # everything
    python ../utilities/clear_cosmos.py --yes --container pages           # one container only

With ``--yes`` it asks for the database name (COSMOS_DATABASE) and deletes only when it is typed back exactly.
``--no-prompt`` skips that question (for a script; still needs --yes). Cannot be undone. Reads COSMOS_* from
core-pipeline/.env; item deletes work with data-plane access (no container delete rights needed).
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any

CORE = Path(__file__).resolve().parents[1] / "core-pipeline"
sys.path.insert(0, str(CORE))

try:
    from dotenv import load_dotenv

    load_dotenv(CORE / ".env", override=True)
except ImportError:
    pass

PIPELINE = ["charts", "pages", "runs"]
OTHERS = ["manifest", "ground_truth", "metrics", "users"]
PARTITION = {"charts": "chart_name", "pages": "chart_name", "runs": "chart_name", "manifest": "chart_name",
             "ground_truth": "chart_name", "users": "id", "metrics": "period"}


def database() -> Any:
    from azure.cosmos import CosmosClient

    from common.db.cosmos_store import cosmos_credential

    endpoint = (os.environ.get("COSMOS_ENDPOINT") or "").strip()
    if not endpoint:
        raise SystemExit("COSMOS_ENDPOINT is not set in core-pipeline/.env")
    return CosmosClient(endpoint, credential=cosmos_credential()).get_database_client(database_name())


def database_name() -> str:
    return (os.environ.get("COSMOS_DATABASE") or "imaging").strip()


def count(container: Any) -> int:
    return next(iter(container.query_items("SELECT VALUE COUNT(1) FROM c", enable_cross_partition_query=True)), 0)


def clear(container: Any, partition_field: str) -> int:
    from azure.core.exceptions import ResourceNotFoundError

    query = f"SELECT c.id, c.{partition_field} AS pk FROM c"
    removed, started = 0, time.time()
    for item in list(container.query_items(query, enable_cross_partition_query=True)):
        try:
            container.delete_item(item["id"], partition_key=item.get("pk"))
            removed += 1
        except ResourceNotFoundError:
            continue
        if removed % 500 == 0:
            print(f"    {removed} deleted ({time.time() - started:.0f} s)")
    return removed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--yes", action="store_true", help="delete (without it: count only)")
    ap.add_argument("--also", nargs="+", choices=OTHERS, default=[], help="also empty these containers")
    ap.add_argument("--container", nargs="+", choices=PIPELINE + OTHERS, help="only these containers")
    ap.add_argument("--no-prompt", action="store_true", help="do not ask for the database name (needs --yes)")
    args = ap.parse_args(argv)

    names = args.container or PIPELINE + [n for n in OTHERS if n in args.also]
    db = database()
    containers = {n: db.get_container_client(n) for n in names}
    counts = {n: count(c) for n, c in containers.items()}
    print(f"Cosmos database {database_name()}:")
    for n in names:
        print(f"  {n}: {counts[n]} document(s)")
    if not args.yes:
        print("Count only. Add --yes to delete them.")
        return 0
    if not args.no_prompt:
        typed = input(f"This deletes {sum(counts.values())} document(s) and cannot be undone. "
                      f"Type the database name ({database_name()}) to go on: ").strip()
        if typed != database_name():
            print("Not deleted.")
            return 1
    for n in names:
        print(f"  {n}: deleting {counts[n]} ...")
        print(f"  {n}: {clear(containers[n], PARTITION[n])} deleted, {count(containers[n])} left")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
