"""Cosmos DB (NoSQL) backend for the storage layer (2026-11-07, user: Postgres -> Cosmos).

``CosmosStore`` is ``MemoryStore`` with persistence: the same 69 methods and the same
behaviour (the tests cover MemoryStore), plus

* **load on first use:** a chart's documents are read from Cosmos the first time any
  method touches that chart (by chart id, chart name or page id);
* **write-through:** after every method that writes, the documents of the chart it touched
  are rebuilt and the ones that changed are upserted (a page doc nobody changed costs no RU);
* **ids from Cosmos:** chart, page, job and manifest ids come from one counter document,
  taken in blocks with an etag check, so two processes never hand out the same id.

Documents (database ``COSMOS_DATABASE``; containers created 2026-11-07):

  charts   {id: "chart", chart_name, chart, member_summary, llm_review_required}           pk /chart_name
           {id: "counters", chart_name: "_meta", next_id}             (id allocation)
  pages    {id: "page-<page_id>", chart_name, page_id, page, extracted, final, final_llm,
            llm_review_required, common: {quality, ocr}, evidence: {...}}
           The layout and both conversions: common/db/cosmos_layout.py.
  runs     {id: "job-<id>", chart_name, type: "job", job}   (chart_name "_service" when none)
           {id: "usage-<run>", chart_name, type: "usage", usage}
  manifest {id: "m-<id>", chart_name: <record_id>, member}

One process caches the charts it has touched. Charts are processed by one process at a time
(the API's background tasks, or one batch), which is what makes the cache safe.
"""
from __future__ import annotations

import hashlib
import weakref
import json
import logging
import os
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from common.db import deployment
from common.db.memory_store import MemoryStore

logger = logging.getLogger(__name__)

META = "_meta"
SERVICE = "_service"
ID_BLOCK = 200

# MemoryStore attribute -> page-doc field. Keys are page_id, or a tuple starting with it.
PAGE_FIELDS = {
    "quality": "quality",
    "dos": "dos",
    "page_classifications": "classification",
    "encounters": "encounter",
    "sequencing": "sequencing",
    "continuity": "continuity",
    "additional_details": "additional_details",
    "imaging_final": "imaging_final",
    "imaging_final_llm": "imaging_final_llm",
    "provider_signatures": "provider_signature",
    "member_extractions": "member_extraction",
}
TUPLE_FIELDS = {"ocr": "ocr", "blank_junk": "blank_junk", "page_stages": "stages"}
FINAL_FIELDS = {"imaging_final": "final", "imaging_final_llm": "final_llm"}
COMMON_FIELDS = {"quality", "ocr"}        # read by many stages: the page document's "common"
LLM_REVIEW = "llm_review_required"        # kept on the quality row in memory, at the top of the document
# Row keys never written to Cosmos: nothing reads them (column audit 2026-12-27; the SQL columns are
# dropped in schema/migrations/2026-12-27.sql). Kept on purpose: the keys cosmos_layout.EXTRACTED shows as a source, the columns
# the local CSVs print, and page_stage_status.error_message (the record of a page that failed).
COSMOS_DROP: dict[str, frozenset[str]] = {
    "page": frozenset({"file_size_bytes"}),
    "ocr": frozenset({"text_sha256"}),
    "quality": frozenset({"review_required", "readability_review_required", "readability_score"}),
    "blank_junk": frozenset({"page_match_score", "encounter_match_score"}),
    "duplicate": frozenset({"page_match_score", "encounter_match_score"}),
    "dos": frozenset({"dates", "date_count"}),
    "classification": frozenset({"bert_model_type", "bert_confidence", "keyword_page_subtype", "keyword_score",
                                 "keyword_margin", "confidence_level"}),
    "encounter": frozenset({"conflict", "contenders", "reason", "matched_keyword"}),
    "sequencing": frozenset({"review_flag"}),
    "provider_signature": frozenset({"signature_key", "region", "scale", "sentence", "ner_text", "signature_date"}),
    "additional_details": frozenset({"page_number_key", "page_number_region", "page_number_sentence", "source"}),
    # evidence / score kept again (2026-12-30, user: "add the column back"): the Debug tab's continuity signals.
    "continuity": frozenset({"review_required", "start_confirmed", "in_progress_note", "relation", "note_end_reason"}),
    "member_extraction": frozenset({"ner_key_source_member_id", "page_verified", "provided_external_member_id",
                                    "matched_member_list_id"}),
    "stages": frozenset({"attempt", "started_at", "completed_at"}),
}
PER_ROW = {"ocr", "stages"}   # fields that hold several rows (by OCR engine, by stage)

# 2026-11-14 (user): a page doc's imaging_final uses the ground truth's field names where they
# mean the same thing (Postgres keeps its own). review-ui app/store/cosmos/final_names.py has the
# same table; tests/test_cosmos_sync.py keeps them equal. Page type / encounter type keep theirs.
FINAL_TO_COSMOS = {
    "handwritten_area_pct": "handwritten_pct",
    "quality_tag": "quality",
    "orientation_angle": "rotation",
    "tilt_angle": "tilt",
    "specialty": "provider_specialty",
    "codability": "codeable",
    "provider_name": "rendering_provider",
    "signature_present": "provider_signature",
    "seq": "page_sequence",
}
COSMOS_TO_FINAL = {cosmos: pg for pg, cosmos in FINAL_TO_COSMOS.items()}


def final_to_cosmos(row: Any) -> Any:
    if not isinstance(row, dict):
        return row
    return {FINAL_TO_COSMOS.get(k, k): v for k, v in row.items()}


def final_from_cosmos(row: Any) -> Any:
    """Back to Postgres names; a document written before the rename passes through."""
    if not isinstance(row, dict):
        return row
    return {COSMOS_TO_FINAL.get(k, k) if k not in FINAL_TO_COSMOS else k: v for k, v in row.items()}
