"""Queue worker: runs charts from the ``chart-runs`` Service Bus queue, one at a time.

    python -m apps.worker.queue_worker          (from core-pipeline/)
    docker compose up -d --build --scale worker=3

Loop: take the next available session (session = chart name), take its messages one
by one, run each exactly as POST /api/charts/run does in inline mode
(``apps.worker.chart_run.execute_run``), then release the session and take the next.

- **Lock renewal.** A session lock lasts 5 minutes; an ``AutoLockRenewer`` keeps it
  for up to WORKER_LOCK_RENEW_HOURS while the chart runs.
- **Success** → ``complete_message``; the ``pipeline_jobs`` row (``run_id``) → completed.
- **Failure** → ``abandon_message``; Service Bus delivers it again (to this or another
  worker) and dead-letters it after the queue's max delivery count (5). The job row →
  failed with the error, and back to running on the next delivery.
- **Unknown kind** (e.g. ``{"kind": "smoke"}``) → completed with a warning. A body that
  is not JSON is dead-lettered at once: no retry can fix it.
- **SIGTERM / SIGINT** → finish the current chart, then exit. A worker killed mid-chart
  loses its lock; the message comes back after 5 minutes and another worker runs it.
"""
from __future__ import annotations

import logging
import os
import signal
import re
import socket
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

logger = logging.getLogger("core-pipeline")

SESSION_WAIT_SECONDS = 20   # how long to wait for a session before checking for stop
MESSAGE_WAIT_SECONDS = 5    # an idle session is released after this
ERROR_PAUSE_SECONDS = 10    # after a connection error, before trying again

_stop = threading.Event()


def worker_name() -> str:
    """The worker's name as `docker ps` shows it, shortened: ``worker-2`` (2026-11-10, user).
    Docker's DNS answers a container's own IP with its compose name
    (``core-pipeline-worker-2.<network>``); outside Docker, the host name."""
    host = socket.gethostname()
    try:
        own_ip = socket.gethostbyname(host)
        full = socket.gethostbyaddr(own_ip)[0].split(".")[0]
    except OSError:
        full = ""
    match = re.search(r"(worker[-_]\d+)$", full)
    if match:
        return match.group(1).replace("_", "-")
    return f"worker-{host[:20]}"


def worker_id() -> str:
    return f"{worker_name()} (pid {os.getpid()})"


def request_stop(*_args: Any) -> None:
    if not _stop.is_set():
        logger.info("stop requested: finishing the current chart, then exiting")
    _stop.set()


def _update_job(run_id: Optional[int], **fields: Any) -> None:
    """Best-effort job update: a database hiccup must not lose the message outcome."""
    if run_id is None:
        return
    try:
        from common.db import connect, update_job

        with connect() as conn:
            update_job(conn, int(run_id), **fields)
    except Exception:
        logger.warning("could not update run %s (%s)", run_id, fields.get("status"), exc_info=True)


def _finished_already(chart_name: str, min_run_date: Optional[str]) -> Optional[str]:
    """skip_completed, checked again when the message is taken (the chart may have finished
    since it was queued). Returns the finished status, else None."""
    from datetime import date

    from apps.worker.jobs.batch_intake import finished_chart_names

    since = date.fromisoformat(min_run_date) if min_run_date else None
    return "finished" if chart_name in finished_chart_names([chart_name], since) else None


def run_message_body(body: dict[str, Any]) -> dict[str, Any]:
    """Run one ``kind: run`` message body. Raises on failure (→ abandon)."""
    from apps.orchestrator_api.schemas import RunRequest
    from apps.worker import run_stats
    from apps.worker.chart_run import execute_run

    payload = RunRequest.model_validate(body["request"])
    run_id = body.get("run_id")
    if payload.skip_completed and _finished_already(payload.chart_name, body.get("min_run_date")):
        logger.info("skip_completed: %s is already finished, not run", payload.chart_name)
        return {"chart_name": payload.chart_name, "skipped": True}

    trigger = (body.get("trigger_id") or run_stats.new_trigger("queue"), "queue")
    return run_stats.in_trigger(
        trigger, execute_run, payload, on_chart=lambda cid: _update_job(run_id, chart_id=cid)
    )


