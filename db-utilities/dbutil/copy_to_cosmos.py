#!/usr/bin/env python3
"""Copy the Postgres history into Cosmos DB (platform plan phase 7), with count checks.

For each chart it reads every result table from Postgres, places the rows exactly where
core-pipeline's CosmosStore keeps them, and writes the same documents CosmosStore writes
(chart doc, one doc per page, jobs, manifest), with the Postgres ids. Ground truth goes in
db-utilities' document shape. A chart is then read back from Cosmos and its counts compared
with Postgres; a mismatch is reported and the run exits 1.

    cd db-utilities          # with core-pipeline's venv (it has the Cosmos store code):
    ../core-pipeline/.venv/bin/python -m dbutil copy-to-cosmos --dry-run --all        # counts only
    ../core-pipeline/.venv/bin/python -m dbutil copy-to-cosmos --chart 52743839_44976074
    ../core-pipeline/.venv/bin/python -m dbutil copy-to-cosmos --all                  # every chart
    ../core-pipeline/.venv/bin/python -m dbutil copy-to-cosmos --all --skip-existing  # resume
    ../core-pipeline/.venv/bin/python -m dbutil copy-to-cosmos --changed-since 2026-11-10  # incremental
    ../core-pipeline/.venv/bin/python -m dbutil copy-to-cosmos --since-last           # since the last sync
    ../core-pipeline/.venv/bin/python -m dbutil copy-to-cosmos --chart-list charts.txt  # only these charts
    ../core-pipeline/.venv/bin/python -m dbutil copy-to-cosmos --manifest --users   # every manifest row + every user
    ../core-pipeline/.venv/bin/python -m dbutil copy-to-cosmos --ground-truth       # every chart's ground truth only

What to copy (2027-01-02, user): --results (chart, pages, every result, runs / jobs, usage, cost), --manifest,
--ground-truth (page labels, member decision, encounters, reviewed mark, allocation), --users, --deletions; combine
any. None given = results + manifest + ground truth + deletions. Users are copied only with --users.

Chart list (2026-11-15, user, optional): --chart-list FILE, a .txt with one chart name per line
(blank lines and # comments ignored; commas / tabs also separate names). Alone it copies just
those charts (and their manifest / ground truth, even with no pipeline run); with --chart it adds
to them; with --all / --changed-since / --since-last it narrows them to the listed charts. A
narrowed run does not move the --since-last mark (the other charts were not synced).

Incremental (2026-11-14, user): --changed-since / --since-last copy only the charts with a
newer updated_at in Postgres (chart, pages, any result table, member summary, jobs, page
ground truth or its entries, manifest), plus every chart in the live mirror's failed list
(cosmos_mirror_failed.tsv in the log folder: DB_BACKEND=both copies that failed). Users are
copied (with --users) when a user or a sign-in changed. --since-last remembers when the last successful sync
started (db-utilities/output/cosmos_sync_state.json); a sync with a count mismatch does not move
it, and synced charts leave the failed list. A changed chart is replaced in Cosmos whole.

Reads DATABASE_URL and COSMOS_* from db-utilities/.env (else core-pipeline/.env). Upsert (2026-11-14, user): every
document is upserted, then a chart's documents that Postgres no longer has are removed, so
re-running is always safe and a chart never disappears from Cosmos mid-copy. Besides charts,
pages, jobs, manifest and page ground truth it copies run_usage (runs, type usage), the
chart-level review tables (chart_review + entries, chart_ground_truth, encounter_review: the
ground_truth container's "chart" doc) and chart_deletion (runs, partition "_service"). Users go to the `users` container in review-ui's shape (store/cosmos/review.py),
with the last 50 sign-ins from user_login.

Deployment versions (2026-12-27, user; Cosmos only): the copy stamps --deployment VERSION, else the version the chart
already has in Cosmos, else DEPLOYMENT_VERSION (default 1.0). Copying under a new version keeps the chart's current
Cosmos output as chart@<old> / page-<id>@<old>, as a pipeline run does; kept older versions are never pruned.
"""
from __future__ import annotations

import argparse
import os
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

DBUTIL = Path(__file__).resolve().parents[1]
# The copy writes exactly the documents core-pipeline's CosmosStore writes, so it uses that code:
# the monorepo's core-pipeline next to db-utilities, or CORE_PIPELINE_DIR.
CORE = Path(os.environ.get("CORE_PIPELINE_DIR") or DBUTIL.parent / "core-pipeline").resolve()
if not (CORE / "common" / "db" / "cosmos_store.py").is_file():
    raise SystemExit(f"core-pipeline not found at {CORE}: run from the monorepo or set CORE_PIPELINE_DIR")
sys.path.insert(0, str(CORE))

try:
    from dotenv import load_dotenv

    load_dotenv(DBUTIL / ".env", override=True)    # db-utilities/.env first
    load_dotenv(CORE / ".env", override=False)     # anything it lacks from core-pipeline/.env
except ImportError:
    pass

