"""Core pipeline configuration."""
from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CORE_ROOT = Path(__file__).resolve().parents[1]
REVIEW_UI_ROOT = REPO_ROOT / "review-ui"
# core-pipeline/outputs/ is scratch (2026-11-07): nothing is written into review-ui any more,
# which reads only the database and Azure Blob. charts/ = one working folder per chart,
# deleted after OUTPUTS_RETENTION_DAYS without a run (core-pipeline/apps/worker/jobs/outputs_cleanup.py).
# Manifests and ground truth are loaded by db-utilities, not here.
OUTPUTS_ROOT = CORE_ROOT / "outputs"
DATA_ROOT = Path(
    os.environ.get("DATA_ROOT") or (OUTPUTS_ROOT / "charts")
).resolve()


def local_files() -> bool:
    """``LOCAL_FILES`` (default true). ``false`` (AKS, 2026-11-26, user: "not write anything to
    local"): no log files, run-stats files or memory CSVs, no purge marks, and each chart's
    working folder is deleted as soon as its run ends (chart_run.execute_run). While a chart runs
    its folder still holds the page images and OCR the stages pass on; models stay under models/."""
    raw = (os.environ.get("LOCAL_FILES") or "").strip().casefold()
    return raw not in {"0", "false", "no", "off"}

def _psycopg_url(url: str) -> str:
    """Accept SQLAlchemy-style postgresql+psycopg:// as well as plain postgresql://.

    core-pipeline talks to psycopg directly, which rejects the "+psycopg"
    dialect suffix with an error that does not say so:

        missing "=" after "postgresql+psycopg://..." in connection info string

    review-ui's .env.example uses the SQLAlchemy form, and the two services
    share the variable name, so the wrong one gets copied across constantly.
    Both forms are accepted here, as review-ui already accepts both.
    """
    url = (url or "").strip()
    for prefix in ("postgresql+psycopg://", "postgres+psycopg://",
                   "postgresql+psycopg2://", "postgres+psycopg2://"):
        if url.startswith(prefix):
            return "postgresql://" + url[len(prefix):]
    return url


DATABASE_URL = _psycopg_url(
    os.environ.get(
        "DATABASE_URL",
        "postgresql://postgres:postgres@localhost:5432/imaging_outputs",
    )
)

AZURE_STORAGE_AUTH = (os.environ.get("AZURE_STORAGE_AUTH") or "entra").strip().casefold()
AZURE_STORAGE_ACCOUNT_NAME = (os.environ.get("AZURE_STORAGE_ACCOUNT_NAME") or "").strip()
AZURE_STORAGE_ACCOUNT_KEY = (os.environ.get("AZURE_STORAGE_ACCOUNT_KEY") or "").strip()
AZURE_STORAGE_CONNECTION_STRING = (
    os.environ.get("AZURE_STORAGE_CONNECTION_STRING") or ""
).strip()
AZURE_STORAGE_CONTAINER = (
    os.environ.get("AZURE_STORAGE_CONTAINER") or "imaging-pipeline"
).strip()
# Filled in on /run and /batch when the request omits them (blob mode only).
# Leave blank to keep today's behaviour: missing paths are a 400.
AZURE_BLOB_DEFAULT_READ_PATH = (
    os.environ.get("AZURE_BLOB_DEFAULT_READ_PATH") or ""
).strip()
AZURE_BLOB_DEFAULT_WRITE_PATH = (
    os.environ.get("AZURE_BLOB_DEFAULT_WRITE_PATH") or ""
).strip()
# User-assigned managed identity on a VM / App Service / AKS.
# AZURE_CLIENT_ID is what the SDK needs (ManagedIdentityCredential).
# AZURE_PRINCIPAL_ID is the object id used when assigning RBAC roles — stored
# for ops visibility only; it is not passed to the credential.
AZURE_CLIENT_ID = (os.environ.get("AZURE_CLIENT_ID") or "").strip()
AZURE_PRINCIPAL_ID = (os.environ.get("AZURE_PRINCIPAL_ID") or "").strip()
# HTTP connection pools for parallel blob / DI calls (SDK default is ~10).
AZURE_BLOB_CONNECTION_POOL_SIZE = int(
    os.environ.get("AZURE_BLOB_CONNECTION_POOL_SIZE") or "50"
)
AZURE_DI_CONNECTION_POOL_SIZE = int(
    os.environ.get("AZURE_DI_CONNECTION_POOL_SIZE") or "32"
)

AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT = (
    os.environ.get("AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT") or ""
).strip()
AZURE_DOCUMENT_INTELLIGENCE_KEY = (
    os.environ.get("AZURE_DOCUMENT_INTELLIGENCE_KEY") or ""
).strip()
AZURE_POLL_TIMEOUT_SECONDS = int(os.environ.get("AZURE_POLL_TIMEOUT_SECONDS") or "180")
# Comma-separated AnalyzeDocument features for final2 (prebuilt-read).
# Empty ⇒ no features= kwarg (text only). Default matches the Azure V2 pack.
AZURE_DI_FEATURES = (
    os.environ.get("AZURE_DI_FEATURES") or "languages,barcodes"
).strip()
# Application-level retries around DI / Blob calls (on top of the SDK).
AZURE_RETRY_ATTEMPTS = int(os.environ.get("AZURE_RETRY_ATTEMPTS") or "5")
AZURE_RETRY_BASE_DELAY = float(os.environ.get("AZURE_RETRY_BASE_DELAY") or "1.0")
AZURE_RETRY_MAX_DELAY = float(os.environ.get("AZURE_RETRY_MAX_DELAY") or "30.0")
# Global cap on concurrent Azure Document Intelligence analyzes across all
# in-flight charts. Independent of BATCH_WORKERS — stage 5 is billed and
# rate-limited per resource, not per chart.
AZURE_DI_MAX_CONCURRENT = int(os.environ.get("AZURE_DI_MAX_CONCURRENT") or "4")

# --- Rotation correction ----------------------------------------------------
# Stage 1 measures orientation, tilt and mirror, and writes a corrected image
# to corrected-pages/ which every later stage reads in place of the original.
#
# ON by default, on measurement. Coarse rotation comes from Tesseract OSD
# (modules/image_preprocess/osd.py), not the geometric detector, which recovered 0 of
# 6 sideways pages while reporting confidence 1.000 on the wrong answers.
#
# Round trip — rotate a page, detect, correct, compare with the original:
#
#     exact pixel recovery   9 of 9 on pages with readable text
#     the 3 non-recoveries are one near-blank page (6 characters) where OSD
#     declines to judge and we leave the page untouched
#
# And what it is worth, as OCR text similarity to the upright page:
#
#     page rotated 270 CW   uncorrected 0.011-0.015   corrected 1.000
#     page rotated  90 CW   uncorrected 0.848-1.000   corrected 1.000
#
# A 270-degree page OCRs to near-total garbage uncorrected. Character COUNT
# hides this — the garbage has more characters than the correct text — which is
# why the check compares the text itself.
#
# Set false to record orientation without rewriting any image.
ROTATION_CORRECTION_ENABLED = (
    os.environ.get("ROTATION_CORRECTION_ENABLED") or "true"
).strip().casefold() in {"1", "true", "yes", "on"}

# Largest tilt, in degrees either way, applied to the saved page. A larger reading is
# stored in tilt_angle as measured and the page is straightened by this much only
# (2026-12-06, user: capped, not skipped; was: recorded, not applied).
MAX_TILT_TO_APPLY = float(os.environ.get("MAX_TILT_TO_APPLY") or "5.0")


def _flag(name: str, default: bool) -> bool:
    raw = (os.environ.get(name) or "").strip().casefold()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


