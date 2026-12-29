#!/usr/bin/env python3
"""TEMPORARY (2026-12-28, user): Cosmos read / write test, counts, clear, and the Postgres <-> Cosmos copies.
Delete this folder when done.

Standalone: copy this folder anywhere (vendor/ holds the copy code from core-pipeline common/db and
db-utilities, so the documents match what the pipeline writes), then

    python -m venv .venv && .venv\\Scripts\\activate      (bash: source .venv/bin/activate)
    pip install -r requirements.txt
    copy .env.example .env                               (bash: cp) and fill it in

    python cosmos.py whoami                       # the principal id Cosmos sees
    python cosmos.py check --read-only            # can you read every container?
    python cosmos.py check                        # read + write + delete a probe in every container
    python cosmos.py counts                       # documents per container
    python cosmos.py clear --all                  # what would be deleted (counts only)
    python cosmos.py clear --all --everything --yes
    python cosmos.py clear --chart-list charts.txt --yes
    python cosmos.py copy-to-cosmos [--dry-run]     # Postgres -> Cosmos, the charts in charts.txt (needs DATABASE_URL)
    python cosmos.py copy-to-postgres [--dry-run]   # Cosmos -> Postgres, the charts in charts.txt

Settings: .env next to this script (or --env FILE; the environment wins):
    COSMOS_ENDPOINT   https://<account>.documents.azure.com:443/
    COSMOS_DATABASE   imaging
    COSMOS_AUTH       entra (default: your `az login` user, managed identity left out)
                      | managed_identity (the VM's identity; COSMOS_CLIENT_ID for a user-assigned one)
                      | browser (a browser sign-in) | key (COSMOS_KEY)

clear removes every chart's documents from charts, pages, runs and the charts' cost / summary documents in
metrics; --everything also the manifest and ground_truth. Users, the id counter (_meta) and service documents
(_service) always stay. Containers are never deleted, only documents. Without --yes it only counts.
Writing or deleting needs the data-plane role "Cosmos DB Built-in Data Contributor" on the account.
"""
from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Container -> partition key field.
CONTAINERS = {"charts": "chart_name", "pages": "chart_name", "runs": "chart_name", "manifest": "chart_name",
              "ground_truth": "chart_name", "metrics": "period", "users": "id"}
DATA = ("charts", "pages", "runs")
REFERENCE = ("manifest", "ground_truth")
KEEP = ("_meta", "_service")
METRICS_PERIODS = ("cost", "summary")
SCOPE = "https://cosmos.azure.com/.default"

def _patient_cosmos() -> None:
    """2026-12-29 (user: 429 Too Many Requests in clear and copy): every Cosmos item call -- upsert, create,
    replace, patch, read, delete, batch -- waits as long as Cosmos asks (else 1 s, 2 s ... 30 s) when throttled
    and tries again, up to 60 times. Covers this script and the copy code in vendor/."""
    import functools
    import time

    try:
        from azure.cosmos import ContainerProxy
    except ImportError:
        return
    if getattr(ContainerProxy, "_patient", False):
        return

    def patient(method):
        @functools.wraps(method)
        def call(self, *args, **kwargs):
            for attempt in range(60):
                try:
                    return method(self, *args, **kwargs)
                except Exception as exc:  # noqa: BLE001
                    if getattr(exc, "status_code", None) != 429 or attempt == 59:
                        raise
                    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
                    wait_ms = float(headers.get("x-ms-retry-after-ms") or 0)
                    time.sleep(max(wait_ms / 1000.0, min(30.0, 1.0 + attempt)))
        return call

    for name in ("upsert_item", "create_item", "replace_item", "patch_item", "read_item", "delete_item",
                 "execute_item_batch"):
        if hasattr(ContainerProxy, name):
            setattr(ContainerProxy, name, patient(getattr(ContainerProxy, name)))
    ContainerProxy._patient = True


_patient_cosmos()

for _name in ("azure", "urllib3", "msal"):
    logging.getLogger(_name).setLevel(logging.WARNING)
logging.getLogger("azure.identity").setLevel(logging.ERROR)