# Postgres table -> (MemoryStore attribute, key builder). Keys match MemoryStore's tables.
PAGE_TABLES: dict[str, tuple[str, Any]] = {
    "ocr_quality_results": ("quality", lambda r: r["page_id"]),
    "ocr_results": ("ocr", lambda r: (r["page_id"], r["ocr_type"])),
    "blank_junk_classification": ("blank_junk", lambda r: (r["page_id"], int(r["pass_no"]))),
    "page_stage_status": ("page_stages", lambda r: (r["page_id"], r["stage_name"], int(r["pass_no"]))),
    "dos_extraction_results": ("dos", lambda r: r["page_id"]),
    "page_classification": ("page_classifications", lambda r: r["page_id"]),
    "encounter_type_results": ("encounters", lambda r: r["page_id"]),
    "page_sequencing_results": ("sequencing", lambda r: r["page_id"]),
    "page_continuity_results": ("continuity", lambda r: r["page_id"]),
    "additional_page_details": ("additional_details", lambda r: r["page_id"]),
    "imaging_final": ("imaging_final", lambda r: r["page_id"]),
    "imaging_final_llm": ("imaging_final_llm", lambda r: r["page_id"]),
    "provider_signature_results": ("provider_signatures", lambda r: r["page_id"]),
    "member_extraction_results": ("member_extractions", lambda r: r["page_id"]),
}