# Which database the results go to (2026-11-07, user): postgres (today) | cosmos | both.
# both = write to Postgres and Cosmos, read from Postgres (the side-by-side week before the
# switch). Built 2026-11-07: cosmos runs on Cosmos; both reads and writes Postgres and copies
# every write to Cosmos (common/db/cosmos_store.MirrorStore).
DB_BACKENDS = ("postgres", "cosmos", "both")


def _db_backend() -> str:
    raw = (os.environ.get("DB_BACKEND") or "postgres").strip().casefold()
    if raw not in DB_BACKENDS:
        raise ValueError(f"DB_BACKEND={raw!r}: use one of {', '.join(DB_BACKENDS)}")
    return raw


DB_BACKEND = _db_backend()
# The store reads come from: cosmos, or postgres (also for "both", which copies writes to Cosmos).
DB_BACKEND_ACTIVE = "cosmos" if DB_BACKEND == "cosmos" else "postgres"

# Phase 4 (docs/specials/PLATFORM_PLAN.md §4.3): how /run and /batch-run do the work.
# inline = in the API process (BackgroundTasks, as before); queue = one Service Bus message
# per chart (session = chart name), processed by `python -m apps.worker.queue_worker`.
RUN_MODES = ("inline", "queue")


def _run_mode() -> str:
    raw = (os.environ.get("RUN_MODE") or "inline").strip().casefold()
    if raw not in RUN_MODES:
        raise ValueError(f"RUN_MODE={raw!r}: use one of {', '.join(RUN_MODES)}")
    return raw


RUN_MODE = _run_mode()
SERVICEBUS_CONNECTION_STRING = (os.environ.get("SERVICEBUS_CONNECTION_STRING") or "").strip()
SERVICEBUS_QUEUE = (os.environ.get("SERVICEBUS_QUEUE") or "chart-runs").strip()
# Large charts on their own queue (2026-11-19, user: big charts were blocking the others).
# Set: a chart with more than LARGE_CHART_PAGES pages is queued there, and only the
# worker-large service reads it. Empty: every chart goes to SERVICEBUS_QUEUE, as before.
SERVICEBUS_QUEUE_LARGE = (os.environ.get("SERVICEBUS_QUEUE_LARGE") or "").strip()
# A key made for one queue (its connection string ends ";EntityPath=<queue>") reaches only that
# queue. When SERVICEBUS_CONNECTION_STRING is such a key for SERVICEBUS_QUEUE, give the large
# queue its own here (2026-11-19). Empty: the large queue uses SERVICEBUS_CONNECTION_STRING
# (a namespace-level key, no EntityPath, reaches both).
SERVICEBUS_CONNECTION_STRING_LARGE = (os.environ.get("SERVICEBUS_CONNECTION_STRING_LARGE") or "").strip()
LARGE_CHART_PAGES = int((os.environ.get("LARGE_CHART_PAGES") or "100").strip() or 100)
# One-way spill-over (2026-11-24, user: "small charts can go to the large queue but large not to
# small"). Set only on the worker-large service (docker-compose.yml, = SERVICEBUS_QUEUE): when its
# own queue has no chart waiting, it takes the next one from this queue, and checks its own first
# again after every chart. Normal workers leave it empty and never read the large queue.
SERVICEBUS_QUEUE_SPARE = (os.environ.get("SERVICEBUS_QUEUE_SPARE") or "").strip()
# Emergency lane (2026-12-26, user: "an emergency queue chart-fast-lane ... if I send using a key it runs
# through that, else that queue is always free"). A POST with header X-Urgent-Key = URGENT_API_KEY puts its
# charts on SERVICEBUS_QUEUE_URGENT (sessions on, like chart-runs). Every worker checks it first, before its own
# queue, waiting URGENT_WAIT_SECONDS. Empty (either): no urgent lane, the header is refused.
SERVICEBUS_QUEUE_URGENT = (os.environ.get("SERVICEBUS_QUEUE_URGENT") or "").strip()
# The fast lane's own key (2026-12-29, user): a Send + Listen policy on SERVICEBUS_QUEUE_URGENT (its connection
# string ends ";EntityPath=<urgent queue>"). Empty: the fast lane uses SERVICEBUS_CONNECTION_STRING, which then
# must be a namespace-level key (no EntityPath).
SERVICEBUS_CONNECTION_STRING_URGENT = (os.environ.get("SERVICEBUS_CONNECTION_STRING_URGENT") or "").strip()
URGENT_API_KEY = (os.environ.get("URGENT_API_KEY") or "").strip()
URGENT_WAIT_SECONDS = float(os.environ.get("URGENT_WAIT_SECONDS") or "1")
# A chart can take longer than one 5-minute message lock: the worker renews it up to this long.
WORKER_LOCK_RENEW_HOURS = float(os.environ.get("WORKER_LOCK_RENEW_HOURS") or "6")
# X-API-Key on every POST, only when both are set (review-ui's Playground does not send it yet).
ORCHESTRATOR_API_KEY = (os.environ.get("ORCHESTRATOR_API_KEY") or "").strip()
API_KEY_REQUIRED = _flag("API_KEY_REQUIRED", False)
# 2026-12-31 (user: client DevOps review, "only in AKS"): with the key required, reads (GET) need it too -- every route
# but /health, /ready and Swagger. Off by default (the VM keeps reads open); the AKS orchestrator's env turns it on.
API_KEY_ON_READS = _flag("API_KEY_ON_READS", False)