WRITE_PREFIXES = ("upsert_", "set_", "init_", "reset_", "clear_", "delete_", "mark_", "revise_",
                  "create_", "update_", "heartbeat_", "insert_", "prune_",
                  # 2026-12-26: replace_imaging_final_llm clears a chart's Final (LLM) before llm_final; without
                  # the prefix Cosmos (and the both-mode copy) kept the old rows of pages it no longer writes.
                  "replace_")
CROSS_CHART = {"list_stages", "list_jobs", "get_job", "list_run_usage_daily", "list_finished_chart_names",
               "list_manifest_members", "count_manifest_members", "upsert_manifest_member",
               "upsert_manifest_members", "create_job", "update_job", "heartbeat_job", "insert_run_usage",
               "upsert_chart_llm_cost", "charts_by", "charts_with_tags", "chart_page_counts"}
# 2026-12-31 (user: "For an existing chart showing not registered"): these look across every chart, so they read the
# chart documents in Cosmos -- the in-memory tables hold only the charts this process has loaded, which on a fresh
# API is none (first-run said "Not registered", rerun / tag / cluster runs found nothing, big charts missed the large
# queue).
_CHART_ROW_COLS = ("id", "chart_name", "source", "blob_container", "blob_path", "output_path",
                   "run_id", "batch_id", "status", "page_count")


def _json(value: Any) -> Any:
    """Round-trip through JSON (dates, Decimals -> str) so a doc is what Cosmos stores."""
    return json.loads(json.dumps(value, default=str))


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _archived(doc: dict[str, Any], version: str) -> dict[str, Any]:
    """A stored document as its archived copy under ``version``."""
    copy_ = {k: v for k, v in doc.items() if not k.startswith("_")}
    copy_["id"] = deployment.archived_id(doc["id"], version)
    copy_["deployment"] = version
    return copy_