def plain(value: Any) -> Any:
    """Decimal -> float (CosmosStore keeps floats); everything else as psycopg returns it."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


def rows(conn: Any, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    return [{k: plain(v) for k, v in r.items()} for r in conn.execute(sql, params).fetchall()]


def postgres_counts(conn: Any, chart_id: int) -> dict[str, int]:
    out = {"pages": conn.execute("SELECT count(*) AS n FROM page_list WHERE chart_id = %s", (chart_id,)).fetchone()["n"]}
    for table in PAGE_TABLES:
        out[table] = conn.execute(f"SELECT count(*) AS n FROM {table} WHERE chart_id = %s", (chart_id,)).fetchone()["n"]
    return out


def cosmos_counts(store: Any, chart_name: str) -> dict[str, int]:
    """Counts read back from Cosmos through a fresh CosmosStore (what a new process would see)."""
    from common.db.cosmos_store import CosmosStore

    fresh = CosmosStore(store._c)
    fresh.load_chart(chart_name)
    cid = fresh.charts_by_name.get(chart_name)
    if cid is None:
        return {"pages": 0}
    pages = set(fresh.pages_by_chart.get(cid, []))
    out = {"pages": len(pages)}
    for table, (attr, _) in PAGE_TABLES.items():
        table_rows = getattr(fresh, attr)
        out[table] = sum(1 for key in table_rows if (key[0] if isinstance(key, tuple) else key) in pages)
    return out


def migrate_chart(conn: Any, store: Any, chart: dict[str, Any], *, dry_run: bool) -> tuple[bool, dict, dict]:
    from common.db.cosmos_store import MirrorStore

    chart_id, name = int(chart["id"]), chart["chart_name"]
    expected = postgres_counts(conn, chart_id)
    if dry_run:
        return True, expected, {}
    # Upsert (2026-11-14, user): every document is upserted first, then the chart's documents
    # Postgres no longer has (pages gone, jobs or usage rows with other ids, e.g. from a run with
    # DB_BACKEND=cosmos) are removed. The chart is never missing from Cosmos while it is copied.
    mirror = MirrorStore(store._c)
    _deployment_for(mirror, store, name)
    mirror._adopt_chart(plain(dict(chart)))
    mirror._adopt_pages(rows(conn, "SELECT * FROM page_list WHERE chart_id = %s ORDER BY id", (chart_id,)))
    for table, (attr, key) in PAGE_TABLES.items():
        target = getattr(mirror, attr)
        for r in rows(conn, f"SELECT * FROM {table} WHERE chart_id = %s", (chart_id,)):
            target[key(r)] = r
    summary = conn.execute("SELECT * FROM member_verification_summary WHERE chart_id = %s", (chart_id,)).fetchone()
    if summary:
        mirror.member_summaries[chart_id] = plain(dict(summary))
    mirror.flush_chart(name)
    keep_pages = {f"page-{int(pid)}" for pid in mirror.pages_by_chart.get(chart_id, [])}
    keep_runs: set[str] = set()
    for job in rows(conn, "SELECT * FROM pipeline_jobs WHERE chart_id = %s", (chart_id,)):
        mirror.jobs[int(job["id"])] = job
        mirror._flush_job(int(job["id"]))
        keep_runs.add(f"job-{int(job['id'])}")
    keep_runs |= migrate_usage(conn, store, chart_id, name)
    prune(store._c["charts"], name, {"chart"})
    prune(store._c["pages"], name, keep_pages)
    prune(store._c["runs"], name, keep_runs)
    got = cosmos_counts(store, name)
    return got == expected, expected, got


_TABLES: Optional[set[str]] = None


def has_table(conn: Any, table: str) -> bool:
    """Whether the database has this table (review-ui creates its review tables on first use,
    so an older database may lack chart_ground_truth, encounter_review, chart_review ...)."""
    global _TABLES
    if _TABLES is None:
        _TABLES = {r["table_name"] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()").fetchall()}
    return table in _TABLES


DEPLOYMENT: Optional[str] = None   # --deployment; None = the chart's own version in Cosmos, else DEPLOYMENT_VERSION


def _deployment_for(mirror: Any, store: Any, name: str) -> None:
    """The version this copy stamps (2026-12-27, user): --deployment, else the version the chart already has in
    Cosmos, else DEPLOYMENT_VERSION (default 1.0). A version other than the chart's current one keeps the current
    output as chart@<old> / page-<id>@<old> first, as a pipeline run does (common/db/deployment.py)."""
    from common.db import deployment

    try:
        doc = store._c["charts"].read_item("chart", partition_key=name)
    except Exception as exc:  # noqa: BLE001
        if getattr(exc, "status_code", None) != 404:
            raise
        doc = None
    version = DEPLOYMENT or (deployment.of(doc) if doc else deployment.current())
    os.environ["DEPLOYMENT_VERSION"] = version
    if doc is not None:
        mirror._versions[name] = (deployment.of(doc), deployment.available(doc))


def prune(container: Any, partition: str, keep: set[str]) -> int:
    """Delete the documents in one partition whose ids are not in ``keep`` (after the upserts). Kept older
    deployments (ids with "@", 2026-12-27) always stay."""
    gone = 0
    for doc in list(container.query_items("SELECT c.id FROM c", partition_key=partition)):
        if doc["id"] not in keep and "@" not in doc["id"]:
            try:
                container.delete_item(doc["id"], partition_key=partition)
                gone += 1
            except Exception as exc:  # noqa: BLE001
                if getattr(exc, "status_code", None) != 404:
                    raise
    return gone


def migrate_usage(conn: Any, store: Any, chart_id: int, name: str) -> set[str]:
    """run_usage rows of one chart -> runs {id: "usage-pg-<id>", type: "usage", usage}. Returns the ids."""
    from common.db.cosmos_store import _json

    ids: set[str] = set()
    if not has_table(conn, "run_usage"):
        return ids
    usage = rows(conn, "SELECT * FROM run_usage WHERE chart_id = %s OR chart_name = %s", (chart_id, name))
    for u in usage:
        doc_id = f"usage-pg-{int(u['id'])}"
        store._c["runs"].upsert_item(_json({"id": doc_id, "chart_name": name, "type": "usage", "usage": u}))
        ids.add(doc_id)
    return ids


def chart_review_doc(conn: Any, name: str) -> Optional[dict[str, Any]]:
    """The ground_truth container's chart doc (review-ui store/cosmos/review.py) from Postgres:
    chart_review (Reviewed mark), chart_ground_truth (member decision), encounter_review rows,
    review_entries (chart_review_entry). None when the chart has none of them."""
    def many(table: str, sql: str) -> list[dict[str, Any]]:
        return rows(conn, sql, (name,)) if has_table(conn, table) else []

    def one(table: str, sql: str) -> Optional[dict[str, Any]]:
        found = many(table, sql)
        return found[0] if found else None

    review = one("chart_review", "SELECT user_id, created_at, updated_at FROM chart_review WHERE chart_name = %s")
    member = one("chart_ground_truth", "SELECT member_decision, member_decision_reason, user_id, created_at, "
                 "updated_at FROM chart_ground_truth WHERE chart_name = %s")
    encounters = many("encounter_review", "SELECT seq, start_page, end_page, page_type, encounter_type, dos_from, "
                      "dos_to, user_id, created_at, updated_at FROM encounter_review WHERE chart_name = %s ORDER BY seq")
    entries = many("chart_review_entry", "SELECT action, fields, user_id, created_at FROM chart_review_entry "
                   "WHERE chart_name = %s ORDER BY id")
    # 2027-01-01: who the chart is allocated to (History's Allocation).
    allocation = one("chart_allocation", "SELECT user_id, seq, created_at, updated_at FROM chart_allocation "
                     "WHERE chart_name = %s")
    if not (review or member or encounters or entries or allocation):
        return None
    return {"id": "chart", "chart_name": name, "chart_review": review, "chart_ground_truth": member,
            "encounter_review": encounters, "review_entries": entries, "allocation": allocation}


def migrate_deletions(conn: Any, *, dry_run: bool, since: Any = None) -> int:
    """chart_deletion rows -> runs (partition "_service") {id: "deletion-pg-<id>", type: "chart_deletion"}."""
    from common.db.cosmos_store import SERVICE, _json

    sql, params = "SELECT * FROM chart_deletion", ()
    if since is not None:
        sql, params = sql + " WHERE updated_at > %s", (since,)
    if not has_table(conn, "chart_deletion"):
        return 0
    deletions = rows(conn, sql + " ORDER BY id", params)
    if not dry_run:
        container = _container("runs")
        for d in deletions:
            container.upsert_item(_json({"id": f"deletion-pg-{int(d['id'])}", "chart_name": SERVICE,
                                         "type": "chart_deletion", "deletion": d}))
    return len(deletions)


def raise_id_counter(conn: Any, store: Any) -> int:
    """Move the Cosmos id counter past every Postgres id, so ids Cosmos hands out later never
    collide with the copied history. Returns the counter's next id."""
    from common.db import cosmos_store

    highest = max(
        conn.execute(f"SELECT COALESCE(max(id), 0) AS n FROM {table}").fetchone()["n"]
        for table in ("chart_list", "page_list", "pipeline_jobs", "manifest_member_list")
    )
    charts = store._c["charts"]
    store._take_ids(0)                      # creates the counter document when missing
    for _ in range(20):
        doc = charts.read_item("counters", partition_key=cosmos_store.META)
        if int(doc["next_id"]) > highest:
            return int(doc["next_id"])
        doc["next_id"] = int(highest) + 1
        try:
            charts.replace_item("counters", doc, etag=doc.get("_etag"), match_condition=cosmos_store._IF_MATCH)
            return int(doc["next_id"])
        except Exception as exc:  # noqa: BLE001
            if getattr(exc, "status_code", None) != 412:
                raise
    raise RuntimeError("could not raise the Cosmos id counter")