# When true, ocr_prelim / ocr_final1 / ocr_final2 reuse existing artifacts if
# the chart's *output folder* ``ocr/`` (or workspace ``ocr/``) already has
# usable files (re-hydrated into ocr_results), OR if ocr_results already has
# rows (materialized back into the three ocr/ files). If neither is available,
# SKIP_OCR is ignored and OCR runs normally. force=True always re-OCRs.
# With skip_ocr + force=False, quality is refreshed, OCR engines are reused
# (gate-delta may reopen a page if artifacts are missing or rotation/HW flipped),
# and every other stage is force-re-run (blank/junk, headers, member, DOS, …).
SKIP_OCR = _flag("SKIP_OCR", False)

# Batch: charts with MORE than this many pages run one at a time — never two
# together, whatever else is left. Smaller charts use the normal worker pool.
# Override with LARGE_CHART_MIN_PAGES.
LARGE_CHART_MIN_PAGES = int(os.environ.get("LARGE_CHART_MIN_PAGES") or "500")


# Writes every DOS candidate with its features and score to
# <chart>/debug/<chart>_dos_candidates.csv. debug/ is never exported.
DOS_DEBUG = _flag("DOS_DEBUG", False)

# Writes the evidence behind every page type (per-family scores, keyword hits
# with role and band) to <chart>/debug/<chart>_page_classify_evidence.csv.
PAGE_CLASSIFY_DEBUG = _flag("PAGE_CLASSIFY_DEBUG", False)

# Writes one evidence record per visit (findings by tier, negatives that fired,
# contenders) to <chart>/debug/<chart>_encounter_evidence.csv.
ENCOUNTER_DEBUG = _flag("ENCOUNTER_DEBUG", False)

# Writes every key/value hit, accepted or not, to <chart>/debug/<chart>_kv.json.
# debug/ is never exported.
KV_DEBUG = _flag("KV_DEBUG", False)

# 2026-11-29 (user): also write the chart's staging/ folder (blank_junk.json, readability.json,
# continuity.json, page_classification.json, ...) out with the chart, to blob or local
# (apps/worker/jobs/export_chart.py; read through common/staging_files.staging_debug).
STAGING_DEBUG = _flag("STAGING_DEBUG", False)


# --- Member verification ----------------------------------------------------
# GLiNER (the NER layer) is on by default: member verification reads names off
# the page with it. It needs the checkpoints under models/ner/ (the key/value
# extraction loads the same one). Without them the member stage logs it and
# runs the rule pass only — no page can be wrong_member, so no document can be
# Rejected — and /health says member_ner.ready=false. See
# modules/member/engine.py.
MEMBER_NER_ENABLED = _flag("MEMBER_NER_ENABLED", True)