def handle_message(
    receiver: Any,
    message: Any,
    run: Callable[[dict[str, Any]], dict[str, Any]] = run_message_body,
) -> str:
    """Process one received message and settle it. Returns what happened:
    ``completed`` / ``failed`` (abandoned) / ``ignored`` / ``dead_lettered``."""
    from common.logging_setup import reset_current_chart, set_current_chart
    from common.queue import KIND_RUN, decode

    session = getattr(message, "session_id", None) or "-"
    try:
        body = decode(message)
    except Exception as exc:
        logger.error("session %s: message is not JSON (%s); dead-lettered", session, exc)
        receiver.dead_letter_message(message, reason="bad_body", error_description=str(exc)[:500])
        return "dead_lettered"

    kind = body.get("kind")
    if kind != KIND_RUN:
        logger.warning("session %s: unknown message kind %r, completed without running", session, kind)
        receiver.complete_message(message)
        return "ignored"

    run_id = body.get("run_id")
    delivery = getattr(message, "delivery_count", None)
    token = set_current_chart(session)
    try:
        logger.info("run %s: chart %s PICKED UP by worker %s (delivery %s)", run_id, session, worker_id(), delivery)
        _update_job(run_id, status="running", started=True, error_message="", worker_id=worker_name())
        try:
            result = run(body) or {}
        except Exception as exc:
            logger.exception("run %s: chart %s FAILED; message abandoned (delivery %s)", run_id, session, delivery)
            from apps.worker.chart_run import CREDENTIAL_HINT, is_credential_failure

            error = f"{type(exc).__name__}: {exc}"
            if is_credential_failure(exc):
                error = f"{error} — {CREDENTIAL_HINT}"
            _update_job(run_id, status="failed", completed=True,
                        error_message=f"delivery {delivery}: {error}"[:4000])
            receiver.abandon_message(message)
            return "failed"
        _update_job(run_id, status="completed", completed=True, chart_id=result.get("chart_id"))
        receiver.complete_message(message)
        logger.info("run %s: chart %s FINISHED by worker %s", run_id, session, worker_id())
        return "completed"
    finally:
        reset_current_chart(token)


def serve_session(receiver: Any, run: Callable[[dict[str, Any]], dict[str, Any]] = run_message_body) -> int:
    """Take messages from one session receiver until it is idle or a stop is requested."""
    handled = 0
    while not _stop.is_set():
        messages = receiver.receive_messages(max_message_count=1, max_wait_time=MESSAGE_WAIT_SECONDS)
        if not messages:
            break
        for message in messages:
            outcome = handle_message(receiver, message, run)
            handled += 1
            if outcome == "failed":
                # Release the session so the redelivery can go to any worker, not straight back here.
                return handled
    return handled


def _is_timeout(exc: BaseException) -> bool:
    # No session available within max_wait_time. Matched by name: the tests have no SDK.
    return type(exc).__name__ in {"OperationTimeoutError", "SessionCannotBeLockedError"}


def queues_to_read() -> list[str]:
    """The queues this worker reads, in order: SERVICEBUS_QUEUE_URGENT when set (the emergency lane, 2026-12-26:
    every worker checks it first), its own SERVICEBUS_QUEUE, then SERVICEBUS_QUEUE_SPARE when set and different
    (the worker-large service: small charts when no large one waits)."""
    from common.config import SERVICEBUS_QUEUE, SERVICEBUS_QUEUE_SPARE, SERVICEBUS_QUEUE_URGENT

    queues = [SERVICEBUS_QUEUE_URGENT] if SERVICEBUS_QUEUE_URGENT and SERVICEBUS_QUEUE_URGENT != SERVICEBUS_QUEUE else []
    queues.append(SERVICEBUS_QUEUE)
    if SERVICEBUS_QUEUE_SPARE and SERVICEBUS_QUEUE_SPARE not in queues:
        queues.append(SERVICEBUS_QUEUE_SPARE)
    return queues


