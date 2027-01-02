"""Chart allocation (2027-01-01, user: the AI Imaging POC UI requirement, "Allocating records").

Admins and Leads assign charts to reviewers, move them to someone else or unassign them by
uploading one .xlsx: Record ID, User (email or username), Action (Allocate / Deallocate). Only
charts in Review Pending (not marked Reviewed) change. A preview says what each row would do
and changes nothing; applying does the same checks again and changes what it can. One bad row
never stops the others.

A reviewer's queue (History's Start): their allocated charts not yet Review Completed --
charts they already started (any page ground truth) first, then the longest allocated, then
the row's place in its upload file.

Kept in the table chart_allocation (schema/schema.sql, migrations/2027-01-01.sql), or on Cosmos as
an ``allocation`` object on the chart's review doc (ground_truth container, id "chart").
"""

from __future__ import annotations

import io
import threading
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

from app.services import backend
from app.services.db import connection

ACTIONS = ("Allocate", "Deallocate")
TEMPLATE_HEADERS = ("Record ID", "User (email or username)", "Action")

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS chart_allocation (
    id          BIGSERIAL PRIMARY KEY,
    chart_name  VARCHAR(150) NOT NULL,
    user_id     BIGINT NOT NULL,
    seq         INT NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_chart_allocation_chart_name UNIQUE (chart_name)
);
CREATE INDEX IF NOT EXISTS idx_chart_allocation_user_id ON chart_allocation(user_id);
"""

_ready: set[tuple[str, str]] = set()
_lock = threading.Lock()


class AllocationError(ValueError):
    """The upload cannot be read at all (not one row): what to fix."""


@dataclass
class Allocation:
    chart: str
    user_id: int
    seq: int
    allocated_at: datetime | None


@dataclass
class Person:
    id: int
    username: str
    name: str
    email: str | None
    is_active: bool

    @property
    def shown(self) -> str:
        return self.name or self.username


def _ensure_table(conn, database_url: str, db_schema: str) -> None:
    key = (database_url, db_schema)
    if key in _ready:
        return
    with _lock:
        if key in _ready:
            return
        from app.services.db import quick_ddl

        quick_ddl(conn, "chart_allocation table", lambda cur: cur.execute(_CREATE_TABLE))
        _ready.add(key)


def _when(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


# -- reads -------------------------------------------------------------------


def allocations(database_url: str, db_schema: str = "public") -> dict[str, Allocation]:
    """Every allocated chart, by chart name."""
    if backend.reads_cosmos():
        return {
            chart: Allocation(chart, int(a["user_id"]), int(a.get("seq") or 0), _when(a.get("updated_at")))
            for chart, a in backend.cosmos().allocations().items()
        }
    with connection(database_url, db_schema) as conn:
        _ensure_table(conn, database_url, db_schema)
        with conn.cursor() as cur:
            cur.execute("SELECT chart_name, user_id, seq, updated_at FROM chart_allocation")
            rows = cur.fetchall()
    return {str(c): Allocation(str(c), int(u), int(s or 0), at) for c, u, s, at in rows}


def people(database_url: str, db_schema: str = "public") -> dict[int, Person]:
    """Every user by id (no hashes)."""
    if backend.reads_cosmos():
        docs = backend.cosmos().query_all(
            "users", "SELECT c.id, c.username, c.name, c.email, c.is_active FROM c")
        out: dict[int, Person] = {}
        for d in docs:
            try:
                uid = int(d.get("id"))
            except (TypeError, ValueError):
                continue
            out[uid] = Person(uid, str(d.get("username") or ""), str(d.get("name") or "").strip(),
                              d.get("email"), bool(d.get("is_active")))
        return out
    with connection(database_url, db_schema) as conn, conn.cursor() as cur:
        cur.execute("SELECT id, username, name, email, is_active FROM users")
        return {int(i): Person(int(i), str(u or ""), str(n or "").strip(), e, bool(a))
                for i, u, n, e, a in cur.fetchall()}


def find_person(everyone: dict[int, Person], who: str) -> Person | None:
    """The user whose username or email is ``who`` (any case); the lowest id on a tie."""
    key = (who or "").strip().casefold()
    if not key:
        return None
    hits = [p for p in everyone.values()
            if p.username.casefold() == key or (p.email or "").strip().casefold() == key]
    return min(hits, key=lambda p: p.id) if hits else None


def _known_charts(database_url: str, db_schema: str) -> set[str]:
    if backend.reads_cosmos():
        return {row.name for row in backend.cosmos().repo.list_folders()}
    with connection(database_url, db_schema) as conn, conn.cursor() as cur:
        cur.execute("SELECT chart_name FROM chart_list")
        return {str(r[0]) for r in cur.fetchall() if r[0]}


# -- writes ------------------------------------------------------------------


def _set(database_url: str, db_schema: str, chart: str, user_id: int | None, seq: int) -> None:
    """Allocate ``chart`` to ``user_id`` (None: deallocate)."""
    if backend.reads_cosmos():
        backend.cosmos().set_allocation(chart, user_id, seq)
        return
    with connection(database_url, db_schema) as conn:
        _ensure_table(conn, database_url, db_schema)
        with conn.cursor() as cur:
            if user_id is None:
                cur.execute("DELETE FROM chart_allocation WHERE chart_name = %s", (chart,))
            else:
                cur.execute(
                    "INSERT INTO chart_allocation (chart_name, user_id, seq) VALUES (%s, %s, %s) "
                    "ON CONFLICT (chart_name) DO UPDATE SET user_id = EXCLUDED.user_id, seq = EXCLUDED.seq, "
                    "updated_at = now()",
                    (chart, user_id, seq),
                )
    backend.mirror("Allocation", lambda store: store.set_allocation(chart, user_id, seq))


# -- the upload --------------------------------------------------------------


def _header_index(header: list[str]) -> dict[str, int]:
    """Column positions of Record ID / User / Action (any case; 'User (email ...)' counts)."""
    found: dict[str, int] = {}
    for i, cell in enumerate(header):
        name = str(cell or "").strip().casefold()
        if not name:
            continue
        if name.startswith("record") or name in ("chart", "chart id", "chart name"):
            found.setdefault("record", i)
        elif name.startswith("user") or name in ("email", "username", "reviewer"):
            found.setdefault("user", i)
        elif name.startswith("action"):
            found.setdefault("action", i)
    return found


def read_rows(data: bytes) -> list[dict[str, Any]]:
    """The upload's rows: [{row, record, user, action}]; AllocationError when unreadable."""
    try:
        from openpyxl import load_workbook

        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - any unreadable file: say so
        raise AllocationError("The file could not be read: upload an .xlsx (Excel workbook)") from exc
    sheet = book.worksheets[0] if book.worksheets else None
    if sheet is None:
        raise AllocationError("The workbook has no sheet")
    rows = list(sheet.iter_rows(values_only=True))
    if not rows:
        raise AllocationError("The sheet is empty: add the header row Record ID, User, Action")
    cols = _header_index([str(c or "") for c in rows[0]])
    missing = [label for key, label in (("record", "Record ID"), ("action", "Action")) if key not in cols]
    if missing:
        raise AllocationError(f"The first row needs the column(s) {', '.join(missing)} "
                              "(download the template)")
    out = []
    for n, row in enumerate(rows[1:], start=2):
        def cell(key: str) -> str:
            i = cols.get(key)
            if i is None or i >= len(row) or row[i] is None:
                return ""
            value = row[i]
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            return str(value).strip()

        record, user, action = cell("record"), cell("user"), cell("action")
        if not (record or user or action):
            continue  # a blank line
        out.append({"row": n, "record": record, "user": user, "action": action})
    if not out:
        raise AllocationError("The sheet has no rows under the header")
    return out