# 2026-12-06 (user; Imaging Pipeline Overview stage 9): the one LLM stage (modules/llm_assist). Each
# stage flags only its very bad, unsure pages (staging/llm_flags.csv); the LLM stage asks each
# flagged page once, with every flagged question whose switch is on. LLM_ENABLED is the master;
# then LLM_READABILITY (Q1), BLANK_JUNK_LLM (B1 / B2), LLM_DOS (D1-D5), LLM_MEMBER (M1-M3) and
# LLM_PROVIDER (P1-P4), LLM_PAGE_TYPE (T1-T2). A switched-off flag stays Extracted and is listed for review (data only).
LLM_ENABLED = _flag("LLM_ENABLED", True)
LLM_READABILITY = _flag("LLM_READABILITY", True)
BLANK_JUNK_LLM = _flag("BLANK_JUNK_LLM", False)
LLM_DOS = _flag("LLM_DOS", True)
LLM_MEMBER = _flag("LLM_MEMBER", True)
LLM_PROVIDER = _flag("LLM_PROVIDER", True)
# 2026-12-08 (user): page classification (T1-T2), the page and the page before it.
LLM_PAGE_TYPE = _flag("LLM_PAGE_TYPE", True)
# 2026-12-06 (user; Overview stage 2): the rotation LLM, asked in the rotation stage for R1 pages
# (the readers disagree and the reading check is weak); its turn is final.
LLM_ROTATION = _flag("LLM_ROTATION", True)
# LLM_CONTINUITY removed 2026-12-20 (user's LLM design: "Continuity uses no LLM").
# 2026-12-19 (user: "Duplicates: logic and LLM calls"): the dicey duplicate pairs (DU1-DU6, call group 9). Off: they end No.
LLM_DUPLICATES = _flag("LLM_DUPLICATES", True)
# 2026-12-05 (user): where duplicate pages are found. continuity (default): once, after continuity
# has grouped the documents (modules/continuity/dup_check.py; the date-of-service block uses the
# documents' Final DOS directly); blank_junk: the old way, in blank / junk pass 1 (exact copies
# within 3 pages) and pass 2 (every rule), continuity applying the date-of-service block after.
DUPLICATE_CHECK_AT = (os.environ.get("DUPLICATE_CHECK_AT") or "continuity").strip().lower()
AZURE_OPENAI_ENDPOINT = (os.environ.get("AZURE_OPENAI_ENDPOINT") or "").strip()
AZURE_OPENAI_KEY = (os.environ.get("AZURE_OPENAI_KEY") or "").strip()
AZURE_OPENAI_DEPLOYMENT = (os.environ.get("AZURE_OPENAI_DEPLOYMENT") or "").strip()
AZURE_OPENAI_API_VERSION = (os.environ.get("AZURE_OPENAI_API_VERSION") or "2025-04-01-preview").strip()
# GPT-5 / o-series deployments only: minimal | low | medium | high. GPT-6+ (gpt-6-luna) takes none | low | medium |
# high | xhigh; "minimal" is sent to it as "none" (llm_judge.effort_for, 2026-12-20).
AZURE_OPENAI_REASONING_EFFORT = (os.environ.get("AZURE_OPENAI_REASONING_EFFORT") or "minimal").strip()
MEMBER_NER_MODEL_ID = (
    os.environ.get("MEMBER_NER_MODEL_ID") or "gliner_medium"
).strip()
MEMBER_NER_MODELS_PATH = os.environ.get("MEMBER_NER_MODELS_PATH") or ""