def serve_next(clients: list[tuple[str, Any]], renewer: Any, renew_seconds: float,
               next_session: Any, serve: Callable[[Any], int] = serve_session) -> Optional[str]:
    """Take one session from the first queue that has one (in order) and serve it. Returns the
    queue it came from, None when every queue was empty. The urgent queue (when set) is first and
    waits only URGENT_WAIT_SECONDS; the worker's own queue (the first other one) the full
    SESSION_WAIT_SECONDS; a spare queue only MESSAGE_WAIT_SECONDS, so a large chart queued
    meanwhile is seen soon."""
    from common.config import SERVICEBUS_QUEUE_URGENT, URGENT_WAIT_SECONDS

    own = None
    for queue, client in clients:
        urgent = bool(SERVICEBUS_QUEUE_URGENT) and queue == SERVICEBUS_QUEUE_URGENT
        if not urgent and own is None:
            own = queue
        wait = URGENT_WAIT_SECONDS if urgent else SESSION_WAIT_SECONDS if queue == own else MESSAGE_WAIT_SECONDS
        try:
            with client.get_queue_receiver(
                queue_name=queue,
                session_id=next_session,
                max_wait_time=wait,
            ) as receiver:
                renewer.register(receiver, receiver.session, max_lock_renewal_duration=renew_seconds)
                if urgent:
                    logger.info("URGENT: a chart from %s", queue)
                elif queue != own:
                    logger.info("own queue empty: a chart from %s", queue)
                serve(receiver)
                return queue
        except Exception as exc:
            if _is_timeout(exc):
                continue
            raise
    return None


def run_forever(client_factory: Optional[Callable[[str], Any]] = None, renewer_factory: Optional[Callable[[], Any]] = None) -> None:
    from contextlib import ExitStack

    from common.config import WORKER_LOCK_RENEW_HOURS
    from common import queue as q

    from azure.servicebus import NEXT_AVAILABLE_SESSION, AutoLockRenewer

    client_factory = client_factory or q.client_for
    renewer_factory = renewer_factory or AutoLockRenewer

    renew_seconds = WORKER_LOCK_RENEW_HOURS * 3600
    with ExitStack() as stack:
        # Each queue its own client: a key scoped to one queue reaches only that queue.
        clients = [(queue, stack.enter_context(client_factory(queue))) for queue in queues_to_read()]
        renewer = renewer_factory()
        try:
            while not _stop.is_set():
                try:
                    serve_next(clients, renewer, renew_seconds, NEXT_AVAILABLE_SESSION)
                except Exception as exc:
                    logger.warning("queue receive failed (%s); retrying in %ds", exc, ERROR_PAUSE_SECONDS)
                    _stop.wait(ERROR_PAUSE_SECONDS)
        finally:
            renewer.close()


# 2026-12-31 (user; client DevOps review, AKS only: "stop at startup with a clear error naming the missing model"): with
# MODELS_REQUIRED=true the worker checks these capabilities (common.capabilities) after the Blob download and stops when
# one is not ready, instead of running degraded (member rules-only without GLiNER ...). Off by default: the VM keeps the
# degraded run, stamped in the data.
REQUIRED_MODELS = ("member_ner", "docling_final1", "hw_model", "blank_junk_model", "page_leaf_model",
                   "encounter_model", "rapidocr_models", "tesseract", "extraction")


def missing_models() -> "list[str] | None":
    """None when MODELS_REQUIRED is off; else '<capability>: <reason>' for each required model not ready."""
    if (os.environ.get("MODELS_REQUIRED") or "").strip().casefold() not in {"1", "true", "yes", "on"}:
        return None
    from common.capabilities import all_capabilities

    caps = all_capabilities()
    out = []
    for name in REQUIRED_MODELS:
        status = caps.get(name) or {}
        if not status.get("ready"):
            out.append(f"{name}: {status.get('reason') or 'not ready'}")
    return out