def process(
    rows: Iterable[dict[str, Any]],
    *,
    apply: bool,
    database_url: str,
    db_schema: str = "public",
) -> list[dict[str, Any]]:
    """Check (and with ``apply``, carry out) every row. Each result: row, record, user, action,
    result (Allocated / Deallocated / Will allocate / Will deallocate / No change / Error), message."""
    from app.services.chart_review import reviewed_charts

    rows = list(rows)
    known = _known_charts(database_url, db_schema)
    reviewed = reviewed_charts(database_url, db_schema)
    current = allocations(database_url, db_schema)
    everyone = people(database_url, db_schema)
    seen: dict[str, int] = {}
    results = []
    for seq, row in enumerate(rows, start=1):
        record = row.get("record", "")
        who = row.get("user", "")
        action = next((a for a in ACTIONS if a.casefold() == str(row.get("action", "")).strip().casefold()), None)
        out = {"row": row.get("row", seq + 1), "record": record, "user": who,
               "action": action or row.get("action", ""), "result": "Error", "message": ""}
        results.append(out)
        if not record:
            out["message"] = "Record ID is empty"
            continue
        if action is None:
            out["message"] = "Action must be Allocate or Deallocate"
            continue
        if record in seen:
            out["message"] = f"Row {seen[record]} already changes this record"
            continue
        seen[record] = out["row"]
        if record not in known:
            out["message"] = "No such record: copy the Record ID from the Chart column on History"
            continue
        if record in reviewed:
            out["message"] = "Review Completed: only records in Review Pending can be changed"
            continue
        had = current.get(record)
        holder = everyone.get(had.user_id) if had else None
        holder_name = holder.shown if holder else (f"user {had.user_id}" if had else None)
        if action == "Allocate":
            if not who:
                out["message"] = "User is needed to allocate"
                continue
            person = find_person(everyone, who)
            if person is None:
                out["message"] = f"No user '{who}'"
                continue
            if not person.is_active:
                out["message"] = f"{person.shown} is not an active user"
                continue
            if had and had.user_id == person.id:
                out.update(result="No change", message=f"Already allocated to {person.shown}")
                continue
            moved = f" (from {holder_name})" if had else ""
            if apply:
                _set(database_url, db_schema, record, person.id, seq)
                current[record] = Allocation(record, person.id, seq, None)
                out.update(result="Allocated", message=f"Allocated to {person.shown}{moved}")
            else:
                out.update(result="Will allocate", message=f"To {person.shown}{moved}")
            continue
        # Deallocate
        if had is None:
            out.update(result="No change", message="Not allocated to anyone")
            continue
        if who:
            person = find_person(everyone, who)  # an inactive user still counts here
            if person is None:
                out["message"] = f"No user '{who}'"
                continue
            if person.id != had.user_id:
                out.update(result="No change", message=f"Allocated to {holder_name}, not {person.shown}: left alone")
                continue
        if apply:
            _set(database_url, db_schema, record, None, 0)
            current.pop(record, None)
            out.update(result="Deallocated", message=f"Removed from {holder_name}")
        else:
            out.update(result="Will deallocate", message=f"Remove from {holder_name}")
    return results