# Stage concurrency: pages processed in parallel within one stage. OCR stages
# are IO/CPU bound per page and independent, so this is the main throughput
# lever. Keep STAGE_WORKERS <= DB_POOL_MAX.
STAGE_WORKERS = int(os.environ.get("STAGE_WORKERS") or "4")
# Docling + Torch RapidOCR is not safe/fast under heavy fan-out — default 1.
DOCLING_WORKERS = int(os.environ.get("DOCLING_WORKERS") or "1")
# Per-page wall clock for Docling; on timeout/empty content final1 falls back
# to RapidOCR-onnx so the rest of the chain is not blocked forever.
# 90s default: ACCURATE+cell-matching was measured at ~778s/page on large TIFFs.
DOCLING_PAGE_TIMEOUT_SECONDS = float(
    os.environ.get("DOCLING_PAGE_TIMEOUT_SECONDS") or "90"
)
# Final1 section_headers JSON: keep only candidates ≥ threshold similar to a
# known clinical header (MiniLM when sentence-transformers is installed).
SECTION_HEADER_SEMANTIC_ENABLED = _flag("SECTION_HEADER_SEMANTIC_ENABLED", True)
SECTION_HEADER_SEMANTIC_THRESHOLD = float(
    os.environ.get("SECTION_HEADER_SEMANTIC_THRESHOLD") or "0.90"
)
SECTION_HEADER_MINILM_MODEL = (
    os.environ.get("SECTION_HEADER_MINILM_MODEL")
    or "sentence-transformers/all-MiniLM-L6-v2"
).strip()
# Charts processed concurrently inside one /batch call. Default 4 so a drop of
# small charts saturates the box; set 1 to restore serial behaviour.
# Invariant: BATCH_WORKERS × STAGE_WORKERS + BATCH_POOL_HEADROOM ≤ DB_POOL_MAX.
BATCH_WORKERS = int(os.environ.get("BATCH_WORKERS") or "4")
BATCH_POOL_HEADROOM = int(os.environ.get("BATCH_POOL_HEADROOM") or "2")

TESSERACT_CMD = (os.environ.get("TESSERACT_CMD") or "").strip() or None
# Stage 1 (orientation OSD + readability reads): seconds before one Tesseract
# call is abandoned as "no answer", so one bad image cannot hang a chart.
ROTATION_TESSERACT_TIMEOUT = float(os.environ.get("ROTATION_TESSERACT_TIMEOUT") or "30")


def _path_under_core(raw: str | None, default_rel: str) -> Path:
    """Resolve a path relative to core-pipeline/ (where config.py lives).

    Absolute paths and ``~/…`` are accepted as-is. Relative values like
    ``models/hw/….pth`` are always from ``CORE_ROOT``, not the process cwd.
    """
    value = (raw or "").strip() or default_rel
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = CORE_ROOT / path
    return path.resolve()