def main() -> None:
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env", override=False)
    except ImportError:
        pass

    from common.logging_setup import configure_logging, set_process_tag, set_worker_name

    # Every line this worker writes carries its tag; in Docker the hostname is the container
    # id that `docker ps` shows (2026-11-10, user).
    set_process_tag(worker_name())
    configure_logging(logging.INFO)
    set_worker_name("queue-worker")
    from common import queue as q
    from common.config import SERVICEBUS_QUEUE, WORKER_LOCK_RENEW_HOURS

    conn_str = q.connection_for(SERVICEBUS_QUEUE)
    logger.info("queue worker starting (%s)", worker_id())
    logger.info("  queue       : %s on %s", SERVICEBUS_QUEUE, q.mask(conn_str))
    from common.config import SERVICEBUS_QUEUE_URGENT

    for other in queues_to_read():
        if other == SERVICEBUS_QUEUE:
            continue
        if other == SERVICEBUS_QUEUE_URGENT:
            logger.info("  urgent queue: %s on %s (checked first, before every chart)", other, q.mask(q.connection_for(other)))
        else:
            logger.info("  spare queue : %s on %s (when %s is empty)", other, q.mask(q.connection_for(other)), SERVICEBUS_QUEUE)
    logger.info("  lock renew  : up to %.1f h per session", WORKER_LOCK_RENEW_HOURS)
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    from common.config import RUN_MODE

    if RUN_MODE != "queue":
        # 2026-11-09: compose starts the worker with the api; in inline mode the api runs the
        # charts itself, so the worker waits (no queue reads, no models loaded).
        logger.info("RUN_MODE=%s: the api runs charts itself; this worker idles until stopped", RUN_MODE)
        _stop.wait()
        return
    if not conn_str:
        # Idle rather than exit: under `restart: unless-stopped` an exit is a restart loop.
        logger.error("SERVICEBUS_CONNECTION_STRING is not set (.env section 14): idle until stopped")
        _stop.wait()
        return
    if hasattr(signal, "SIGUSR1"):
        import faulthandler

        faulthandler.register(signal.SIGUSR1, all_threads=True)

    # Phase 8: models (and optionally canon) from Blob before anything loads them.
    from common.resources import ensure_resources

    status = ensure_resources()
    # 2026-12-26 (user: "AKS mode ... reads models from blob"): RESOURCES_REQUIRED=true (the AKS worker) stops the
    # worker when the models did not come from Blob -- its disk has none, so running on would quietly skip every model.
    if (os.environ.get("RESOURCES_REQUIRED") or "").strip().casefold() in {"1", "true", "yes", "on"} \
            and not (status.get("enabled") and status.get("ready")):
        logger.error("RESOURCES_REQUIRED: models not loaded from Blob (%s); stopping",
                     status.get("reason") or "RESOURCES_FROM_BLOB is off")
        raise SystemExit(1)
    missing = missing_models()
    if missing is not None and missing:
        logger.error("MODELS_REQUIRED: missing model(s), stopping: %s", "; ".join(missing))
        raise SystemExit(1)
    ready = mark_ready()
    try:
        run_forever()
    finally:
        if ready:
            ready.unlink(missing_ok=True)
    logger.info("queue worker stopped")


def mark_ready() -> Optional[Path]:
    """WORKER_READY_FILE (2026-12-27, AKS review: a worker startup probe that allows for the model download): touch
    this file once the models are in and the worker is about to read the queue, so a probe such as
    `test -f /tmp/worker-ready` passes only then. Blank (the default) = no file. Removed when the worker stops."""
    raw = (os.environ.get("WORKER_READY_FILE") or "").strip()
    if not raw:
        return None
    path = Path(raw)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(worker_id() + "\n", encoding="utf-8")
        logger.info("  ready file  : %s", path)
        return path
    except OSError as exc:
        logger.warning("ready file %s not written: %s", path, exc)
        return None


if __name__ == "__main__":
    main()