class Progress:
    """2027-01-01 (user: "Any code migration should stream progress"): '<label>: n/total (x%), ~m:ss left',
    printed as it goes (about every 5% and at least every 10 s), flushed so a pipe or docker log shows it live."""

    def __init__(self, label: str, total: int) -> None:
        import time

        self.label, self.total, self.done = label, total, 0
        self.start = self.last = time.monotonic()
        self.step = max(1, total // 20)
        if total:
            print(f"{label}: 0/{total}", flush=True)

    def tick(self, n: int = 1) -> None:
        import time

        self.done += n
        now = time.monotonic()
        if self.done < self.total and self.done % self.step and now - self.last < 10:
            return
        self.last = now
        rate = self.done / max(now - self.start, 1e-6)
        left = (self.total - self.done) / rate if rate else 0
        eta = f", ~{int(left // 60)}:{int(left % 60):02d} left" if self.done < self.total else ", done"
        print(f"{self.label}: {self.done}/{self.total} ({100 * self.done // max(self.total, 1)}%){eta}", flush=True)


def migrate_manifest_and_ground_truth(conn: Any, store: Any, names: list[str], *, dry_run: bool,
                                      ground_truth: bool = True, manifest_rows: bool = True) -> dict[str, int]:
    """Manifest rows (record_id = chart name) and ground truth, for the given chart names.
    ``ground_truth=False`` copies the manifest only (--manifest); ``manifest_rows=False`` the ground
    truth only (--ground-truth)."""
    from common.db.cosmos_store import _json

    manifest = (rows(conn, "SELECT * FROM manifest_member_list WHERE record_id = ANY(%s)", (names,))
                if manifest_rows else [])
    gt = (rows(conn, "SELECT * FROM page_ground_truth WHERE chart_name = ANY(%s)", (names,))
          if ground_truth else [])
    entries: dict[int, list[dict[str, Any]]] = {}
    if gt:
        for e in rows(conn, "SELECT * FROM page_ground_truth_entry WHERE page_ground_truth_id = ANY(%s) ORDER BY id",
                      ([g["id"] for g in gt],)):
            entry = {k: e.get(k) for k in ("entry_mode", "labels", "source_path", "user_id", "created_at")}
            if isinstance(entry.get("labels"), dict):
                entry["labels"] = gt_lists(entry["labels"])
            entries.setdefault(int(e["page_ground_truth_id"]), []).append(entry)
    reviews = {n: chart_review_doc(conn, n) for n in names} if ground_truth else {}
    if not dry_run:
        keep_manifest: dict[str, set[str]] = {n: set() for n in names}
        shown = Progress("manifest rows", len(manifest))
        for m in manifest:
            shown.tick()
            doc_id = f"m-{m['id']}"
            store._c["manifest"].upsert_item(_json({"id": doc_id, "chart_name": m["record_id"], "member": m}))
            keep_manifest.setdefault(m["record_id"], set()).add(doc_id)
        gt_container = _ground_truth_container()
        keep_gt: dict[str, set[str]] = {n: set() for n in names}
        shown = Progress("ground-truth pages", len(gt))
        for g in gt:
            shown.tick()
            doc = gt_lists({k: v for k, v in g.items() if k != "id"})
            doc.update({"id": f"page-{int(g['page_number'])}", "entries": entries.get(int(g["id"]), []),
                        "ground_truth": "reviewer", "level": "page"})
            gt_container.upsert_item(_json(doc))
            keep_gt.setdefault(g["chart_name"], set()).add(doc["id"])
        for n, review in reviews.items():
            if review is not None:
                gt_container.upsert_item(_json({**review, "ground_truth": "reviewer", "level": "chart"}))
                keep_gt.setdefault(n, set()).add("chart")
        # Upsert first, then drop what Postgres no longer has, chart by chart.
        shown = Progress("manifest / ground truth cleanup (charts)", len(names))
        for n in names:
            shown.tick()
            if manifest_rows:
                prune(store._c["manifest"], n, keep_manifest.get(n, set()))
            if ground_truth:
                prune(gt_container, n, keep_gt.get(n, set()))
    return {"manifest_rows": len(manifest), "ground_truth_pages": len(gt),
            "chart_reviews": sum(1 for r in reviews.values() if r is not None)}


# 2027-01-02 (user: "add longer retries"): a request Cosmos refuses as too many (429) is retried up to 100 times,
# waiting up to 300 s in all (the SDK default: 9 tries, 30 s), so a copy rides out throttling instead of stopping.
# Set on the client after it is built (2027-01-02): the VM's cosmos_store._containers takes no CosmosClient options and
# older azure-cosmos has no retry_throttle_* keywords -- both failed "unexpected keyword argument". The SDK reads these
# options on every request.
def longer_retries(containers: Any) -> Any:
    """``containers`` (a dict of container clients, or one) with the throttle retries above; returned as given."""
    for c in (containers.values() if isinstance(containers, dict) else [containers]):
        try:
            options = c.client_connection.connection_policy.RetryOptions
            options._max_retry_attempt_count = 100
            options._max_wait_time_in_seconds = 300
        except AttributeError:
            pass
    return containers


class _Pacer:
    """2027-01-02 (user: "add some delays in copy to cosmos so that rate limits aren't hit"; "its a client managed DB",
    100 RU/s until they raise it): at most ``rate`` Cosmos requests a second (--rate) and at most ``max_ru`` request
    units a second (--max-ru), all workers together; 0 = no limit. Each request waits for its slot; after it, the RU
    Cosmos charged it (x-ms-request-charge) pushes the next slot back by charge / max_ru seconds."""

    def __init__(self, rate: float = 0.0, max_ru: float = 0.0) -> None:
        import threading

        self.gap = 1.0 / rate if rate > 0 else 0.0
        self.max_ru = max_ru if max_ru > 0 else 0.0
        self.next = 0.0
        self.lock = threading.Lock()

    def wait(self) -> None:
        import time

        if not self.gap and not self.max_ru:
            return
        with self.lock:
            now = time.monotonic()
            at = max(now, self.next)
            self.next = at + self.gap
        if at > now:
            time.sleep(at - now)

    def charge(self, ru: float) -> None:
        """A finished request's RU: the budget's share of time it used."""
        import time

        if not self.max_ru or ru <= 0:
            return
        with self.lock:
            self.next = max(self.next, time.monotonic()) + ru / self.max_ru


PACER = _Pacer()
_PACED_CALLS = frozenset({"upsert_item", "create_item", "replace_item", "delete_item", "patch_item", "read_item",
                          "query_items"})


class _Paced:
    """A Cosmos container whose requests wait for PACER; everything else is the container's own."""

    def __init__(self, container: Any) -> None:
        self._inner = container

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)
        if name in _PACED_CALLS and callable(attr):
            def call(*args: Any, **kwargs: Any) -> Any:
                PACER.wait()
                out = attr(*args, **kwargs)
                if name != "query_items":  # a query's pages are read later, as the caller iterates
                    PACER.charge(_request_charge(self._inner))
                return out
            return call
        return attr