# ConvNeXt HW weights (not pip-installable). Place the .pth under models/hw/.
# Preferred: handwritten_printed_convnext_tiny.pth; optional prior weights as *_backup.pth.
HW_MODEL_PATH = _path_under_core(
    os.environ.get("HW_MODEL_PATH"),
    "models/hw/handwritten_printed_convnext_tiny.pth",
)
# RapidOCR torch models for Docling final1 (download separately — not on PyPI).
# Expected files: PP-OCRv6_det_small.pth, PP-OCRv6_rec_small.pth,
# ch_ptocr_mobile_v2.0_cls_mobile.pth, ppocrv6_dict.txt
RAPID_MODELS_DIR = _path_under_core(
    os.environ.get("RAPID_MODELS_DIR"),
    "models/rapidocr",
)
# Docling layout + table models. Fetched once, before the per-page timer.
DOCLING_ARTIFACTS_DIR = _path_under_core(
    os.environ.get("DOCLING_ARTIFACTS_DIR"),
    "models/docling",
)
# Local MiniLM checkout for section-header filtering. Preferred over Hub id
# when the directory exists. Download:
#   python -m modules.ocr.section_header_match --download
SECTION_HEADER_MINILM_PATH = _path_under_core(
    os.environ.get("SECTION_HEADER_MINILM_PATH"),
    "models/semantic-model",
)
# Blank/junk model directory, relative to core-pipeline/ like the other weight
# paths. bert/ holds DistilBERT; default.json its version. Missing bert/ ⇒ the
# vote runs on keywords alone.
BLANK_JUNK_MODEL_DIR = _path_under_core(
    os.environ.get("BLANK_JUNK_MODEL_DIR"),
    "models/blank-junk",
)
# Page-leaf model (training/bert-training-leaf/train_leaf.py: encoder/, heads.pt,
# label_space.json with kind "leaf"): one class per whole path L1 > L2 > L3; with the keyword
# canon (resources/canon/page_keywords.json) it decides page_type / page_subtype
# (modules/page_classify/leaf.py). Missing folder, or no transformers / torch: the keywords
# decide alone.
PAGE_LEAF_MODEL_DIR = _path_under_core(
    os.environ.get("PAGE_LEAF_MODEL_DIR"),
    "models/page-family/page-leaf",
)
# Continuity runs one way (2026-12-05, user: "make the ML model or hybrid as default, remove any options
# like shadow"): the hybrid -- the rules score every meeting point, the clue model (with the text model)
# decides it, the fixed rules apply after the model. No CONTINUITY_MODE. A missing model folder: the rules
# decide, and /health and continuity.json say so.
CONTINUITY_MODEL_DIR = _path_under_core(
    os.environ.get("CONTINUITY_MODEL_DIR"),
    "models/continuity/clue_model",
)
# Main / Additional by the main sign (2026-12-07): the note-end model pn_sections asks when its
# rules are not sure (modules/continuity/ml/note_end.py). No model on disk = rules only.
NOTE_END_MODEL_DIR = _path_under_core(
    os.environ.get("NOTE_END_MODEL_DIR"),
    "models/continuity/note_end_model",
)
# The page-pair text model (Bio_ClinicalBERT, ONNX on CPU; training/continuity/text-model): p_break
# for continuity's clue model. Missing: those clues are NaN.
TEXT_MODEL_DIR = _path_under_core(
    os.environ.get("TEXT_MODEL_DIR"),
    "models/continuity/text_model",
)
# Page sequencing (2026-12-16, user): the trained v9 model (modules/sequencing_v9) orders the Main pages. Its folder:
# model.joblib + seam/ (or the training machine's v9/model.joblib + seam/). Missing: the scan order is kept and the
# stage's summary says why.
SEQUENCING_MODEL_DIR = _path_under_core(
    os.environ.get("SEQUENCING_MODEL_DIR"),
    "models/sequencing/v9",
)
# Encounter model (folder written by training/bert-training-encounter/train_encounter.py:
# encoder/, head.pt, label_space.json). Run per page in the page-type stage; continuity decides
# each document from the answers (2026-12-06). Missing folder, or no transformers / torch: the
# family default (Progress Note: Outpatient F2F at 0.40).
ENCOUNTER_MODEL_DIR = _path_under_core(
    os.environ.get("ENCOUNTER_MODEL_DIR"),
    "models/encounter",
)
# Key/value extraction weights (modules/extraction). The ranker version is
# pinned: a different version changes the member, DOS and page-number values
# the later stages read. GLiNER and Heron are downloaded beside it.
# v004 is the standalone tool's split layout: models/kv-extraction/KV_v004/ and
# models/kv-extraction/Heading_v004/. When v004 is not on disk, v002 (files
# directly in models/kv-extraction) runs instead; the staged JSON and /health
# name the version that actually ran.
EXTRACTION_MODEL_VERSION = "v004"
EXTRACTION_FALLBACK_VERSION = "v002"
EXTRACTION_MODELS_ROOT = _path_under_core(
    os.environ.get("EXTRACTION_MODELS_ROOT"),
    "models",
)
EXTRACTION_DATA_ROOT = _path_under_core(
    os.environ.get("EXTRACTION_DATA_ROOT"),
    "data/extraction",
)