def _digest(doc: dict[str, Any]) -> str:
    return hashlib.sha1(json.dumps(doc, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _pruned(field: str, row: Any) -> Any:
    """A copy of the row without the keys Cosmos does not keep (COSMOS_DROP)."""
    drop = COSMOS_DROP.get(field)
    if not drop or not isinstance(row, dict):
        return row
    if field in PER_ROW:
        return {key: {k: v for k, v in value.items() if k not in drop} if isinstance(value, dict) else value
                for key, value in row.items()}
    return {k: v for k, v in row.items() if k not in drop}


def _tuple_key(key: Any) -> str:
    return "|".join(str(k) for k in key[1:])


# Every store this process opened (the Cosmos store, and the mirror under DB_BACKEND=both), so a chart's
# cache can be dropped from all of them when it ends (common/memory_release.py).
OPEN_STORES: "weakref.WeakSet[CosmosStore]" = weakref.WeakSet()


class CosmosStore(MemoryStore):
    name = "cosmos"

    def __init__(self, containers: dict[str, Any]) -> None:
        super().__init__()
        OPEN_STORES.add(self)
        self._c = containers
        self._loaded: set[str] = set()
        self._digests: dict[tuple[str, str], str] = {}  # (chart_name, doc id) -> digest
        self._page_docs: dict[str, set[str]] = {}       # chart_name -> page doc ids stored
        self._versions: dict[str, tuple[Optional[str], list[str]]] = {}  # chart -> (stored deployment, all kept)
        self._name_by_id: dict[int, str] = {}
        self._ids: list[int] = []
        self._io = threading.RLock()

    # -- ids ----------------------------------------------------------------

    def _alloc(self) -> int:
        with self._io:
            if not self._ids:
                self._ids = list(self._take_ids(ID_BLOCK))
            return self._ids.pop(0)

    def _take_ids(self, n: int) -> range:
        charts = self._c["charts"]
        for _ in range(20):
            try:
                doc = charts.read_item("counters", partition_key=META)
            except Exception as exc:  # noqa: BLE001
                if getattr(exc, "status_code", None) != 404:
                    raise
                try:
                    charts.create_item({"id": "counters", "chart_name": META, "next_id": 1})
                except Exception as create_exc:  # noqa: BLE001  (another process created it)
                    if getattr(create_exc, "status_code", None) != 409:
                        raise
                continue
            start = int(doc["next_id"])
            doc["next_id"] = start + n
            try:
                charts.replace_item("counters", doc, etag=doc.get("_etag"), match_condition=_IF_MATCH)
                return range(start, start + n)
            except Exception as exc:  # noqa: BLE001
                if getattr(exc, "status_code", None) != 412:   # someone else took a block
                    raise
        raise RuntimeError("could not allocate ids from Cosmos (counter contention)")

    # -- loading ------------------------------------------------------------

    def _chart_name_for_id(self, chart_id: Optional[int]) -> Optional[str]:
        if chart_id is None:
            return None
        chart_id = int(chart_id)
        if chart_id in self.charts:
            return self.charts[chart_id]["chart_name"]
        if chart_id not in self._name_by_id:
            rows = list(self._c["charts"].query_items(
                "SELECT c.chart_name FROM c WHERE c.id = 'chart' AND c.chart.id = @id",
                parameters=[{"name": "@id", "value": chart_id}], enable_cross_partition_query=True))
            if not rows:
                return None
            self._name_by_id[chart_id] = rows[0]["chart_name"]
        return self._name_by_id[chart_id]

    def _chart_name_for_page(self, page_id: Optional[int]) -> Optional[str]:
        if page_id is None:
            return None
        page = self.pages.get(int(page_id))
        if page is not None:
            return self._chart_name_for_id(page["chart_id"])
        rows = list(self._c["pages"].query_items(
            "SELECT c.chart_name FROM c WHERE c.page_id = @id",
            parameters=[{"name": "@id", "value": int(page_id)}], enable_cross_partition_query=True))
        return rows[0]["chart_name"] if rows else None

    def load_chart(self, chart_name: str, *, force: bool = False) -> None:
        """Read one chart's documents into the in-memory tables (once per process)."""
        if not chart_name or (chart_name in self._loaded and not force):
            return
        with self._io, self._lock:
            try:
                doc = self._c["charts"].read_item("chart", partition_key=chart_name)
            except Exception as exc:  # noqa: BLE001
                if getattr(exc, "status_code", None) != 404:
                    raise
                doc = None
            if doc is not None:
                chart = dict(doc["chart"])
                if doc.get(LLM_REVIEW):
                    chart[LLM_REVIEW] = doc[LLM_REVIEW]
                cid = int(chart["id"])
                self.charts[cid] = chart
                self.charts_by_name[chart_name] = cid
                self._name_by_id[cid] = chart_name
                if doc.get("member_summary"):
                    self.member_summaries[cid] = doc["member_summary"]
                self._versions[chart_name] = (deployment.of(doc), deployment.available(doc))
                self._remember(chart_name, "chart", self._chart_doc(chart_name))
                stored: set[str] = set()
                for page_doc in self._c["pages"].query_items(
                        f"SELECT * FROM c WHERE {deployment.CURRENT_ONLY}", partition_key=chart_name):
                    if deployment.is_archived(page_doc["id"]):
                        continue
                    self._absorb_page(page_doc)
                    stored.add(page_doc["id"])
                    self._remember(chart_name, page_doc["id"], self._page_doc(chart_name, page_doc["page_id"]))
                self._page_docs[chart_name] = stored
            for m in self._c["manifest"].query_items("SELECT * FROM c", partition_key=chart_name):
                row = m["member"]
                mid = int(row["id"])
                self.manifest_members[mid] = row
                ids = self.manifest_by_record.setdefault(row["record_id"], [])
                if mid not in ids:
                    ids.append(mid)
                self._remember(chart_name, m["id"], self._manifest_doc(row))
            self._loaded.add(chart_name)

    def evict_chart(self, chart_name: str) -> int:
        """Forget one chart's cached documents (2026-12-26, user: "Remove the memory redundancies"): its pages,
        page results, OCR text, jobs and manifest rows. Every write was already upserted (write-through), so
        nothing is lost; the next call that touches the chart reads it from Cosmos again (``load_chart``). The
        cache used to keep every chart the process had run, 20-60 MB each. Returns the pages dropped."""
        with self._io, self._lock:
            cid = self.charts_by_name.get(chart_name)
            pids = set(self.pages_by_chart.get(cid, [])) if cid is not None else set()
            for pid in pids:
                self.pages.pop(pid, None)
                for attr in PAGE_FIELDS:
                    getattr(self, attr).pop(pid, None)
            for attr in TUPLE_FIELDS:
                table = getattr(self, attr)
                for key in [k for k in table if k[0] in pids]:
                    del table[key]
            if cid is not None:
                self.pages_by_chart.pop(cid, None)
                self.charts.pop(cid, None)
                self.member_summaries.pop(cid, None)
                self._name_by_id.pop(cid, None)
                for job_id in [j for j, job in self.jobs.items() if job.get("chart_id") == cid]:
                    del self.jobs[job_id]
            self.charts_by_name.pop(chart_name, None)
            for mid in self.manifest_by_record.pop(chart_name, []):
                self.manifest_members.pop(mid, None)
            for key in [k for k in self._digests if k[0] == chart_name]:
                del self._digests[key]
            self._page_docs.pop(chart_name, None)
            self._versions.pop(chart_name, None)
            self._loaded.discard(chart_name)
            return len(pids)

    def _absorb_page(self, doc: dict[str, Any]) -> None:
        from common.db import cosmos_layout as layout

        pid = int(doc["page_id"])
        page = doc["page"]
        self.pages[pid] = page
        ids = self.pages_by_chart.setdefault(int(page["chart_id"]), [])
        if pid not in ids:
            ids.append(pid)
        common, evidence = layout.restored(doc, FINAL_TO_COSMOS)
        rows = {**common, **evidence}
        for attr, field in PAGE_FIELDS.items():
            if attr in FINAL_FIELDS:
                value = layout.final_row(doc.get(FINAL_FIELDS[attr]), FINAL_TO_COSMOS)
            else:
                value = rows.get(field)
            if value is not None:
                getattr(self, attr)[pid] = value
        if doc.get(LLM_REVIEW) and isinstance(self.quality.get(pid), dict):
            self.quality[pid][LLM_REVIEW] = doc[LLM_REVIEW]
        for key, row in (rows.get("ocr") or {}).items():
            self.ocr[(pid, key)] = row
        for name, row in rows.items():
            pass_no = layout.blank_junk_pass(name)
            if pass_no is not None and row is not None:
                self.blank_junk[(pid, pass_no)] = row
        for key, row in (rows.get("stages") or {}).items():
            stage, pass_no = key.rsplit("|", 1)
            self.page_stages[(pid, stage, int(pass_no))] = row

    # -- documents ----------------------------------------------------------

    def _chart_doc(self, chart_name: str) -> Optional[dict[str, Any]]:
        cid = self.charts_by_name.get(chart_name)
        if cid is None or cid not in self.charts:
            return None
        chart = dict(self.charts[cid])
        review = chart.pop(LLM_REVIEW, None)
        now = deployment.current()
        _, known = self._versions.get(chart_name, (None, []))
        return _json({"id": "chart", "chart_name": chart_name, "chart": chart,
                      "member_summary": self.member_summaries.get(cid), LLM_REVIEW: review or {},
                      "deployment": now, "deployments": sorted(set(known) | {now}, key=deployment.order)})

    def _page_doc(self, chart_name: str, page_id: int) -> Optional[dict[str, Any]]:
        from common.db import cosmos_layout as layout

        page = self.pages.get(page_id)
        if page is None:
            return None
        common: dict[str, Any] = {}
        evidence: dict[str, Any] = {}
        finals: dict[str, Any] = {}
        for attr, field in PAGE_FIELDS.items():
            row = getattr(self, attr).get(page_id)
            if attr in FINAL_FIELDS:
                finals[FINAL_FIELDS[attr]] = layout.final_layer(row, FINAL_TO_COSMOS)
            elif row is not None:
                (common if field in COMMON_FIELDS else evidence)[field] = _pruned(field, row)
        llm_review = None
        if isinstance(common.get("quality"), dict):
            common["quality"] = dict(common["quality"])
            llm_review = common["quality"].pop(LLM_REVIEW, None)
        common["ocr"] = _pruned("ocr", {_tuple_key(k): v for k, v in self.ocr.items() if k[0] == page_id})
        for (pid, pass_no), row in self.blank_junk.items():
            if pid == page_id:
                name = layout.blank_junk_name(pass_no)
                evidence[name] = _pruned(name, row)
        evidence["stages"] = _pruned("stages", {_tuple_key(k): v for k, v in self.page_stages.items() if k[0] == page_id})
        extracted, rest = layout.split_extracted({**common, **evidence}, FINAL_TO_COSMOS)
        common = {k: rest[k] for k in common}
        evidence = {k: rest[k] for k in evidence}
        return _json({"id": f"page-{page_id}", "chart_name": chart_name, "page_id": page_id,
                      "deployment": deployment.current(), "page": _pruned("page", page),
                      "extracted": extracted, **finals,
                      LLM_REVIEW: llm_review or {}, "common": common, "evidence": evidence})

    def _save_cost(self, row: dict[str, Any]) -> None:
        """The chart's cost in ``metrics`` (2026-12-27, user): {id: "cost-<chart>", period: "cost", the
        chart_llm_cost row, run / batch, docintel_pages (pages with Doc Intel text), llm_review_required (the
        chart's LLM checks scored)}. A partial run keeps the types it did not ask, as the SQL upsert does."""
        container = self._c.get("metrics")
        chart_name = str(row.get("chart_name") or "")
        if container is None or not chart_name:
            return
        self.load_chart(chart_name)
        doc_id = deployment.archived_id(
            "cost-" + chart_name.replace("/", "_").replace("\\", "_").replace("?", "_").replace("#", "_"),
            deployment.current())
        new = {k: v for k, v in row.items() if k != "partial"}
        old = None
        if row.get("partial"):
            try:
                old = container.read_item(doc_id, partition_key="cost")
            except Exception:  # noqa: BLE001 - none yet
                old = None
        if old:
            for key, value in new.items():
                if key.endswith("_cost") and key not in ("llm_cost", "docintel_cost", "total_cost") \
                        and not float(value or 0):
                    new[key] = old.get(key, value)
            new["llm_calls"] = int(old.get("llm_calls") or 0) + int(new.get("llm_calls") or 0)
            new["pages"] = max(int(old.get("pages") or 0), int(new.get("pages") or 0))
            new["llm_cost"] = round(sum(float(v or 0) for k, v in new.items() if k.endswith("_cost")
                                        and k not in ("llm_cost", "docintel_cost", "total_cost")), 6)
            new["docintel_cost"] = max(float(old.get("docintel_cost") or 0), float(new.get("docintel_cost") or 0))
            new["total_cost"] = round(float(new["llm_cost"]) + float(new["docintel_cost"]), 6)
        cid = self.charts_by_name.get(chart_name)
        chart = self.charts.get(cid, {}) if cid is not None else {}
        pids = set(self.pages_by_chart.get(cid, [])) if cid is not None else set()
        new.update(id=doc_id, period="cost", chart_name=chart_name, deployment=deployment.current(),
                   run_id=chart.get("run_id"),
                   batch_id=chart.get("batch_id"),
                   docintel_pages=len({k[0] for k in self.ocr if k[0] in pids and k[1] == "azuredocintel"}),
                   llm_review_required=chart.get(LLM_REVIEW) or {}, updated_at=_now_iso())
        container.upsert_item(_json(new))

    def _manifest_doc(self, row: dict[str, Any]) -> dict[str, Any]:
        return _json({"id": f"m-{row['id']}", "chart_name": row["record_id"], "member": row})

    def _remember(self, chart_name: str, doc_id: str, doc: Optional[dict[str, Any]]) -> None:
        if doc is not None:
            self._digests[(chart_name, doc_id)] = _digest(doc)

    def _save(self, container: str, chart_name: str, doc: dict[str, Any]) -> None:
        key = (chart_name, doc["id"])
        digest = _digest(doc)
        if self._digests.get(key) == digest:
            return
        self._c[container].upsert_item(doc)
        self._digests[key] = digest

    def flush_chart(self, chart_name: str, page_ids: Optional[set[int]] = None) -> None:
        """Upsert this chart's changed documents; delete page docs of pages that are gone.
        With ``page_ids``, only those pages' documents (and the chart doc) are rebuilt."""
        with self._io, self._lock:
            if self._chart_doc(chart_name) is None:
                return
            if self._keep_previous_deployment(chart_name):
                page_ids = None   # every document is rewritten under the new version
            self._save("charts", chart_name, self._chart_doc(chart_name))
            if page_ids:
                for pid in page_ids:
                    doc = self._page_doc(chart_name, pid)
                    if doc is not None:
                        self._save("pages", chart_name, doc)
                        self._page_docs.setdefault(chart_name, set()).add(doc["id"])
                return
            cid = self.charts_by_name[chart_name]
            live = set()
            for pid in list(self.pages_by_chart.get(cid, [])):
                doc = self._page_doc(chart_name, pid)
                if doc is None:
                    continue
                live.add(doc["id"])
                self._save("pages", chart_name, doc)
            for gone in self._page_docs.get(chart_name, set()) - live:
                try:
                    self._c["pages"].delete_item(gone, partition_key=chart_name)
                except Exception as exc:  # noqa: BLE001
                    if getattr(exc, "status_code", None) != 404:
                        raise
                self._digests.pop((chart_name, gone), None)
            self._page_docs[chart_name] = live

    def _keep_previous_deployment(self, chart_name: str) -> bool:
        """Before a chart is first written under a new DEPLOYMENT_VERSION: copy its stored chart and page documents
        to ``chart@<old>`` / ``page-<id>@<old>`` (common/db/deployment.py), so the old deployment's output stays."""
        now = deployment.current()
        stored, known = self._versions.get(chart_name, (None, []))
        if stored is None or stored == now:
            self._versions[chart_name] = (now, sorted(set(known) | {now}, key=deployment.order))
            return False
        try:
            doc = self._c["charts"].read_item("chart", partition_key=chart_name)
        except Exception as exc:  # noqa: BLE001
            if getattr(exc, "status_code", None) != 404:
                raise
            doc = None
        if doc is not None:
            copied = 0
            for page_doc in self._c["pages"].query_items(
                    f"SELECT * FROM c WHERE {deployment.CURRENT_ONLY}", partition_key=chart_name):
                if deployment.is_archived(page_doc["id"]):
                    continue
                self._c["pages"].upsert_item(_archived(page_doc, stored))
                copied += 1
            self._c["charts"].upsert_item(_archived(doc, stored))
            logger.info("deployment %s: chart %s's %s output kept (%d page(s))", now, chart_name, stored, copied)
        self._versions[chart_name] = (now, sorted(set(known) | {stored, now}, key=deployment.order))
        for key in [k for k in self._digests if k[0] == chart_name]:
            del self._digests[key]
        return True

    def _flush_manifest(self, record_ids: set[str]) -> None:
        for rid in record_ids:
            for mid in self.manifest_by_record.get(rid, []):
                row = self.manifest_members.get(mid)
                if row is not None:
                    self._save("manifest", rid, self._manifest_doc(row))

    def _flush_job(self, job_id: Optional[int]) -> None:
        job = self.jobs.get(int(job_id)) if job_id is not None else None
        if job is None:
            return
        name = self._chart_name_for_id(job.get("chart_id")) or SERVICE
        self._save("runs", name, _json({"id": f"job-{job['id']}", "chart_name": name, "type": "job", "job": job}))

    def ping(self) -> str:
        """Read the charts container's properties: raises when Cosmos is unreachable."""
        return str(self._c["charts"].read()["id"])

    # -- routing ------------------------------------------------------------

    def _charts_in_call(self, name: str, kwargs: dict[str, Any], args: tuple) -> set[str]:
        names: set[str] = set()
        if kwargs.get("chart_name"):
            names.add(str(kwargs["chart_name"]))
        for key in ("chart_id",):
            if kwargs.get(key) is not None:
                names.add(self._chart_name_for_id(kwargs[key]) or "")
        if kwargs.get("page_id") is not None:
            names.add(self._chart_name_for_page(kwargs["page_id"]) or "")
        for pid in (kwargs.get("page_ids") or [])[:1]:
            names.add(self._chart_name_for_page(pid) or "")
        if args:
            first = args[0]
            if name in ("get_chart_by_name",) and isinstance(first, str):
                names.add(first)
            elif isinstance(first, int) and not isinstance(first, bool):
                names.add(self._chart_name_for_id(first) or "")
        names.discard("")
        return names

    def _wrap(self, name: str, method: Callable[..., Any]) -> Callable[..., Any]:
        writes = name.startswith(WRITE_PREFIXES)

        def call(*args: Any, **kwargs: Any) -> Any:
            if name in CROSS_CHART:
                return self._cross_chart(name, method, args, kwargs)
            charts = self._charts_in_call(name, kwargs, args)
            for chart_name in charts:
                self.load_chart(chart_name)
            result = method(*args, **kwargs)
            if writes:
                if name == "upsert_chart":
                    charts.add(str(kwargs.get("chart_name") or (args[0] if args else "")))
                one_page = kwargs.get("page_id")
                only = {int(one_page)} if one_page is not None and not name.startswith(("delete_", "reset_", "clear_", "prune_")) else None
                for chart_name in charts:
                    self.flush_chart(chart_name, only)
            return result

        return call

    def _cross_chart(self, name: str, method: Callable[..., Any], args: tuple, kwargs: dict) -> Any:
        if name in ("list_manifest_members", "count_manifest_members"):
            rid = kwargs.get("record_id") or (args[0] if args and isinstance(args[0], str) else None)
            if rid is None and kwargs.get("chart_id") is not None:
                rid = self._chart_name_for_id(kwargs["chart_id"])
            if rid:
                self.load_chart(str(rid))
            return method(*args, **kwargs)
        if name in ("upsert_manifest_member", "upsert_manifest_members"):
            members = kwargs.get("members") or (args[0] if args else None)
            rids = ({str(m["record_id"]) for m in members} if isinstance(members, list)
                    else {str(kwargs.get("record_id"))})
            for rid in rids:
                self.load_chart(rid)
            result = method(*args, **kwargs)
            self._flush_manifest(rids)
            return result
        if name == "list_finished_chart_names":
            for chart_name in (kwargs.get("names") or (args[0] if args else [])):
                self.load_chart(str(chart_name))
            return method(*args, **kwargs)
        if name in ("create_job", "update_job", "heartbeat_job"):
            result = method(*args, **kwargs)
            job_id = result if name == "create_job" else (kwargs.get("job_id") or (args[0] if args else None))
            self._flush_job(job_id)
            return result
        if name == "upsert_chart_llm_cost":
            row = kwargs.get("row") or args[0]
            self._save_cost(row)
            return None
        if name == "insert_run_usage":
            row = kwargs.get("row") or args[0]
            chart_name = str(row.get("chart_name") or SERVICE)
            self._c["runs"].upsert_item(_json({"id": f"usage-{uuid.uuid4().hex}", "chart_name": chart_name,
                                               "type": "usage", "deployment": deployment.current(),
                                               "usage": {k: v for k, v in row.items() if k != "page_usage"}}))
            return None
        if name in ("charts_by", "charts_with_tags", "chart_page_counts"):
            return self._across_charts(name, method, args, kwargs)
        if name == "get_job":
            job_id = int(kwargs.get("job_id") if "job_id" in kwargs else args[0])
            if job_id not in self.jobs:
                found = list(self._c["runs"].query_items(
                    "SELECT * FROM c WHERE c.type = 'job' AND c.id = @id",
                    parameters=[{"name": "@id", "value": f"job-{job_id}"}], enable_cross_partition_query=True))
                if found:
                    self.jobs[job_id] = found[0]["job"]
            return method(*args, **kwargs)
        if name == "list_jobs":
            chart_id = kwargs.get("chart_id")
            limit = int(kwargs.get("limit") or 50)
            if chart_id is not None:
                rows = self._c["runs"].query_items(
                    "SELECT * FROM c WHERE c.type = 'job'",
                    partition_key=self._chart_name_for_id(chart_id) or SERVICE)
            else:
                rows = self._c["runs"].query_items(
                    "SELECT * FROM c WHERE c.type = 'job'", enable_cross_partition_query=True)
            jobs = sorted((r["job"] for r in rows), key=lambda j: j["id"], reverse=True)
            return jobs[:limit]
        return method(*args, **kwargs)

    def _stored_charts(self) -> list[dict[str, Any]]:
        """Every chart row in Cosmos (one 'chart' document per chart), with what this process has in memory on top
        (it is flushed on every write, so they agree; memory wins for a chart written a moment ago)."""
        rows: dict[str, dict[str, Any]] = {}
        for doc in self._c["charts"].query_items("SELECT * FROM c WHERE c.id = 'chart'",
                                                 enable_cross_partition_query=True):
            if doc.get("id") == "chart" and isinstance(doc.get("chart"), dict):
                rows[str(doc.get("chart_name") or doc["chart"].get("chart_name"))] = doc["chart"]
        with self._lock:
            for chart in self.charts.values():
                rows[str(chart.get("chart_name"))] = chart
        return list(rows.values())

    def _across_charts(self, name: str, method: Callable[..., Any], args: tuple, kwargs: dict) -> Any:
        """common.db.charts_by / charts_with_tags / chart_page_counts over every chart in Cosmos."""
        charts = sorted(self._stored_charts(), key=lambda r: str(r.get("chart_name")))
        if name == "chart_page_counts":
            ids = {int(i) for i in (kwargs.get("chart_ids") if "chart_ids" in kwargs else (args[0] if args else [])) or []}
            return {str(r["chart_name"]): int(r["page_count"]) for r in charts
                    if r.get("id") is not None and int(r["id"]) in ids and r.get("page_count")}
        if name == "charts_by":
            names = kwargs.get("names") if "names" in kwargs else (args[0] if args else None)
            clusters = kwargs.get("clusters") if "clusters" in kwargs else (args[1] if len(args) > 1 else None)
            want_names = {n.strip() for n in names or [] if n and n.strip()}
            want_clusters = {c.strip().casefold() for c in clusters or [] if c and c.strip()}
            hits = [r for r in charts if str(r.get("chart_name")) in want_names
                    or str(r.get("chart_cluster") or "").strip().casefold() in want_clusters]
        else:
            tags = kwargs.get("tags") if "tags" in kwargs else (args[0] if args else [])
            match_all = kwargs.get("match_all") if "match_all" in kwargs else (args[1] if len(args) > 1 else False)
            wanted = {t.strip().casefold() for t in tags or [] if t and t.strip()}
            if not wanted:
                return []
            hits = [r for r in charts
                    if len(wanted & {str(t).strip().casefold() for t in (r.get("tags") or [])})
                    >= (len(wanted) if match_all else 1)]
        return [{k: r.get(k) for k in _CHART_ROW_COLS} for r in hits]

    def __getattribute__(self, name: str) -> Any:
        attr = object.__getattribute__(self, name)
        if name.startswith("_") or not callable(attr) or name in _OWN:
            return attr
        if name in _ROUTED:
            return object.__getattribute__(self, "_wrap")(name, attr)
        return attr


_OWN = {"load_chart", "flush_chart", "ping", "evict_chart"}
_ROUTED: set[str] = set()
_IF_MATCH: Any = None


def routed_methods() -> set[str]:
    """The MemoryStore methods CosmosStore loads before and saves after."""
    return {n for n in dir(MemoryStore) if not n.startswith("_") and callable(getattr(MemoryStore, n))
            and n not in ("sort_key",)}


_ROUTED.update(routed_methods())

_STORE: Optional[CosmosStore] = None
_STORE_LOCK = threading.Lock()


def get_cosmos_store() -> CosmosStore:
    """The process's CosmosStore, built from COSMOS_ENDPOINT / COSMOS_KEY / COSMOS_DATABASE."""
    global _STORE, _IF_MATCH
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = CosmosStore(_containers())
            logger.info("storage: Cosmos database %s", os.environ.get("COSMOS_DATABASE") or "imaging")
        return _STORE


# ---------------------------------------------------------------------------
# DB_BACKEND=both: Postgres is the source of truth, every write is copied to Cosmos
# ---------------------------------------------------------------------------

class MirrorStore(CosmosStore):
    """A CosmosStore that takes its ids from Postgres. ``mirror()`` is called after each
    Postgres write with that write's result; a chart Cosmos has not seen is first copied
    from Postgres (chart row and page rows)."""

    name = "cosmos-mirror"

    def _adopt_chart(self, row: dict[str, Any]) -> None:
        with self._lock:
            cid = int(row["id"])
            self.charts[cid] = _json(row)
            self.charts_by_name[row["chart_name"]] = cid
            self._name_by_id[cid] = row["chart_name"]
            self._loaded.add(row["chart_name"])

    def _adopt_pages(self, rows: list[dict[str, Any]]) -> None:
        with self._lock:
            for row in rows:
                pid, cid = int(row["id"]), int(row["chart_id"])
                self.pages[pid] = _json(row)
                ids = self.pages_by_chart.setdefault(cid, [])
                if pid not in ids:
                    ids.append(pid)

    def seed_from_postgres(self, conn: Any, chart_id: Optional[int]) -> Optional[str]:
        """Make sure Cosmos has this chart: from the cache, from Cosmos, else from Postgres."""
        if chart_id is None:
            return None
        name = self._chart_name_for_id(chart_id)
        if name:
            self.load_chart(name)
            if int(chart_id) in self.charts:
                return name
        from common.db import get_chart, list_pages

        row = get_chart(conn, int(chart_id))
        if row is None:
            return None
        self._adopt_chart(row)
        self._adopt_pages(list_pages(conn, int(chart_id)))
        self.flush_chart(row["chart_name"])
        return row["chart_name"]

    def mirror(self, name: str, conn: Any, args: tuple, kwargs: dict, result: Any) -> None:
        if name == "upsert_chart" and isinstance(result, dict):
            self.load_chart(result["chart_name"])
            self._adopt_chart(result)
            self.flush_chart(result["chart_name"])
            return
        chart_id = kwargs.get("chart_id", args[0] if args and isinstance(args[0], int) else None)
        chart_name = self.seed_from_postgres(conn, chart_id) if chart_id is not None else None
        if name == "upsert_pages" and isinstance(result, list):
            self._adopt_pages(result)
            if chart_name:
                self.flush_chart(chart_name)
            return
        if name == "create_job" and result is not None:
            with self._lock:
                fields = {k: v for k, v in kwargs.items()}
                self.jobs[int(result)] = _json({"id": int(result), **fields, "status": kwargs.get("status", "queued")})
            self._flush_job(int(result))
            return
        method = getattr(self, name, None)
        if method is None:
            return
        method(*args, **kwargs)


_MIRROR: Optional[MirrorStore] = None
_MIRROR_FAILURES = 0


def mirror_write(name: str, conn: Any, args: tuple, kwargs: dict, result: Any) -> None:
    """Copy one Postgres write to Cosmos. Never raises: a failure is logged and counted."""
    global _MIRROR, _MIRROR_FAILURES
    if not name.startswith(WRITE_PREFIXES):
        return
    try:
        with _STORE_LOCK:
            if _MIRROR is None:
                _MIRROR = MirrorStore(_containers())
        _MIRROR.mirror(name, conn, args, kwargs, result)
    except Exception as exc:  # noqa: BLE001 - the Postgres run must not fail on the copy
        _MIRROR_FAILURES += 1
        logger.warning("DB_BACKEND=both: Cosmos copy of %s failed (%d so far): %s",
                       name, _MIRROR_FAILURES, str(exc).splitlines()[0][:200])
        record_mirror_failure(name, conn, args, kwargs)


def mirror_failures() -> int:
    return _MIRROR_FAILURES


# 2026-11-14 (user): a failed copy is remembered, so the next incremental sync
# (db-utilities: python -m dbutil copy-to-cosmos --since-last) copies that chart again. One line per
# failure in the log folder: "<UTC time>\t<chart name, or ?>\t<write>". The log purge keeps it.
MIRROR_FAILED_FILE = "cosmos_mirror_failed.tsv"
_FAILED_LOCK = threading.Lock()


def mirror_failed_path() -> "Path":
    from common.logging_setup import resolve_log_dir

    return resolve_log_dir() / MIRROR_FAILED_FILE


def _failed_chart_name(conn: Any, args: tuple, kwargs: dict) -> str:
    """The chart a failed write belonged to, from its arguments; '?' when unknown."""
    if kwargs.get("chart_name"):
        return str(kwargs["chart_name"])
    lookups = []
    chart_id = kwargs.get("chart_id", args[0] if args and isinstance(args[0], int) and not isinstance(args[0], bool) else None)
    if chart_id is not None:
        lookups.append(("SELECT chart_name FROM chart_list WHERE id = %s", chart_id))
    page_id = kwargs.get("page_id") or next(iter(kwargs.get("page_ids") or []), None)
    if page_id is not None:
        lookups.append(("SELECT c.chart_name FROM page_list p JOIN chart_list c ON c.id = p.chart_id WHERE p.id = %s", page_id))
    for sql, value in lookups:
        try:
            row = conn.execute(sql, (value,)).fetchone()
        except Exception:  # noqa: BLE001
            return "?"
        if row:
            return str(row["chart_name"] if isinstance(row, dict) else row[0])
    return "?"


def record_mirror_failure(name: str, conn: Any, args: tuple, kwargs: dict) -> None:
    """Append one failed copy to the failed list (IST time). Never raises."""
    from common.ist import now_ist

    try:
        chart = _failed_chart_name(conn, args, kwargs)
        path = mirror_failed_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        line = f"{now_ist().isoformat(timespec='seconds')}\t{chart}\t{name}\n"
        with _FAILED_LOCK, open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception as exc:  # noqa: BLE001
        logger.warning("DB_BACKEND=both: could not record the failed copy of %s: %s", name, exc)


def _containers(**client_options: Any) -> dict[str, Any]:
    """The Cosmos containers. ``client_options`` go to CosmosClient (db-utilities' copies pass longer throttle
    retries, 2027-01-02)."""
    from azure.cosmos import CosmosClient

    global _IF_MATCH
    from azure.core import MatchConditions

    _IF_MATCH = MatchConditions.IfNotModified
    endpoint = (os.environ.get("COSMOS_ENDPOINT") or "").strip()
    if not endpoint:
        raise RuntimeError("DB_BACKEND=cosmos / both needs COSMOS_ENDPOINT in .env")
    database = CosmosClient(endpoint, credential=cosmos_credential(), **client_options).get_database_client(
        (os.environ.get("COSMOS_DATABASE") or "imaging").strip())
    return {name: database.get_container_client(name) for name in ("charts", "pages", "runs", "manifest", "metrics")}


# How to sign in to Cosmos. COSMOS_AUTH:
#   key (default)          the account key, COSMOS_KEY
#   managed_identity       the host's managed identity (2026-11-11, user); COSMOS_CLIENT_ID, else
#                          AZURE_CLIENT_ID, names a user-assigned one, blank = system-assigned
#   service_principal      an Entra ID app registration (2026-11-14, user): COSMOS_TENANT_ID,
#                          COSMOS_CLIENT_ID, COSMOS_CLIENT_SECRET (else the AZURE_* ones)
#   entra                  Entra ID (2026-11-14, user; 2026-12-28: the CosmosDbFactory IsLocal=true sign-in):
#                          the user signed in with `az login` (DefaultAzureCredential without the managed
#                          identity and the browser), so a VM / laptop whose managed identity can only read
#                          uses the signed-in user's role. The VM's own identity: managed_identity
#   entra_interactive      (2026-11-19, user) the managed identity, then `az login`, then a browser
#                          prompt as the last resort: the VM answers with its identity and never
#                          sees a prompt; a laptop signs in once (remembered in ~/.advantmed/,
#                          shared with Blob's entra_interactive)
# Every Entra ID sign-in needs the data-plane role "Cosmos DB Built-in Data Contributor".
COSMOS_MANAGED_IDENTITY = frozenset({"managed_identity", "managed-identity", "managed_entity", "mi", "msi"})
COSMOS_SERVICE_PRINCIPAL = frozenset({"service_principal", "service-principal", "sp", "client_secret", "app"})
COSMOS_ENTRA = frozenset({"entra", "entra_id", "entra-id", "aad", "azure_ad", "default", "az_login", "az-login", "azlogin", "cli", "azure_cli", "local", "is_local", "user"})
COSMOS_ENTRA_INTERACTIVE = frozenset({"entra_interactive", "entra-interactive", "interactive", "browser"})


def _env(*names: str) -> str:
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def cosmos_auth() -> str:
    auth = (os.environ.get("COSMOS_AUTH") or "key").strip().lower()
    if auth in COSMOS_MANAGED_IDENTITY:
        return "managed_identity"
    if auth in COSMOS_SERVICE_PRINCIPAL:
        return "service_principal"
    if auth in COSMOS_ENTRA:
        return "entra"
    if auth in COSMOS_ENTRA_INTERACTIVE:
        return "entra_interactive"
    return "key"


def cosmos_credential(where: str = ".env") -> Any:
    """The credential CosmosClient takes: the key, or an Entra ID token credential."""
    auth = cosmos_auth()
    client_id = _env("COSMOS_CLIENT_ID", "AZURE_CLIENT_ID")
    if auth == "managed_identity":
        from azure.identity import ManagedIdentityCredential

        return ManagedIdentityCredential(client_id=client_id) if client_id else ManagedIdentityCredential()
    if auth == "service_principal":
        tenant = _env("COSMOS_TENANT_ID", "AZURE_TENANT_ID")
        secret = _env("COSMOS_CLIENT_SECRET", "AZURE_CLIENT_SECRET")
        missing = [n for n, v in (("COSMOS_TENANT_ID", tenant), ("COSMOS_CLIENT_ID", client_id),
                                  ("COSMOS_CLIENT_SECRET", secret)) if not v]
        if missing:
            raise RuntimeError(f"COSMOS_AUTH=service_principal needs {', '.join(missing)} in {where}")
        from azure.identity import ClientSecretCredential

        return ClientSecretCredential(tenant_id=tenant, client_id=client_id, client_secret=secret)
    if auth == "entra_interactive":
        # Blob's chain (common/db/blob_store.py): managed identity -> az CLI -> a remembered
        # browser sign-in, one token per scope shared by every thread.
        from common.db.blob_store import _interactive_credential

        return _interactive_credential()
    if auth == "entra":
        from azure.identity import DefaultAzureCredential

        # The managed identity left out: on an Azure VM it would answer before `az login`.
        return DefaultAzureCredential(exclude_managed_identity_credential=True,
                                      exclude_interactive_browser_credential=True)
    key = (os.environ.get("COSMOS_KEY") or "").strip()
    if not key:
        raise RuntimeError(f"Cosmos needs COSMOS_KEY (or COSMOS_AUTH=managed_identity / service_principal / entra / entra_interactive) in {where}")
    return key