def _request_charge(container: Any) -> float:
    """The RU Cosmos charged the container's last request (0 when not known)."""
    try:
        headers = container.client_connection.last_response_headers or {}
        return float(headers.get("x-ms-request-charge") or 0)
    except (AttributeError, TypeError, ValueError):
        return 0.0


def paced_containers() -> dict[str, Any]:
    """The pipeline's Cosmos containers, with the longer throttle retries and PACER."""
    from common.db.cosmos_store import _containers

    return {name: _Paced(c) for name, c in longer_retries(_containers()).items()}

DEFAULT_WHAT = ("results", "manifest", "ground_truth", "deletions")


def copy_without_results(conn: Any, store: Any, args: Any, want: set[str], started: str = "",
                         failed_file: Optional[Path] = None) -> int:
    """--manifest / --ground-truth / --users / --deletions without --results (2027-01-02, user). Charts: the ones
    picked (--chart, --chart-list, --changed-since / --since-last: those with newer manifest / ground truth), else
    every chart that has a manifest row / ground truth. The --since-last mark and the failed list stay as they are."""
    verb = "would copy" if args.dry_run else "copied"
    since = None
    if args.since_last:
        since = load_state().get("last_sync_started")
        if not since:
            print(f"No earlier sync recorded in {STATE_FILE}. Run --all once (or --changed-since).")
            return 2
    elif args.changed_since:
        since = args.changed_since
    picked: Optional[list[str]] = None
    if since is not None:
        picked = sorted(changed_charts(conn, since)[1])
        print(f"since {since}: {len(picked)} chart(s) with newer manifest / ground truth")
    elif args.chart and not args.all:
        picked = list(args.chart)
    if since is not None and getattr(args, "listed", None):   # --chart-list narrowing --since-last / --changed-since
        picked = sorted(set(picked or []) & set(args.listed))
    if "manifest" in want:
        names = picked if picked is not None else [r["record_id"] for r in rows(
            conn, "SELECT DISTINCT record_id FROM manifest_member_list ORDER BY record_id")]
        out = migrate_manifest_and_ground_truth(conn, store, names, dry_run=args.dry_run, ground_truth=False)
        print(f"manifest: {verb} {out['manifest_rows']} row(s) for {len(names)} chart(s)")
    if "ground_truth" in want:
        names = picked if picked is not None else ground_truth_charts(conn)
        out = migrate_manifest_and_ground_truth(conn, store, names, dry_run=args.dry_run, manifest_rows=False)
        print(f"ground truth: {verb} {out['ground_truth_pages']} page(s) and {out['chart_reviews']} chart doc(s) "
              f"for {len(names)} chart(s)")
    if "users" in want:
        print(f"users: {verb} {migrate_users(conn, dry_run=args.dry_run)}")
    if "deletions" in want:
        print(f"chart deletions: {verb} {migrate_deletions(conn, dry_run=args.dry_run, since=since)}")
    return 0


GROUND_TRUTH_TABLES = ("page_ground_truth", "chart_ground_truth", "chart_review", "encounter_review",
                       "chart_review_entry", "chart_allocation")


def ground_truth_charts(conn: Any) -> list[str]:
    """Every chart name with a row in any ground-truth table (--ground-truth)."""
    found: set[str] = set()
    for table in GROUND_TRUTH_TABLES:
        if has_table(conn, table):
            found |= {str(r["chart_name"]) for r in rows(conn, f"SELECT DISTINCT chart_name FROM {table}")}
    return sorted(found)


STATE_FILE = DBUTIL / "output" / "cosmos_sync_state.json"

# Chart-keyed tables whose updated_at says the chart changed (besides PAGE_TABLES).
_CHART_ID_TABLES = ("page_list", "member_verification_summary", "pipeline_jobs")