IMAGE_SUFFIXES = {
    ".bmp", ".dib", ".gif", ".j2k", ".jfif", ".jp2", ".jpe", ".jpeg", ".jpg",
    ".pbm", ".pgm", ".png", ".pnm", ".ppm", ".tif", ".tiff", ".webp",
}

API_HOST = os.environ.get("API_HOST", "0.0.0.0")
API_PORT = int(os.environ.get("API_PORT") or "8001")
RUN_PIPELINE_INLINE = (os.environ.get("RUN_PIPELINE_INLINE") or "true").lower() in {
    "1", "true", "yes", "on",
}


def chart_dir(chart_name: str) -> Path:
    return DATA_ROOT / chart_name


def pages_dir(chart_name: str) -> Path:
    return chart_dir(chart_name) / "pages"


def ocr_dir(chart_name: str) -> Path:
    return chart_dir(chart_name) / "ocr"


def imaging_dir(chart_name: str) -> Path:
    return chart_dir(chart_name) / "imaging"


def staging_dir(chart_name: str) -> Path:
    """Staged results for one chart: ``staging/extraction.json`` (key/value extraction) and ``staging/blank_junk.json`` (blank/junk votes).

    Member verification, date of service and page sequencing read it. It stays
    on disk after the chart finishes so provider name and e-signature, which
    have no result table, can still be inspected.
    """
    return chart_dir(chart_name) / "staging"


def corrected_pages_dir(chart_name: str) -> Path:
    """Rotation/mirror/tilt-corrected page images, written by stage 1.

    Sparse on purpose: only a page whose turn, flip or tilt survived stage 1's
    readability checks is written here, so the folder's contents are exactly
    the pages that were changed. Stage 1 removes a page's earlier file before
    deciding, so a correction that has since been undone does not linger.
    """
    return chart_dir(chart_name) / "corrected-pages"


_TIFF_SUFFIXES = {".tif", ".tiff"}


def corrected_page_filename(page_name: str) -> str:
    """Filename under corrected-pages/ — a corrected TIFF becomes ``.jpg``."""
    path = Path(page_name)
    if path.suffix.lower() in _TIFF_SUFFIXES:
        return f"{path.stem}.jpg"
    return page_name


def page_image_path(chart_name: str, page_name: str) -> Path:
    """The image a stage should actually read: corrected if one exists.

    Every stage that opens a page image goes through here, so "use the
    corrected page when there is one" is a single rule rather than four copies
    of the same `if`. Pages needing no correction fall through to pages/, which
    is also what happens for a chart processed before corrections existed.

    A corrected TIFF original is ``corrected-pages/{stem}.jpg``.
    """
    cdir = corrected_pages_dir(chart_name)
    preferred = cdir / corrected_page_filename(page_name)
    if preferred.is_file():
        return preferred
    same_name = cdir / page_name
    if same_name.is_file():
        return same_name
    return pages_dir(chart_name) / page_name


def page_image_source(chart_name: str, page_name: str) -> tuple[bool, str]:
    """``(use_corrected, chart-relative image_path)`` matching ``page_image_path``.

    Paths use forward slashes: ``pages/1.jpg`` or ``corrected-pages/1.jpg``.
    """
    path = page_image_path(chart_name, page_name)
    root = chart_dir(chart_name)
    try:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        rel = f"pages/{page_name}"
    use_corrected = rel.startswith("corrected-pages/")
    return use_corrected, rel


def ensure_chart_dirs(chart_name: str) -> Path:
    root = chart_dir(chart_name)
    for sub in ("pages", "ocr", "imaging", "corrected-pages"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


# The member NER package reads these from the environment at import time.
os.environ.setdefault("MEMBER_NER_ENABLED", "true" if MEMBER_NER_ENABLED else "false")
os.environ.setdefault("MEMBER_NER_MODEL_ID", MEMBER_NER_MODEL_ID)
if MEMBER_NER_MODELS_PATH:
    os.environ.setdefault("MEMBER_NER_MODELS_PATH", MEMBER_NER_MODELS_PATH)