def template_bytes() -> bytes:
    """The upload template: the header row and two example rows."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    book = Workbook()
    sheet = book.active
    sheet.title = "Allocation"
    sheet.append(list(TEMPLATE_HEADERS))
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    sheet.append(["10000001_20000001", "reviewer1@example.com", "Allocate"])
    sheet.append(["10000003_20000003", "", "Deallocate"])
    for col, width in zip("ABC", (26, 32, 14)):
        sheet.column_dimensions[col].width = width
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


def results_bytes(results: list[dict[str, Any]]) -> bytes:
    """The results download: every row with what happened to it."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    book = Workbook()
    sheet = book.active
    sheet.title = "Results"
    sheet.append(["Row", *TEMPLATE_HEADERS, "Result", "Message"])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for r in results:
        sheet.append([r.get("row"), r.get("record"), r.get("user"), r.get("action"), r.get("result"), r.get("message")])
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


# -- a reviewer's queue ------------------------------------------------------


def queue(user_id: int, database_url: str, db_schema: str = "public") -> list[str]:
    """The user's allocated charts not yet Review Completed, in the order Start opens them."""
    from app.services.chart_review import reviewed_charts
    from app.services.ground_truth import charts_with_ground_truth

    mine = [a for a in allocations(database_url, db_schema).values() if a.user_id == user_id]
    if not mine:
        return []
    reviewed = reviewed_charts(database_url, db_schema)
    started = charts_with_ground_truth(database_url, db_schema, charts=[a.chart for a in mine])
    open_ = [a for a in mine if a.chart not in reviewed]
    floor = datetime.max

    def key(a: Allocation):
        at = a.allocated_at.replace(tzinfo=None) if a.allocated_at else floor
        return (a.chart not in started, at, a.seq, a.chart)

    return [a.chart for a in sorted(open_, key=key)]
