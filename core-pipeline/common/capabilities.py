"""What the optional features can actually do right now.

Every optional dependency degrades a stage rather than failing it — no Azure
Document Intelligence means final2 produces no text, no GLiNER means no page can
be marked `wrong_member`, no blob credentials means `run` works from a local
path and not from a container. The run records that (see the working rules in
CLAUDE.md), but only after it has happened. This module answers the same
question *before* a chart is submitted.

One source, two readers: the startup log and `GET /health`. They disagreed
before this existed — the log named the database and the worker count, /health
named NER, and neither mentioned blob at all.

**Configuration, not reachability.** Everything here is local: environment
variables and `find_spec`. Nothing opens a socket, so /health stays fast and
cannot hang on a network that is down. `probe_blob()` is the one exception and
is called only from startup, bounded, once — the same shape as the database
probe next to it.
"""
from __future__ import annotations

from importlib.util import find_spec
from pathlib import Path
from typing import Any

from common.config import (
    AZURE_CLIENT_ID,
    AZURE_DI_FEATURES,
    AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT,
    AZURE_DOCUMENT_INTELLIGENCE_KEY,
    AZURE_PRINCIPAL_ID,
    AZURE_STORAGE_ACCOUNT_KEY,
    AZURE_STORAGE_ACCOUNT_NAME,
    AZURE_STORAGE_AUTH,
    AZURE_STORAGE_CONNECTION_STRING,
    AZURE_STORAGE_CONTAINER,
    MEMBER_NER_ENABLED,
    SKIP_OCR,
)


def blob_status() -> dict[str, Any]:
    """Can we reach a blob container at all, and as whom?

    Mirrors the precedence in `common.db.blob_store.get_blob_service_client` — connection
    string, then Entra / managed identity, then account key — so this cannot say
    "ready" for a credential that function would not use.
    """
    status: dict[str, Any] = {
        "container": AZURE_STORAGE_CONTAINER,
        "account": AZURE_STORAGE_ACCOUNT_NAME or None,
        "auth": None,
        "ready": False,
        "client_id": AZURE_CLIENT_ID or None,
        "principal_id": AZURE_PRINCIPAL_ID or None,
    }

    if find_spec("azure.storage.blob") is None:
        status["reason"] = "azure-storage-blob not installed"
        return status

    if AZURE_STORAGE_CONNECTION_STRING:
        status.update(auth="connection_string", ready=True)
        return status

    if not AZURE_STORAGE_ACCOUNT_NAME:
        status["reason"] = (
            "AZURE_STORAGE_ACCOUNT_NAME not set (and no AZURE_STORAGE_CONNECTION_STRING)"
        )
        return status

    from common.db.blob_store import (
        ENTRA_INTERACTIVE_MODES,
        ENTRA_MODES,
        MANAGED_IDENTITY_MODES,
    )

    if AZURE_STORAGE_AUTH in MANAGED_IDENTITY_MODES:
        if find_spec("azure.identity") is None:
            status["auth"] = "managed_identity"
            status["reason"] = (
                "AZURE_STORAGE_AUTH=managed_identity but azure-identity not installed"
            )
            return status
        status.update(auth="managed_identity", ready=True)
        return status

    if AZURE_STORAGE_AUTH in ENTRA_MODES | ENTRA_INTERACTIVE_MODES:
        interactive = AZURE_STORAGE_AUTH in ENTRA_INTERACTIVE_MODES
        label = "entra_interactive" if interactive else "entra"
        if find_spec("azure.identity") is None:
            status["auth"] = label
            status["reason"] = (
                f"AZURE_STORAGE_AUTH={label} but azure-identity not installed"
            )
            return status
        status.update(auth=label, ready=True)
        if interactive:
            # The probe must not be the thing that opens a browser. It runs at
            # startup with nobody necessarily watching, and a prompt there would
            # block a server start on a human.
            status["probe"] = "skipped — would prompt"
        return status

    if AZURE_STORAGE_ACCOUNT_KEY:
        status.update(auth="key", ready=True)
        return status

    status["reason"] = (
        f"AZURE_STORAGE_AUTH={AZURE_STORAGE_AUTH!r} but no AZURE_STORAGE_ACCOUNT_KEY"
    )
    return status


