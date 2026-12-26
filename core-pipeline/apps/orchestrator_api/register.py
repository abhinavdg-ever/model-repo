"""POST /api/charts/register (2026-12-26, user: "an api where I can give a csv with chart_name and relevant
details and it just registers it into the db and then I can run like first-run ... where I just give the name").

One CSV (or .xlsx) row per chart member:

* the chart: ``chart_name`` (or ``recordId``), ``container_name`` (or ``blob_container``), ``input_path`` (the
  Blob folder that holds the chart's folder, e.g. ``Raw_Input/Run1/Batch1/DEID_PNGs``), ``output_path`` (the folder
  its Processed folder goes under; default derived from input_path as a run does), ``run_id``, ``batch_id``;
* the member, as the manifest template has it: ``DummyFirstName`` / ``DummyMiddleName`` / ``DummyLastName`` (or
  ``member_name``), ``DummyDOB``, ``MemberID``, ``ClientID``, ``ProjectID``, ``ProjectScope``, ``SourceName``,
  ``RRMethod``, ``Measure``, ``ServiceNote``.

Chart columns left blank take the query's defaults. Each chart gets a chart_list row (``source='manifest'``: a
placeholder review-ui hides until its pages arrive; the first run makes it ``blob``) with its Blob folder, so
``POST /api/charts/first-run`` can run it by name. Member rows go to manifest_member_list (the same upsert as
db-utilities). A row with a chart but no member name registers the chart only.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime
from typing import Any, Optional

CHART_KEYS = {
    "chart_name": ("chart_name", "chartname", "recordid", "record_id"),
    "container_name": ("container_name", "containername", "blob_container", "container"),
    "input_path": ("input_path", "inputpath", "blob_folder", "source_folder"),
    "output_path": ("output_path", "outputpath", "processed_folder"),
    "run_id": ("run_id", "runid", "run"),
    "batch_id": ("batch_id", "batchid", "batch"),
}
NAME_KEYS = {
    "first": ("dummyfirstname", "firstname", "first_name"),
    "middle": ("dummymiddlename", "middlename", "middle_name"),
    "last": ("dummylastname", "lastname", "last_name"),
    "full": ("member_name", "membername", "name"),
}
DOB_KEYS = ("dummydob", "member_dob", "memberdob", "dob", "dateofbirth")
ID_KEYS = ("memberid", "member_id", "external_member_id")
EXTRA_KEYS = {
    "client_id": ("clientid",), "project_id": ("projectid",), "project_scope": ("projectscope", "scope"),
    "source_name": ("sourcename",), "rr_method": ("rrmethod", "retrievalmethod"),
    "measure": ("measure", "measurename"), "service_note": ("servicenote", "servicenotes"),
}


def _key(header: str) -> str:
    return re.sub(r"[\s_\-]", "", header or "").casefold()


def _pick(row: dict[str, str], keys: tuple[str, ...]) -> str:
    for k in keys:
        value = str(row.get(_key(k)) or "").strip()
        if value:
            return value
    return ""


def _dob(raw: str) -> Optional[str]:
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return None


def parse_rows(data: bytes, filename: str = "") -> list[dict[str, str]]:
    """The file's rows, headers folded (case, spaces, underscores and dashes ignored). .xlsx by name or its zip
    signature, else CSV (UTF-8, BOM allowed)."""
    if filename.casefold().endswith((".xlsx", ".xlsm")) or data[:2] == b"PK":
        import openpyxl

        sheet = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True).active
        rows = sheet.iter_rows(values_only=True)
        headers = [_key(str(h or "")) for h in next(rows, ())]
        return [{h: "" if v is None else str(v) for h, v in zip(headers, values) if h} for values in rows]
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig", errors="replace")))
    return [{_key(k): str(v or "") for k, v in row.items() if k} for row in reader]


def plan(rows: list[dict[str, str]], defaults: dict[str, Optional[str]], source_file: str
         ) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """(charts by name, manifest members, row errors). A later row's chart values fill what an earlier one left
    blank; the member rows are the manifest loader's shape."""
    from common.db.path_ids import derive_output_path

    charts: dict[str, dict[str, Any]] = {}
    members: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for n, row in enumerate(rows, start=2):  # row 1 is the header
        if not any(str(v).strip() for v in row.values()):
            continue
        values = {f: _pick(row, keys) or (defaults.get(f) or "") for f, keys in CHART_KEYS.items()}
        name = values["chart_name"].strip().strip("/\\")
        if not name or re.search(r"[\\/]", name):
            errors.append({"row": n, "error": "chart_name missing or holds a folder separator"})
            continue
        chart = charts.setdefault(name, {"chart_name": name})
        for f in ("container_name", "input_path", "output_path", "run_id", "batch_id"):
            if values[f] and not chart.get(f):
                chart[f] = values[f].strip().strip("/\\") if f.endswith("_path") else values[f].strip()
        first, middle, last = (_pick(row, NAME_KEYS[k]) for k in ("first", "middle", "last"))
        full = _pick(row, NAME_KEYS["full"]) or " ".join(p for p in (first, middle, last) if p)
        if not (first or last) and full:
            parts = full.split()
            first, middle, last = (parts[0], "", parts[1]) if len(parts) == 2 else \
                (parts[0], parts[1], parts[-1]) if len(parts) >= 3 else (full, "", "")
        if not full:
            continue
        raw_dob = _pick(row, DOB_KEYS)
        dob = _dob(raw_dob) if raw_dob else None
        if raw_dob and dob is None:
            errors.append({"row": n, "chart_name": name, "error": "DOB not a date (YYYY-MM-DD or MM/DD/YYYY); member kept without it"})
        members.append({
            "record_id": name, "member_name": full, "first_name": first or None, "middle_name": middle or None,
            "last_name": last or None, "member_dob": dob, "external_member_id": _pick(row, ID_KEYS) or None,
            "run_id": chart.get("run_id"), "batch_id": chart.get("batch_id"),
            "source_file": source_file or "api-register", "source_path": "POST /api/charts/register",
            **{col: _pick(row, keys + (col,)) or None for col, keys in EXTRA_KEYS.items()},
        })
    for chart in charts.values():
        folder = chart.get("input_path")
        chart["blob_path"] = f"{folder}/{chart['chart_name']}" if folder else None
        out = chart.get("output_path")
        chart["output_path"] = f"{out}/{chart['chart_name']}" if out else derive_output_path(folder, chart["chart_name"])
    return charts, members, errors