def changed_charts(conn: Any, since: Any) -> tuple[set[int], set[str]]:
    """Charts with anything newer than ``since``: (chart ids in chart_list, chart names with
    newer ground truth / manifest, which may have no chart_list row yet)."""
    parts = ["SELECT id AS chart_id FROM chart_list WHERE updated_at > %(since)s"]
    for table in (*_CHART_ID_TABLES, *PAGE_TABLES):
        parts.append(f"SELECT DISTINCT chart_id FROM {table} WHERE updated_at > %(since)s AND chart_id IS NOT NULL")
    ids = {int(r["chart_id"]) for r in conn.execute(" UNION ".join(parts), {"since": since}).fetchall()}
    named = ["SELECT chart_name AS n FROM page_ground_truth WHERE updated_at > %(since)s",
             "SELECT record_id FROM manifest_member_list WHERE updated_at > %(since)s"]
    if has_table(conn, "page_ground_truth_entry"):
        named.append("SELECT g.chart_name FROM page_ground_truth_entry e JOIN page_ground_truth g "
                     "ON g.id = e.page_ground_truth_id WHERE e.updated_at > %(since)s")
    for table in ("chart_review", "chart_review_entry", "chart_ground_truth", "encounter_review", "run_usage",
                  "chart_allocation"):
        if has_table(conn, table):
            named.append(f"SELECT chart_name FROM {table} WHERE updated_at > %(since)s")
    names = {r["n"] for r in conn.execute(" UNION ".join(named), {"since": since}).fetchall()}
    return ids, names


def users_changed(conn: Any, since: Any) -> bool:
    try:
        row = conn.execute(
            """SELECT EXISTS (SELECT 1 FROM users WHERE updated_at > %(since)s)
                   OR EXISTS (SELECT 1 FROM user_login WHERE created_at > %(since)s) AS changed""",
            {"since": since}).fetchone()
        return bool(row["changed"])
    except Exception:  # noqa: BLE001 - an older database without user_login
        conn.rollback()
        row = conn.execute("SELECT EXISTS (SELECT 1 FROM users WHERE updated_at > %(since)s) AS changed",
                           {"since": since}).fetchone()
        return bool(row["changed"])


def failed_path(override: str | None = None) -> Path:
    if override:
        return Path(override)
    from common.db.cosmos_store import mirror_failed_path

    return mirror_failed_path()


def read_chart_list(path: str | Path) -> list[str]:
    """Chart names from a .txt: one per line (commas / tabs also split), blank lines and
    # comments ignored, a Windows BOM / CRLF tolerated, duplicates dropped in order."""
    import re

    names: list[str] = []
    text = Path(path).read_text(encoding="utf-8-sig")
    for line in text.splitlines():
        line = line.split("#", 1)[0]
        for name in re.split(r"[,\t]", line):
            name = name.strip().strip('"').strip("'").strip()
            if name and name not in names:
                names.append(name)
    return names


def read_failed(path: Path) -> tuple[set[str], int]:
    """Chart names in the failed list, and how many lines name no chart ('?')."""
    names, unknown = set(), 0
    if not path.is_file():
        return names, 0
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            if parts[1] == "?":
                unknown += 1
            elif parts[1]:
                names.add(parts[1])
    return names, unknown


def clear_failed(path: Path, synced: set[str], started: str) -> int:
    """Drop the lines for charts synced now, keeping any failure logged after the sync started."""
    if not path.is_file():
        return 0
    keep, dropped = [], 0
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1] in synced and parts[0] < started:
            dropped += 1
        elif line.strip():
            keep.append(line)
    path.write_text("".join(f"{line}\n" for line in keep), encoding="utf-8")
    return dropped


def load_state() -> dict[str, Any]:
    import json

    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(started: str, charts: int) -> None:
    import json

    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps({"last_sync_started": started, "charts": charts}, indent=2) + "\n",
                          encoding="utf-8")


# 2026-11-14 (user): several provider names / credentials ("MD, NP") are a JSON array in a Cosmos
# ground_truth document (review-ui app/store/cosmos/gt_lists.py reads them back).
GT_LIST_COLUMNS = ("rendering_provider", "provider_credentials")


def gt_lists(labels: dict[str, Any]) -> dict[str, Any]:
    out = dict(labels)
    for column in GT_LIST_COLUMNS:
        value = out.get(column)
        if isinstance(value, str):
            parts = [p.strip() for p in value.split(",") if p.strip()]
            if len(parts) > 1:
                out[column] = parts
    return out


def migrate_users(conn: Any, *, dry_run: bool) -> int:
    """Every users row as review-ui's Cosmos users doc (id = users.id as text, same hash)."""
    from common.db.cosmos_store import _json

    users = rows(conn, "SELECT * FROM users ORDER BY id")
    if dry_run or not users:
        return len(users)
    logins: dict[int, list[dict[str, Any]]] = {}
    try:
        for r in rows(conn, "SELECT user_id, ip_address, user_agent, created_at FROM user_login ORDER BY id"):
            logins.setdefault(int(r["user_id"]), []).append(
                {"ip_address": r.get("ip_address"), "user_agent": r.get("user_agent"), "created_at": r.get("created_at")})
    except Exception:  # noqa: BLE001 - an older database without user_login
        conn.rollback()
    container = _container("users")
    shown = Progress("users", len(users))
    for u in users:
        shown.tick()
        doc = dict(u)
        doc["id"] = str(u["id"])
        doc.setdefault("login_count", 0)
        doc["logins"] = logins.get(int(u["id"]), [])[-50:]
        container.upsert_item(_json(doc))
    return len(users)


def _ground_truth_container() -> Any:
    return _container("ground_truth")


def _container(name: str) -> Any:
    import os

    from azure.cosmos import CosmosClient

    from common.db.cosmos_store import cosmos_credential

    db = CosmosClient(os.environ["COSMOS_ENDPOINT"], credential=cosmos_credential()).get_database_client(
        (os.environ.get("COSMOS_DATABASE") or "imaging").strip())
    return _Paced(longer_retries(db.get_container_client(name)))