def load_env(path: Path) -> None:
    """KEY=VALUE lines into the environment; a variable already set wins."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def setting(name: str, default: str = "") -> str:
    return (os.environ.get(name) or "").strip() or default


def credential():
    auth = setting("COSMOS_AUTH", "entra").lower()
    if auth == "key":
        key = setting("COSMOS_KEY")
        if not key:
            sys.exit("COSMOS_AUTH=key needs COSMOS_KEY")
        print("sign-in: account key")
        return key
    if auth in ("managed_identity", "mi", "msi"):
        from azure.identity import ManagedIdentityCredential

        cid = setting("COSMOS_CLIENT_ID") or setting("AZURE_CLIENT_ID")
        print(f"sign-in: managed identity ({'user-assigned' if cid else 'system-assigned'})")
        return ManagedIdentityCredential(client_id=cid) if cid else ManagedIdentityCredential()
    if auth in ("browser", "interactive", "entra_interactive"):
        from azure.identity import InteractiveBrowserCredential

        print("sign-in: browser")
        return InteractiveBrowserCredential()
    from azure.identity import DefaultAzureCredential

    print("sign-in: Entra ID, your az login user (managed identity left out)")
    return DefaultAzureCredential(exclude_managed_identity_credential=True,
                                  exclude_interactive_browser_credential=True)


def database():
    from azure.cosmos import CosmosClient

    endpoint = setting("COSMOS_ENDPOINT")
    if not endpoint:
        sys.exit("COSMOS_ENDPOINT is not set (.env)")
    name = setting("COSMOS_DATABASE", "imaging")
    print(f"database: {name}")
    # Throttled (429) requests are retried up to 100 times / 300 s (2026-12-29, user: "too many requests").
    return CosmosClient(endpoint, credential=credential(), retry_throttle_total=100, retry_throttle_backoff_max=300).get_database_client(name)


def whoami() -> int:
    cred = credential()
    if isinstance(cred, str):
        print("account key: no principal")
        return 0
    token = cred.get_token(SCOPE).token
    part = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    print(f"principal id (oid): {claims.get('oid')}")
    print(f"name: {claims.get('upn') or claims.get('unique_name') or claims.get('app_displayname') or '-'}")
    print(f"tenant: {claims.get('tid')}")
    return 0


def _short(exc: Exception) -> str:
    text = str(getattr(exc, "message", "") or exc).splitlines()[0]
    code = getattr(exc, "status_code", "")
    return f"{code} {text[:160]}".strip()


def check(read_only: bool) -> int:
    db = database()
    failed = 0
    for name in CONTAINERS:
        container = db.get_container_client(name)
        try:
            container.read()
            list(container.query_items("SELECT TOP 1 c.id FROM c", enable_cross_partition_query=True))
            if read_only:
                print(f"  {name:13s} read ok")
                continue
            field = CONTAINERS[name]
            value = "_probe-cosmos-tool" if field == "id" else "_probe"
            container.upsert_item({"id": "_probe-cosmos-tool", field: value, "type": "probe"})
            container.read_item("_probe-cosmos-tool", partition_key=value)
            container.delete_item("_probe-cosmos-tool", partition_key=value)
            print(f"  {name:13s} read / write / delete ok")
        except Exception as exc:  # noqa: BLE001 - report every container
            failed += 1
            print(f"  {name:13s} FAILED: {_short(exc)}")
    print("all containers passed" if not failed else f"{failed} container(s) failed")
    return 1 if failed else 0


def counts() -> int:
    db = database()
    for name in CONTAINERS:
        try:
            n = list(db.get_container_client(name).query_items(
                "SELECT VALUE COUNT(1) FROM c", enable_cross_partition_query=True))
            print(f"  {name:13s} {sum(n)}")
        except Exception as exc:  # noqa: BLE001
            print(f"  {name:13s} FAILED: {_short(exc)}")
    return 0


def read_names(path: str | None) -> list[str] | None:
    if not path:
        return None
    names: list[str] = []
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.split("#", 1)[0]
        names += [n.strip() for n in line.replace("\t", ",").split(",") if n.strip()]
    return list(dict.fromkeys(names))


def _items(container, charts):
    if charts is None:
        return list(container.query_items(
            "SELECT c.id, c.chart_name FROM c WHERE NOT ARRAY_CONTAINS(@keep, c.chart_name)",
            parameters=[{"name": "@keep", "value": list(KEEP)}], enable_cross_partition_query=True))
    out = []
    for name in charts:
        out += list(container.query_items("SELECT c.id, c.chart_name FROM c", partition_key=name))
    return out


def _metrics(container, charts):
    out = []
    for period in METRICS_PERIODS:
        for doc in container.query_items("SELECT c.id, c.chart_name FROM c", partition_key=period):
            if charts is None or doc.get("chart_name") in charts:
                out.append({**doc, "pk": period})
    return out


def clear(charts, everything: bool, yes: bool, no_prompt: bool, workers: int = 8) -> int:
    from azure.core.exceptions import ResourceNotFoundError

    db = database()
    plan = {n: _items(db.get_container_client(n), charts) for n in DATA + (REFERENCE if everything else ())}
    plan["metrics"] = _metrics(db.get_container_client("metrics"), charts)
    scope = "every chart" if charts is None else f"{len(charts)} chart(s)"
    print(f"{scope}: " + ", ".join(f"{k} {len(v)}" for k, v in plan.items()))
    if not yes:
        print("counts only: add --yes to delete")
        return 0
    name = setting("COSMOS_DATABASE", "imaging")
    if not no_prompt and input(f"Cannot be undone. Type the database name ({name}) to delete: ").strip() != name:
        print("not deleted")
        return 1
    from concurrent.futures import ThreadPoolExecutor, as_completed

    # 2026-12-28 (user: "delete so slow?"): deletes run in parallel (--workers, default 8); a throttled
    # delete (429) is retried by the SDK.
    for container_name, items in plan.items():
        container, n, failed = db.get_container_client(container_name), 0, 0

        def one(item, container=container):
            import time

            # A throttled delete (429) waits as long as Cosmos asks (else 1 s, 2 s ... 30 s) and tries again,
            # up to 60 times (2026-12-29, user).
            for attempt in range(60):
                try:
                    container.delete_item(item["id"], partition_key=item.get("pk", item["chart_name"]))
                    return True
                except ResourceNotFoundError:
                    return False
                except Exception as exc:  # noqa: BLE001
                    if getattr(exc, "status_code", None) != 429:
                        raise
                    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
                    wait_ms = float(headers.get("x-ms-retry-after-ms") or 0)
                    time.sleep(max(wait_ms / 1000.0, min(30.0, 1.0 + attempt)))
            raise RuntimeError(f"{item['id']}: still throttled after 60 tries")

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(one, item) for item in items]
            for done, future in enumerate(as_completed(futures), 1):
                try:
                    n += bool(future.result())
                except Exception as exc:  # noqa: BLE001 - keep going, report at the end
                    failed += 1
                    if failed <= 3:
                        print(f"  {container_name}: FAILED {_short(exc)}")
                if done % 1000 == 0:
                    print(f"  {container_name}: {done}/{len(items)}")
        print(f"  {container_name}: deleted {n}" + (f", {failed} failed (run again)" if failed else ""))
    return 0


def copy(job: str, rest: list[str]) -> int:
    """db-utilities' own copy (charts whole), with core-pipeline's Cosmos store code from vendor/."""
    vendor = HERE / "vendor"
    os.environ["CORE_PIPELINE_DIR"] = str(vendor)   # copy_to_cosmos finds common/db/cosmos_store.py there
    sys.path.insert(0, str(vendor))
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    for name in ("azure", "urllib3", "msal"):
        logging.getLogger(name).setLevel(logging.WARNING)
    logging.getLogger("azure.identity").setLevel(logging.ERROR)
    from importlib import import_module

    rest = list(rest)
    # 2026-12-28 (user): charts.txt next to this script is the default list; a relative --chart-list is read
    # from this folder when it is not in the current one.
    if "--chart-list" in rest:
        at = rest.index("--chart-list") + 1
        if at < len(rest):
            rest[at] = str(_here_file(rest[at]))
    elif not set(rest) & {"--chart", "--all", "--changed-since", "--since-last", "-h", "--help"}:
        rest += ["--chart-list", str(HERE / "charts.txt")]
        print(f"charts: {HERE / 'charts.txt'}")
    return int(import_module("dbutil." + job.replace("-", "_")).main(rest) or 0)


def _here_file(name: str) -> Path:
    path = Path(name)
    return path if path.is_file() or path.is_absolute() else HERE / name


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--env", default=str(HERE / ".env"), help="settings file (default .env next to this script)")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("whoami", help="the principal id you sign in as")
    c = sub.add_parser("check", help="read / write / delete a probe in every container")
    c.add_argument("--read-only", action="store_true")
    sub.add_parser("counts", help="documents per container")
    cl = sub.add_parser("clear", help="delete chart documents (counts only without --yes)")
    which = cl.add_mutually_exclusive_group()
    which.add_argument("--all", action="store_true", help="every chart")
    which.add_argument("--chart-list", default="charts.txt",
                       help="a .txt file, one chart name per line (default charts.txt next to this script)")
    cl.add_argument("--everything", action="store_true", help="also manifest and ground_truth")
    cl.add_argument("--yes", action="store_true", help="delete")
    cl.add_argument("--no-prompt", action="store_true", help="do not ask for the database name")
    cl.add_argument("--workers", type=int, default=8, help="deletes in parallel (default 8; lower it if Cosmos throttles)")
    for job in ("copy-to-cosmos", "copy-to-postgres"):
        sub.add_parser(job, add_help=False,
                       help=f"{job}: every option after it is passed on (--chart-list, --all, --dry-run, --deployment)")
    args, extra = ap.parse_known_args(argv)
    load_env(Path(args.env))
    if args.command in ("copy-to-cosmos", "copy-to-postgres"):
        return copy(args.command, extra)
    if extra:
        ap.error("unrecognized arguments: " + " ".join(extra))
    if args.command == "whoami":
        return whoami()
    if args.command == "check":
        return check(args.read_only)
    if args.command == "counts":
        return counts()
    charts = None if args.all else read_names(str(_here_file(args.chart_list)))
    if charts == []:
        sys.exit("no chart names in the list")
    return clear(charts, args.everything, args.yes, args.no_prompt, args.workers)


if __name__ == "__main__":
    sys.exit(main())