def register(conn: Any, charts: dict[str, dict[str, Any]], members: list[dict[str, Any]]) -> dict[str, Any]:
    """Write the charts (chart_list: never downgrades a chart already run -- its source stays blob, and a value
    left blank keeps the stored one) and the members (manifest_member_list)."""
    from common.db import get_chart_by_name, upsert_chart, upsert_manifest_members

    registered = []
    for chart in charts.values():
        # A new chart is a 'manifest' placeholder; one that exists keeps its source (upsert_chart would
        # otherwise turn a run chart's 'blob' into 'manifest' and hide it in review-ui).
        known = get_chart_by_name(conn, chart["chart_name"]) is not None
        row = upsert_chart(conn, chart_name=chart["chart_name"], source=None if known else "manifest",
                           blob_container=chart.get("container_name") or None, blob_path=chart.get("blob_path"),
                           output_path=chart.get("output_path"), run_id=chart.get("run_id"),
                           batch_id=chart.get("batch_id"))
        registered.append({"chart_name": chart["chart_name"], "chart_id": int(row["id"]) if row else None,
                           "container": row.get("blob_container") if row else None,
                           "blob_path": row.get("blob_path") if row else None,
                           "output_path": row.get("output_path") if row else None,
                           "status": row.get("status") if row else None,
                           "runnable": bool(row and row.get("blob_container") and row.get("blob_path"))})
    stats = upsert_manifest_members(conn, members) if members else {"inserted": 0, "updated": 0}
    return {"charts": registered, "members_inserted": stats["inserted"], "members_updated": stats["updated"]}