PROBE_DEADLINE_SECONDS = 5


def _blob_round_trip(status: dict[str, Any], timeout: int) -> None:
    """One call to the container, with the SDK's own commentary suppressed.

    When no credential is available `DefaultAzureCredential` logs a ~20-line
    WARNING listing all nine sources it tried. That is genuinely useful the
    first time you see it and pure noise on every start after — and it is
    redundant here, because the banner line this probe feeds says the same
    thing in one line, with the reason attached.

    Only for the duration of the probe. A credential failure during real chart
    processing still warns in full, which is where the detail earns its space.
    """
    import logging

    identity = logging.getLogger("azure.identity")
    previous = identity.level
    identity.setLevel(logging.ERROR)
    try:
        from common.db.blob_store import get_container_client

        client = get_container_client(AZURE_STORAGE_CONTAINER)
        client.get_container_properties(timeout=timeout)
        status["reachable"] = True
    except Exception as exc:
        status["reachable"] = False
        status["reason"] = f"{type(exc).__name__}: {str(exc).splitlines()[0]}"
    finally:
        identity.setLevel(previous)


def probe_blob(timeout: int = PROBE_DEADLINE_SECONDS) -> dict[str, Any]:
    """`blob_status()` plus one round trip to the container, under a hard deadline.

    Credentials being present is not the same as the role being assigned: an
    Entra identity without **Storage Blob Data Reader** authenticates and then
    fails with a 403 on the first real call. That is a chart-time failure this
    turns into a startup line.

    **The deadline is the point.** Passing `timeout` to the SDK call bounds only
    the HTTP request; `DefaultAzureCredential` runs first, tries nine credential
    sources with its own retries and backoff, and ignores it completely. On a
    machine with no managed identity and no `az login` that took 96 seconds —
    during which startup blocked, which is precisely what the database probe
    beside it was rewritten to stop doing. A daemon thread we stop waiting on
    cannot hold the server up, whatever the SDK decides to do next.

    Called once, from startup. Never raises.
    """
    status = blob_status()
    if not status["ready"]:
        return status
    if status.get("probe") == "skipped — would prompt":
        # Verifying reachability would trigger the browser prompt this mode
        # exists to allow — at startup, where nobody asked for it. The first
        # real chart does the login instead, which is when a human is present.
        return status

    import threading

    worker = threading.Thread(
        target=_blob_round_trip, args=(status, timeout), daemon=True
    )
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        # Still going. Leave it to finish into a dict nobody reads and move on:
        # the answer is not worth delaying every start for.
        status["reachable"] = None
        status["reason"] = (
            f"reachability unverified — probe exceeded {timeout}s "
            "(credentials are configured; the round trip did not finish in time)"
        )
    return status


def azure_di_status() -> dict[str, Any]:
    """Final OCR 2. Absent, handwritten pages get no pass-2 verdict."""
    ready = bool(
        AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT and AZURE_DOCUMENT_INTELLIGENCE_KEY
    )
    features = [
        p.strip()
        for p in (AZURE_DI_FEATURES or "").split(",")
        if p.strip() and p.strip().casefold() not in {"0", "false", "off", "none", "-"}
    ]
    status: dict[str, Any] = {
        "endpoint": AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT or None,
        "ready": ready,
        "features": features,
    }
    if not ready:
        missing = [
            name
            for name, value in (
                ("AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT", AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT),
                ("AZURE_DOCUMENT_INTELLIGENCE_KEY", AZURE_DOCUMENT_INTELLIGENCE_KEY),
            )
            if not value
        ]
        status["reason"] = f"not set: {', '.join(missing)}"
    return status