def copy_cost(conn, store, chart, *, dry_run: bool) -> bool:
    """2026-12-29 (user: "metrics also not getting migrated"): the chart's chart_llm_cost row -> its
    ``cost-<chart>`` document in ``metrics`` (CosmosStore._save_cost, as a pipeline run writes it). The summary and
    score documents in ``metrics`` are review-ui caches, rebuilt when a chart is first opened."""
    from datetime import date, datetime
    from decimal import Decimal

    if chart.get("id") is None:
        return False
    try:
        row = conn.execute("SELECT * FROM chart_llm_cost WHERE chart_id = %s", (chart["id"],)).fetchone()
    except Exception:  # noqa: BLE001 - an older database without the table
        getattr(conn, "rollback", lambda: None)()
        return False
    if not row or dry_run or store is None:
        return bool(row)
    clean = {}
    for key, value in dict(row).items():
        if key in ("id", "created_at", "updated_at"):
            continue
        if isinstance(value, Decimal):
            value = float(value)
        elif isinstance(value, (datetime, date)):
            value = value.isoformat()
        clean[key] = value
    store._save_cost(clean)
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    pick = ap.add_mutually_exclusive_group()
    pick.add_argument("--chart", action="append", help="chart name (repeatable)")
    pick.add_argument("--all", action="store_true", help="every chart in Postgres")
    pick.add_argument("--changed-since", metavar="WHEN",
                      help="charts changed in Postgres after WHEN (YYYY-MM-DD or ISO time), plus failed copies")
    pick.add_argument("--since-last", action="store_true",
                      help="charts changed since the last successful sync, plus failed copies")
    # 2027-01-02 (user: "dont copy users in all.. have tags for all"): WHAT is copied, combinable. None given =
    # results + manifest + ground truth + deletions; users only with --users.
    what = ap.add_argument_group("what to copy (combine any; none = results, manifest, ground truth, deletions)")
    what.add_argument("--results", action="store_true",
                      help="the chart, its pages and every result, runs / jobs, usage and cost")
    what.add_argument("--manifest", action="store_true", help="manifest rows (the member each chart is for)")
    what.add_argument("--ground-truth", action="store_true",
                      help="page labels with their history, member decision, encounters, reviewed mark, allocation")
    what.add_argument("--users", action="store_true", help="every user and their last sign-ins")
    what.add_argument("--deletions", action="store_true", help="the chart deletion log")
    ap.add_argument("--chart-list", metavar="FILE",
                    help="optional .txt of chart names, one per line: alone = only these charts; "
                         "with --all / --changed-since / --since-last = narrowed to these")
    ap.add_argument("--deployment", metavar="VERSION",
                    help="stamp this deployment version (default: the chart's own in Cosmos, else DEPLOYMENT_VERSION)")
    ap.add_argument("--dry-run", action="store_true", help="Postgres counts only; write nothing")
    ap.add_argument("--skip-existing", action="store_true", help="skip charts Cosmos already has")
    ap.add_argument("--limit", type=int, help="at most this many charts")
    ap.add_argument("--workers", type=int, default=2, help="charts copied in parallel (default 2; lower it if Cosmos throttles)")
    ap.add_argument("--rate", type=float, default=10.0,
                    help="at most this many Cosmos requests a second, all workers together (default 10; 0 = no limit)")
    ap.add_argument("--max-ru", type=float, default=50.0,
                    help="at most this many request units a second, all workers together, measured from what Cosmos "
                         "charges each request (default 50: half of a 100 RU/s database, the rest left for the UI and "
                         "the pipeline; raise it with the throughput; 0 = no limit)")
    ap.add_argument("--failed-file", help="the live mirror's failed list (default: core-pipeline log folder)")
    args = ap.parse_args(argv)
    global PACER
    PACER = _Pacer(max(0.0, args.rate), max(0.0, args.max_ru))
    # Progress streams: every line is flushed as printed, also through a pipe or a docker log (2027-01-01, user).
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass
    listed: Optional[list[str]] = None
    if args.chart_list:
        try:
            listed = read_chart_list(args.chart_list)
        except OSError as exc:
            ap.error(f"--chart-list: {exc}")
        if not listed:
            ap.error(f"--chart-list: no chart names in {args.chart_list}")
        print(f"chart list: {len(listed)} chart(s) from {args.chart_list}")
    want = {k for k in ("results", "manifest", "ground_truth", "users", "deletions") if getattr(args, k)} \
        or set(DEFAULT_WHAT)
    selected = bool(listed is not None or args.chart or args.all or args.changed_since or args.since_last)
    if "results" in want and not selected:
        ap.error("results need charts: pick one of --chart, --all, --changed-since, --since-last or --chart-list")
    # Alone (or with --all): just the listed charts; with --chart: both.
    narrow = listed is not None and bool(args.changed_since or args.since_last)
    global DEPLOYMENT
    DEPLOYMENT = (args.deployment or "").strip() or None
    if listed is not None and not narrow:
        args.chart = list(dict.fromkeys((args.chart or []) + listed))
        args.all = False

    import os

    os.environ["DB_BACKEND"] = "postgres"           # read Postgres whatever .env says
    from common.db import connect
    from common.db.cosmos_store import _containers, CosmosStore

    store = None if args.dry_run else CosmosStore(paced_containers())
    incremental = bool(args.changed_since or args.since_last)
    failed_file = failed_path(args.failed_file)
    with connect() as conn:
        from datetime import timezone

        # UTC, as the failed list writes its times (compared as text).
        started = conn.execute("SELECT now() AS t").fetchone()["t"].astimezone(timezone.utc).isoformat(timespec="seconds")
        gt_only: set[str] = set()
        since = None
        sync_users = "users" in want   # 2027-01-02 (user): users only with --users
        if "results" not in want:
            args.listed = listed
            return copy_without_results(conn, store, args, want, started, failed_file)
        if incremental:
            if args.since_last:
                since = load_state().get("last_sync_started")
                if not since:
                    print(f"No earlier sync recorded in {STATE_FILE}. Run --all once (or --changed-since).")
                    return 2
            else:
                since = args.changed_since
            ids, names = changed_charts(conn, since)
            failed, unknown = read_failed(failed_file)
            charts = rows(conn, "SELECT * FROM chart_list WHERE id = ANY(%s) OR chart_name = ANY(%s) ORDER BY id",
                          (sorted(ids), sorted(names | failed)))
            gt_only = (names | failed) - {c["chart_name"] for c in charts}
            sync_users = sync_users and users_changed(conn, since)
            print(f"since {since}: {len(ids)} chart(s) with newer results, {len(names)} with newer ground truth / "
                  f"manifest, {len(failed)} in the failed list ({failed_file.name})")
            if unknown:
                print(f"  {unknown} failed copy line(s) name no chart: run --all to be sure")
        elif args.all:
            charts = rows(conn, "SELECT * FROM chart_list ORDER BY id")
        else:
            charts = rows(conn, "SELECT * FROM chart_list WHERE chart_name = ANY(%s) ORDER BY id", (args.chart,))
            missing = sorted(set(args.chart) - {c["chart_name"] for c in charts})
            if missing:
                print(f"no pipeline run in Postgres: {', '.join(missing)} (manifest / ground truth only)")
                # Their manifest and ground truth are still copied (2026-11-15).
                gt_only = set(missing)
        if narrow:
            wanted = set(listed or [])
            charts = [c for c in charts if c["chart_name"] in wanted]
            gt_only = gt_only & wanted
            print(f"narrowed to the chart list: {len(charts)} chart(s)"
                  f"{f', {len(gt_only)} ground-truth-only' if gt_only else ''}")
        if args.limit:
            charts = charts[: args.limit]
        if store is not None:
            print(f"Cosmos id counter at {raise_id_counter(conn, store)} (above every Postgres id)")
        ok = bad = skipped = 0
        # 2026-12-28 (user: "copy also right?"): charts are copied in parallel (--workers, default 2),
        # each worker with its own Postgres connection and Cosmos store.
        import threading
        from concurrent.futures import ThreadPoolExecutor

        local = threading.local()
        lock = threading.Lock()

        done_charts = [0]

        def one(chart):
            nonlocal ok, bad, skipped
            name = chart["chart_name"]
            mine = None
            if store is not None:
                if not hasattr(local, "store"):
                    local.store = CosmosStore(paced_containers())
                mine = local.store
            if args.skip_existing and mine is not None:
                mine.load_chart(name)
                if name in mine.charts_by_name:
                    with lock:
                        skipped += 1
                        done_charts[0] += 1
                        print(f"[{done_charts[0]}/{len(charts)}] {name}: already in Cosmos, skipped")
                    return
            with connect() as own:
                good, expected, got = migrate_chart(own, mine, chart, dry_run=args.dry_run)
                cost = copy_cost(own, mine, chart, dry_run=args.dry_run)
            with lock:
                done_charts[0] += 1
                name = f"[{done_charts[0]}/{len(charts)}] {name}"
                if args.dry_run:
                    print(f"{name}: {expected['pages']} pages, {sum(v for k, v in expected.items() if k != 'pages')} result rows")
                elif good:
                    ok += 1
                    print(f"{name}: copied, counts match ({expected['pages']} pages){', cost' if cost else ''}")
                else:
                    bad += 1
                    diff = {k: (expected.get(k), got.get(k)) for k in expected if expected.get(k) != got.get(k)}
                    print(f"{name}: COUNT MISMATCH postgres vs cosmos {diff}")

        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            for future in [pool.submit(one, chart) for chart in charts]:
                try:
                    future.result()
                except Exception as exc:  # noqa: BLE001 - one chart must not stop the others
                    with lock:
                        bad += 1
                        print(f"FAILED: {exc}")
        extra = {"manifest_rows": 0, "ground_truth_pages": 0, "chart_reviews": 0}
        if want & {"manifest", "ground_truth"}:
            extra = migrate_manifest_and_ground_truth(
                conn, store, sorted({c["chart_name"] for c in charts} | gt_only), dry_run=args.dry_run,
                ground_truth="ground_truth" in want, manifest_rows="manifest" in want)
        users = migrate_users(conn, dry_run=args.dry_run) if sync_users else 0
        deletions = (migrate_deletions(conn, dry_run=args.dry_run, since=since if incremental else None)
                     if "deletions" in want and (args.all or incremental) and not narrow else 0)
    if not args.dry_run and not bad:
        synced = {c["chart_name"] for c in charts} | gt_only
        dropped = clear_failed(failed_file, synced, started)
        if dropped:
            print(f"failed list: {dropped} line(s) cleared")
        # The --since-last mark moves only when everything it tracks was copied.
        if (incremental or args.all) and not narrow and set(DEFAULT_WHAT) <= want:
            save_state(started, len(charts))
            print(f"next --since-last starts from {started}")
    print(f"charts: {len(charts)} | copied {ok}, mismatched {bad}, skipped {skipped}"
          f"{f', ground-truth-only {len(gt_only)}' if gt_only else ''} | "
          f"manifest rows {extra['manifest_rows']}, ground-truth pages {extra['ground_truth_pages']}, "
          f"chart reviews {extra['chart_reviews']}, chart deletions {deletions}, users {users}"
          f"{' (dry run: nothing written)' if args.dry_run else ''}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