def ner_status() -> dict[str, Any]:
    """The GLiNER layer. Never raises — an optional feature's probe must not 500."""
    try:
        from modules.member import ner_status as _ner_status

        return _ner_status()
    except Exception as exc:
        return {"enabled": MEMBER_NER_ENABLED, "ready": False, "reason": str(exc)}


def hw_model_status() -> dict[str, Any]:
    """Stage-1 handwriting classifier weights on disk (ConvNeXt preferred, RF backup)."""
    from common.config import HW_MODEL_PATH, CORE_ROOT

    convnext = Path(HW_MODEL_PATH)
    if not convnext.is_file():
        hw = CORE_ROOT / "models" / "hw"
        for name in (
            "handwritten_printed_convnext_tiny.pth",
            "handwritten_printed_convnext_tiny_backup.pth",
        ):
            candidate = hw / name
            if candidate.is_file():
                convnext = candidate
                break
    rf = CORE_ROOT / "models" / "hw" / "image_type_classification.pkl"
    torch_ok = find_spec("torch") is not None and find_spec("torchvision") is not None

    if convnext.is_file() and torch_ok:
        return {
            "ready": True,
            "engine": "convnext",
            "path": str(convnext),
            "backup": str(rf) if rf.is_file() else None,
        }
    if rf.is_file():
        reason = None
        if convnext.is_file() and not torch_ok:
            reason = "ConvNeXt present but torch/torchvision missing — using RF"
        return {
            "ready": True,
            "engine": "random_forest",
            "path": str(rf),
            "reason": reason,
        }
    return {
        "ready": False,
        "engine": "fallback",
        "reason": (
            f"no HW weights under models/hw/ "
            f"(expected {convnext.name} or {rf.name})"
        ),
    }


def page_leaf_model_status() -> dict[str, Any]:
    """Page-leaf model in models/page-family/page-leaf. Never raises; never loads the weights."""
    try:
        from modules.page_classify.leaf import describe

        return describe()
    except Exception as exc:
        return {"ready": False, "loaded": False, "reason": str(exc)}


def encounter_model_status() -> dict[str, Any]:
    """Encounter model in models/encounter. Never raises; never loads the weights."""
    try:
        from modules.encounter.model_vote import describe

        return describe()
    except Exception as exc:
        return {"ready": False, "loaded": False, "reason": str(exc)}


def blank_junk_model_status() -> dict[str, Any]:
    """DistilBERT blank/junk model. Never raises; never loads the model."""
    try:
        import sys

        junk = str(Path(__file__).resolve().parents[1] / "modules" / "blank_junk")
        if junk not in sys.path:
            sys.path.insert(0, junk)
        from model_bridge import model_status

        return model_status()
    except Exception as exc:
        return {"ready": False, "loaded": False, "reason": str(exc)}


def rapidocr_models_status() -> dict[str, Any]:
    """Local RapidOCR .pth files used by Docling final1."""
    from modules.ocr.docling_ocr import (
        missing_model_files,
        model_paths,
        rapid_models_dir,
    )

    root = rapid_models_dir()
    missing = missing_model_files(root)
    present = [p.name for p in model_paths(root).values() if p.is_file()]
    return {
        "ready": not missing,
        "models_dir": str(root),
        "present": present,
        "missing": [p.name for p in missing],
        "reason": (
            None
            if not missing
            else "missing: " + ", ".join(p.name for p in missing)
        ),
    }


def extraction_status() -> dict[str, Any]:
    """Key/value ranker, GLiNER and Heron. Never raises and never loads them."""
    try:
        from modules.extraction.engine import readiness

        return readiness()
    except Exception as exc:
        return {"ready": False, "reason": str(exc)}


def _resources_status() -> dict[str, Any]:
    """Models / canon from Blob (phase 8): what the start-up fetch did. No network."""
    try:
        from common.resources import resources_status

        return resources_status()
    except Exception as exc:
        return {"enabled": False, "ready": False, "reason": str(exc)}


def tesseract_status() -> dict[str, Any]:
    """Stage 2 (preliminary OCR): the tesseract binary (TESSERACT_CMD, else on PATH)."""
    import shutil

    from common.config import TESSERACT_CMD

    found = shutil.which(TESSERACT_CMD or "tesseract")
    if found:
        # 2026-11-23 (user): the banner says which Tesseract loaded (it is run once here).
        version = None
        try:
            import pytesseract

            pytesseract.pytesseract.tesseract_cmd = found
            version = str(pytesseract.get_tesseract_version()).split()[0]
        except Exception:  # noqa: BLE001 - a probe never raises; the binary is there
            version = None
        return {"ready": True, "reason": None, "version": version}
    return {"ready": False, "reason": f"{TESSERACT_CMD or 'tesseract'} not found (set TESSERACT_CMD)"}


def code_version() -> dict[str, Any]:
    """When this host's pipeline code last changed (2026-11-10, user): the git commit and its
    date when the code is a git checkout, and the newest file time of the code and canon (a
    Docker image has no .git; COPY keeps the files' times)."""
    import subprocess
    from datetime import datetime

    from common.config import CORE_ROOT

    out: dict[str, Any] = {"commit": None, "committed_at": None, "files_changed_at": None}
    try:
        newest = max(
            (p.stat().st_mtime for folder in ("apps", "common", "modules", "resources")
             for p in (CORE_ROOT / folder).rglob("*")
             if p.suffix in {".py", ".json"} and p.is_file() and not p.name.startswith("._")),
            default=None,
        )
        if newest is not None:
            out["files_changed_at"] = datetime.fromtimestamp(newest).strftime("%Y-%m-%d %H:%M")
    except OSError:
        pass
    try:
        line = subprocess.run(
            ["git", "-C", str(CORE_ROOT), "log", "-1", "--format=%h|%cd", "--date=format:%Y-%m-%d %H:%M"],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout.strip()
        if "|" in line:
            out["commit"], out["committed_at"] = line.split("|", 1)
    except (OSError, subprocess.SubprocessError):
        pass
    return out


def code_version_line(version: dict[str, Any]) -> str:
    """Just the date and time (2026-11-10, user): the newer of the last commit and the newest
    code / canon file (a folder of copied files can be newer than its last commit)."""
    times = [t for t in (version.get("committed_at"), version.get("files_changed_at")) if t]
    return max(times) if times else "unknown"


def _continuity_status() -> dict[str, Any]:
    """Stage 13: whether the clue model and the page-pair text model loaded. Continuity is always the
    hybrid (2026-12-05, user); without the clue model the rules decide."""
    out: dict[str, Any] = {"mode": "hybrid"}
    try:
        from modules.continuity.ml import model, text_model

        clue, text = model.status(), text_model.status()
    except Exception as exc:  # noqa: BLE001 - a probe never raises
        return {**out, "enabled": True, "ready": False, "reason": f"{type(exc).__name__}: {exc}"[:200]}
    return {**out, "enabled": True, "ready": bool(clue.get("ready")), "reason": clue.get("reason"),
            "text_model_ready": bool(text.get("ready")), "text_model_reason": text.get("reason")}


def _sequencing_status() -> dict[str, Any]:
    """Page sequencing: whether the v9 model's files are on disk (2026-12-16; without them the scan order is kept).
    Only the files are checked: loading the model is left to the stage."""
    from common.config import SEQUENCING_MODEL_DIR

    out: dict[str, Any] = {"mode": "v9", "enabled": True, "model_dir": str(SEQUENCING_MODEL_DIR)}
    try:
        from modules.sequencing_v9 import missing_files

        missing = missing_files(SEQUENCING_MODEL_DIR)
    except Exception as exc:  # noqa: BLE001 - a probe never raises
        return {**out, "ready": False, "reason": f"{type(exc).__name__}: {exc}"[:200]}
    return {**out, "ready": not missing,
            "reason": f"model files missing: {', '.join(missing)} (scan order kept)" if missing else None}


def _model_mode_line(st: dict[str, Any], extra: str = "") -> str:
    """'ml — OK (...)', 'shadow — model missing: ...', 'rules'."""
    mode = st.get("mode") or "?"
    if not st.get("enabled"):
        return mode
    if st.get("ready"):
        return f"{mode} — OK{extra}"
    fallback = " (the rules decide)" if mode in ("ml", "hybrid") else ""
    return f"{mode} — model not loaded: {st.get('reason') or 'unknown'}{fallback}"


def _blank_junk_llm_status() -> dict[str, Any]:
    """The short-page LLM judge (2026-11-23): on, and if not, why. Never the key."""
    from modules.blank_junk.llm_judge import status

    return status()


def _llm_assist_status() -> dict[str, Any]:
    """The one LLM stage (2026-12-06; flagged pages, every module): on, and if not, why. Never the key."""
    from modules.llm_assist.stage import status

    return status()


def all_capabilities(*, probe: bool = False) -> dict[str, Any]:
    """Every optional feature at once. `probe=True` allows one blob round trip."""
    from modules.ocr.docling_ocr import docling_status

    return {
        "blob": probe_blob() if probe else blob_status(),
        "azure_document_intelligence": azure_di_status(),
        "member_ner": ner_status(),
        "docling_final1": docling_status(),
        "hw_model": hw_model_status(),
        "blank_junk_model": blank_junk_model_status(),
        "blank_junk_llm": _blank_junk_llm_status(),
        "llm_assist": _llm_assist_status(),
        "continuity": _continuity_status(),
        "sequencing": _sequencing_status(),
        "page_leaf_model": page_leaf_model_status(),
        "encounter_model": encounter_model_status(),
        "rapidocr_models": rapidocr_models_status(),
        "tesseract": tesseract_status(),
        "extraction": extraction_status(),
        "resources": _resources_status(),
        "skip_ocr": {
            "enabled": SKIP_OCR,
            "ready": True,
            "reason": (
                "reuse ocr/ when present, else materialize from ocr_results"
                if SKIP_OCR
                else "SKIP_OCR=false"
            ),
        },
    }


def _one_line(status: dict[str, Any], on: str) -> str:
    """`on` when ready, otherwise the single precondition to fix."""
    if status.get("ready"):
        if status.get("reachable") is False:
            return f"configured but UNREACHABLE — {status.get('reason')}"
        # Only the blob probe sets ``reachable``. Other features may carry a
        # non-fatal ``reason`` (e.g. HW using RF because torch is missing) that
        # is already folded into ``on`` by the caller — do not append twice.
        if "reachable" in status and status.get("reachable") is None and status.get("reason"):
            return f"{on} ({status['reason']})"
        return on
    return f"off — {status.get('reason') or 'not configured'}"


def blob_line(blob: dict[str, Any]) -> str:
    """The banner's Blob line (probe_blob / blob_status): OK with the auth, else what to fix."""
    on = f"OK — {blob.get('auth')}"
    if blob.get("account"):
        on += f", account={blob['account']}"
    if blob.get("client_id"):
        on += f", client_id={blob['client_id']}"
    on += f", container={blob.get('container')}"
    return _one_line(blob, on)


def _llm_assist_line(assist: dict[str, Any]) -> str:
    """Stage 12, the one LLM call per flagged page: which questions it asks (2026-12-08, user).
    Blank/junk is one of those questions (BLANK_JUNK_LLM) since 2026-12-06, not a line of its own."""
    modules = assist.get("modules") or {}
    if assist.get("ready"):
        on = [name for name, m in modules.items() if m.get("ready")]
        off = [name for name, m in modules.items() if not m.get("ready")]
        line = f"ON — {assist.get('deployment')}; questions: {', '.join(on)}"
        return line + (f"; off: {', '.join(off)}" if off else "")
    if not assist.get("enabled"):
        return "off — LLM_ENABLED is off" if any(m.get("reason") == "LLM_ENABLED is off" for m in modules.values()) else "off"
    # Every enabled question fails for the same reason (the Azure OpenAI settings): say it once.
    reasons = sorted({m.get("reason") for m in modules.values() if m.get("enabled") and m.get("reason")})
    return f"off — {'; '.join(reasons)}" if reasons else f"off — {assist.get('reason')}"


def startup_lines(caps: dict[str, Any]) -> list[tuple[str, str]]:
    """(label, value) pairs for the banner's models, in stage order — OK / off, no paths.
    Blob has its own line (blob_line), above the models (2026-11-10, user)."""
    di = caps["azure_document_intelligence"]
    ner = caps["member_ner"]
    docling = caps.get("docling_final1") or {}
    skip_ocr = caps.get("skip_ocr") or {}
    hw = caps.get("hw_model") or {}
    rapid = caps.get("rapidocr_models") or {}
    bj = caps.get("blank_junk_model") or {}
    page_leaf = caps.get("page_leaf_model") or {}
    encounter = caps.get("encounter_model") or {}
    kv = caps.get("extraction") or {}
    continuity = caps.get("continuity") or {}
    sequencing = caps.get("sequencing") or {}
    assist = caps.get("llm_assist") or {}
    text_part = ""
    if continuity.get("enabled") and continuity.get("ready"):
        text_part = (" (clue model + text model)" if continuity.get("text_model_ready")
                     else f" (clue model; text model off: {continuity.get('text_model_reason') or 'not loaded'})")

    di_on = "OK"
    if di.get("features"):
        di_on += f" — features={','.join(di['features'])}"

    ner_on = f"OK — {ner.get('model_id') or 'ready'}"
    docling_on = "OK"
    hw_on = f"OK — {hw.get('engine') or 'ready'}"
    rapid_on = "OK"
    bj_on = f"OK — {bj.get('model_version') or 'ready'}"
    leaf_on = f"OK — {page_leaf.get('taxonomy_version')}, {page_leaf.get('leaf_classes')} leaf classes"
    encounter_on = f"OK — {encounter.get('label_version') or 'ready'}"
    kv_on = f"OK — {kv.get('model_version')}"
    if kv.get("fallback"):
        kv_on += f" (fallback: {kv.get('pinned_version')} is not on disk)"
    skip_on = "ON"

    skip_line = (
        skip_on
        if skip_ocr.get("enabled")
        else f"off — {skip_ocr.get('reason') or 'SKIP_OCR=false'}"
    )

    # Final OCR 1 is Docling, which reads the text with RapidOCR inside: one line, both named.
    if docling.get("ready") and rapid.get("ready"):
        final1_line = "OK — Docling layout + RapidOCR text"
    else:
        final1_line = "; ".join(f"{name} {_one_line(st, 'OK')}" for name, st in
                                (("Docling", docling), ("RapidOCR", rapid)))
    tess = caps.get("tesseract") or {}

    # In the order the stages run, with the 14-stage names (2026-12-08, user: the startup
    # banner still showed the old stage names).
    return [
        ("1-2 Rotation + Page Kind", _one_line(hw, hw_on)),
        ("3 OCR: Tesseract", _one_line(tess, f"OK — Tesseract {tess.get('version') or ''}".rstrip()) if tess else "unknown"),
        ("4 OCR: Docling", final1_line),
        ("5 Azure DocIntel", _one_line(di, di_on)),
        ("7 Key/Value Extraction", _one_line(kv, kv_on)),
        ("8 Blank/Junk", _one_line(bj, bj_on)),
        ("9 Member Extraction", _one_line(ner, ner_on)),
        ("10 Page Type", _one_line(page_leaf, leaf_on)),
        ("10 Encounter Model", _one_line(encounter, encounter_on)),
        ("12 LLM: page type (low confidence); stages 1-3 ask their own", _llm_assist_line(assist)),
        ("13 Continuity", _model_mode_line(continuity, text_part)),
        ("14 Page Sequencing", _model_mode_line(sequencing)),
        ("skip OCR", skip_line),
    ]
