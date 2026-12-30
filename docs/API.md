# How to run

Two services, started separately. They share only Postgres and Azure Blob, and they do not call each other. `core-pipeline/outputs/charts` is core-pipeline's scratch space; review-ui never reads it. Running it all on the Mac: [§4](#4-running-on-this-mac).

| Service | Command | URL |
|---|---|---|
| core-pipeline | uvicorn on port 8001 | http://localhost:8001/docs |
| review-ui API | uvicorn on port 8002 | http://localhost:8002/docs |
| review-ui web | `npm run dev` | http://localhost:5174 |

On Windows (Command Prompt) use `py -3.12`, `.venv\Scripts\activate.bat`, `curl`, and `set "NAME=value"`. In a JSON body, write each `"` as `\"`.

---

## 1. Setting up the environment

Install Python 3.12 (not 3.13+), Tesseract, `psql`, and Node 20+. On Windows, set `TESSERACT_CMD` in `core-pipeline/.env` to the full path of `tesseract.exe`.

```bash
# core-pipeline
cd core-pipeline
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-basic.txt
pip install -r requirements-models.txt
cp .env.example .env
```

`requirements-basic.txt` is the API, database, and OCR fallback. `requirements-models.txt` is Docling, MiniLM, GLiNER, and the key/value ranker. Set `DATABASE_URL` in `.env`. Paths in that file are relative to `core-pipeline/`.

```bash
# review-ui
cd review-ui/backend
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp ../.env.example ../.env
```

Apply the schema once. `schema/schema.sql` is the whole database (Part 1 implemented, Part 2 not yet). An existing database is upgraded with `schema/migrate.sql` (safe to re-run); to start over instead, dump it, then `schema/tools/clear_schema.sql`, then `schema.sql`.

```bash
psql "$DATABASE_URL" -f schema/schema.sql
psql "$DATABASE_URL" -c "SELECT stage_name, pass_no, seq FROM pipeline_stage ORDER BY seq;"
```

Expect 17 phase-1 rows (rotation, ocr_quality … llm_assist, imaging_final). An empty `pipeline_stage` makes `/ready` return 503.

### Optional Azure services

Azure Blob and Document Intelligence are optional. Leave them unset and the matching stage records that it ran without them (`GET /health` names the gap). The DOS stage uses no LLM.

---

## 2. Downloading models

Weights are not installed by pip. They live under `core-pipeline/models/`. Run the commands from `core-pipeline` with the virtualenv active.

### Downloaded by command

```bash
cd core-pipeline && source .venv/bin/activate

# Section headers — sentence-transformers/all-MiniLM-L6-v2 → models/semantic-model
python -m modules.ocr.section_header_match --download

# Heading detector → models/layout_heron. GLiNER is the member NER checkpoint.
python -m modules.extraction.util.model_setup

# Member NER, also used by key/value extraction. Folder is
# models/ner/<catalog folder for MEMBER_NER_MODEL_ID>.
python -m modules.member.extractors.ner_based.model_downloader

# Final OCR 1 — four RapidOCR files → models/rapidocr
mkdir -p models/rapidocr
BASE=https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.9.2
curl -fL -o models/rapidocr/PP-OCRv6_det_small.pth "$BASE/torch/PP-OCRv6/det/PP-OCRv6_det_small.pth"
curl -fL -o models/rapidocr/PP-OCRv6_rec_small.pth "$BASE/torch/PP-OCRv6/rec/PP-OCRv6_rec_small.pth"
curl -fL -o models/rapidocr/ch_ptocr_mobile_v2.0_cls_mobile.pth "$BASE/torch/PP-OCRv4/cls/ch_ptocr_mobile_v2.0_cls_mobile.pth"
curl -fL -o models/rapidocr/ppocrv6_dict.txt "$BASE/paddle/PP-OCRv6/rec/PP-OCRv6_rec_small/ppocrv6_dict.txt"
```

The first Docling run also pulls Docling’s own layout weights into the Hugging Face cache. Final OCR 2 is Azure Document Intelligence, so that is an API key, not a file.

`MEMBER_NER_ENABLED` defaults to `true`; put the checkpoints in `models/ner/`. Without them (or with it set to `false`) the member stage runs rules-only and no chart can be rejected.

### Copied in by hand

These are not fetched by the commands above, and they are not baked into the Docker image. Copy the folders into `core-pipeline/models/` on the machine that runs the API. Compose mounts that directory (`MODELS_HOST_PATH`).

| Folder | Files | Used for |
|---|---|---|
| `models/hw/` | `handwritten_printed_convnext_tiny.pth`, `metadata.json`. Optional: `handwritten_printed_convnext_tiny_backup.pth`, `image_type_classification.pkl` | Handwriting and rotation. Missing `.pth` falls back to the `.pkl`. |
| `models/kv-extraction/` | `manifest.json`, `thresholds.json`, `features.json`, and the `ranker_*.txt` files sitting in this folder (version v002) | Key/value ranker. Member, DOS, and page number read its picks. |
| `models/blank-junk/` | `bert/` (DistilBERT), `default.json` | Blank and junk: DistilBERT is one of the two voters. Missing folder, or no torch / transformers, means the vote runs on keywords alone (`/health` says `engine: keywords`). |
| `models/page-family/page-leaf/` | `encoder/`, `heads.pt`, `label_space.json` from `training/bert-training-leaf/train_leaf.py` | The page classifier's model (one leaf L1 > L2 > L3, specialty), with the keyword canon `resources/canon/page_keywords.json`. Missing folder or no transformers / torch: the keywords decide alone (`/health` → `page_leaf_model`). The page-axes model and its cascade were removed on 2026-11-22. |
| `models/continuity/clue_model/` | `model.txt`, `calibration.json`, `settings.json`, `run_card.json` from `training/continuity/clue-model/train.py` (copied onto each host; not in git since 2026-11-24) | Continuity clue model (always on, no mode since 2026-12-05: the rules score, the model decides; its disagreements with the rules go to `staging/continuity.json` -> `model_check`). Missing: rules only. |
| `models/continuity/text_model/` | `model.int8.onnx` (109 MB), `tokenizer/`, `label_space.json` from `training/continuity/text-model` (Colab) | Page-pair text model: `p_break` for continuity. Missing: those clues are empty. |
| `models/sequencing/v9/` | `model.joblib` and `seam/` (`config.json`, the tokenizer files, `model.safetensors`, `seam_meta.json`) from the v9 sequencing training (copied onto each host; not in git) | Page sequencing (`SEQUENCING_MODEL_DIR`, 2026-12-16: the only sequencing). Missing: the scan order is kept, `/health` `sequencing.ready=false`. |

### From Blob instead of by hand (phase 8)

Models (and, optionally, the keyword canon) can be published once to the Blob container
`imaging-models` and fetched by every host. Layout: `manifest.json` (live version + SHA-256
and size of every file), `models/<name>/<version>/…`, `canon/<version>/*.json`. Same
storage account and credentials as `AZURE_STORAGE_*`. Code: `core-pipeline/common/resources.py`.

| Setting (`core-pipeline/.env`, section 15) | Default | Meaning |
|---|---|---|
| `RESOURCES_FROM_BLOB` | `false` | `true`: at API start (`serve`) and before CLI `run` / `batch-run`, download every file that is missing or differs from `manifest.json` into `core-pipeline/models/<name>/` |
| `RESOURCES_CONTAINER` | `imaging-models` | Container holding the manifest |
| `RESOURCES_MODELS` | blank = all | Comma list of model names to fetch on this host |
| `RESOURCES_CANON_FROM_BLOB` | `false` | `true`: also overwrite `core-pipeline/resources/canon/` with the published canon. `false` keeps the git copy |

Each file is downloaded to a temporary file, checked against the manifest's SHA-256 and size,
and only then moved into place; a mismatch is refused and the old file kept. Unchanged files
are not downloaded again (hashes are cached in `models/.resources-state.json`). If Blob cannot
be reached the API starts with what is on disk and `/health` → `resources` says
`reachable: false`. A new model version takes effect on the next restart. The first start on an
empty host downloads everything (about 3 GB) before the API answers.

Publish (from the Mac or the Windows laptop, never from a worker). `._*`, `.DS_Store` and
`__pycache__` are skipped; the manifest write is conditional on its etag, so two publishers
never overwrite each other:

```bash
# macOS / Ubuntu VM
cd core-pipeline && source .venv/bin/activate
python ../utilities/publish_resources.py --model sequencing --version v2 --dry-run   # list only
python ../utilities/publish_resources.py --model sequencing --version v2
python ../utilities/publish_resources.py --model page-family --version v4 --from /data/page-family
python ../utilities/publish_resources.py --canon --version 2026-11-08a
python ../utilities/publish_resources.py --list
python -m common.resources sync --model sequencing          # pull now, into models/
python -m common.resources sync --dest /tmp/check           # pull into another folder
```

```bat
:: Windows (Command Prompt)
cd core-pipeline && .venv\Scripts\activate.bat
python ..\utilities\publish_resources.py --model sequencing --version v2 --dry-run
python ..\utilities\publish_resources.py --model sequencing --version v2
python ..\utilities\publish_resources.py --model page-family --version v4 --from C:\data\page-family
python ..\utilities\publish_resources.py --canon --version 2026-11-08a
python ..\utilities\publish_resources.py --list
python -m common.resources sync --model sequencing
python -m common.resources sync --dest C:\temp\check
```

Rolling back: publish the old folder again (any version name); the manifest points at the
last one published.

---

## 3. Starting uvicorn

Three terminals.

```bash
# 1. Pipeline API — http://localhost:8001/docs
cd core-pipeline && source .venv/bin/activate
uvicorn apps.orchestrator_api.main:app --host 0.0.0.0 --port 8001
```

```bash
# 2. Review API — http://localhost:8002/docs
cd review-ui/backend && source .venv/bin/activate
uvicorn app.main:app --host 127.0.0.1 --port 8002 --reload
```

```bash
# 3. Review web — http://localhost:5174
cd review-ui/frontend && npm install && npm run dev
```


```bash
curl -fsS localhost:8001/health
curl -fsS localhost:8001/ready
```

`/ready` stays 503 until Postgres is reachable and `pipeline_stage` has rows. `/health` says which model folders are missing.

Run one local chart (the folder name is the chart name):

```bash
curl -X POST localhost:8001/api/charts/run -H 'Content-Type: application/json' \
  -d '{"input_type":"local","input_path":"/path/to/inbox","chart_name":"53688890"}'
```

That returns 202. Poll `GET /api/charts/{chart_id}`. `skip_ocr: true` reuses OCR already on disk. Stage 5 (Azure Document Intelligence) is billed per page.

---

## 4. Running on this Mac

The one-time setup in §1–§2 is already done on this Mac: Python 3.12 venvs, Tesseract 5.5 and `psql` from Homebrew, models under `core-pipeline/models/`, and `.env` files pointing at the shared Postgres. Every day, start the three processes, each in its own terminal:

```bash
REPO="/Volumes/Extreme SSD/Advantmed/advantmed-imaging-pipeline"   # set this in each terminal

# Terminal 1 — pipeline API, http://localhost:8001/docs (logs: core-pipeline/logs/core-pipeline.log)
cd "$REPO/core-pipeline" && source .venv/bin/activate && uvicorn apps.orchestrator_api.main:app --host 0.0.0.0 --port 8001

# Terminal 2 — review API, http://localhost:8002/docs
cd "$REPO/review-ui/backend" && source .venv/bin/activate && uvicorn app.main:app --host 127.0.0.1 --port 8002 --reload

# Terminal 3 — review web, http://localhost:5174
cd "$REPO/review-ui/frontend" && npm run dev

# Terminal 4 — only with RUN_MODE=queue in core-pipeline/.env (charts run here, from Service Bus)
cd "$REPO/core-pipeline" && source .venv/bin/activate && python -m apps.worker.queue_worker
```

Check that they are up: `curl -fsS localhost:8001/ready` should answer without an error, then open http://localhost:5174. Stop a process with Ctrl+C in its terminal. Docker is not needed on the Mac.

### Run charts from a folder on the Mac

The folder name is the chart name. Pages are copied in, never moved. Results go to the database, and the working files to `core-pipeline/outputs/charts/<chart>`, which is deleted after 7 days without a run.

```bash
# one chart
curl -X POST localhost:8001/api/charts/run -H 'Content-Type: application/json' \
  -d '{"input_type":"local","input_path":"/Volumes/Extreme SSD/Advantmed/Training/Test Charts","chart_name":"22217239_25539465"}'

# every chart in the folder
curl -X POST localhost:8001/api/charts/batch-run -H 'Content-Type: application/json' \
  -d '{"input_type":"local","input_path":"/Volumes/Extreme SSD/Advantmed/Training/Test Charts"}'
```

### Run charts through Blob (as the VM does)

This needs `AZURE_STORAGE_ACCOUNT_NAME` in `core-pipeline/.env`. With `AZURE_STORAGE_AUTH=entra`, the first call opens a browser to sign in.

```bash
cd "$REPO/core-pipeline" && source .venv/bin/activate

# 1. upload: <folder>/<chart>/*.jpg -> raw_input/Batch1/Run1/<chart>/ (add --dry-run to only list)
python ../utilities/upload_charts_to_blob.py "/Volumes/Extreme SSD/Advantmed/Training/Test Charts" \
  --prefix raw_input/Batch1/Run1

# 2. run: results to Processed/Batch1/Run1/<chart>/
curl -X POST localhost:8001/api/charts/batch-run -H 'Content-Type: application/json' \
  -d '{"input_type":"blob","container_name":"imaging-pipeline","input_path":"raw_input/Batch1/Run1",
       "output_path":"Processed/Batch1/Run1"}'
```

Blob paths are case-sensitive: `raw_input` and `Raw_Input` are different folders.

### Watch and re-run

```bash
curl -s localhost:8001/api/charts/by-name/22217239_25539465 | python3 -m json.tool   # progress
tail -f "$REPO/core-pipeline/logs/core-pipeline.log"
cd "$REPO/core-pipeline" && source .venv/bin/activate && python cli.py usage --days 7
```

To run again without paying for OCR again, add `"skip_ocr": true`. To run one stage only, add `"only": ["dos_extract"]`.

### Run every chart with a tag: `POST /api/charts/batch-run-tag` (2026-11-21)

Every chart carrying the tag(s) in `chart_list.tags` (set with `utilities/tag_chart.py`), across
runs and batches. Each chart is read from the Blob folder it was read from before and written to
its own Processed folder (recorded on the chart), so there is no `input_path` / `output_path`.

| Field | Default | Meaning |
|---|---|---|
| `tags` | required | one tag or several (list, or a comma-separated string), case-insensitive |
| `match` | `any` | `any`: charts with any of the tags; `all`: charts with every one |
| `skip_ocr` | `false` | reuse OCR (no new Azure charge except pages that now need Doc Intel and have none) |
| `skip_completed` / `only_completed` / `min_run_date` | | as batch-run |
| `only` / `run_through` | | as batch-run |
| `sample` | all | at most N of the tagged charts |
| `skip_page_download` | `true` | as batch-run |

```bash
curl -X POST localhost:8001/api/charts/batch-run-tag -H 'Content-Type: application/json' \
  -d '{"tags":["Pilot-Nov"],"skip_ocr":true}'
```

The reply lists `charts_found`, `charts_queued`, the source folders (`sources`), the charts
skipped as finished, and `charts_no_source` (a chart run from a local folder has no recorded Blob
source and is not run). Queue mode: one message per chart (the large-chart queue still applies);
inline mode: the charts run one after another in the background. 404 when no chart has the tag.

review-ui's Playground has the same as **Tag Run** (2026-11-22, admins): tick the tags, Any / All,
Skip OCR, Skip completed; the matching charts are listed before the run, at most 10 per run as
every Playground run.

### Run every chart in a cluster: `POST /api/charts/batch-run-cluster` (2026-12-09)

As batch-run-tag, with `clusters` (one or several, list or comma-separated, case-insensitive;
`chart_list.chart_cluster`) in place of `tags` / `match`. 404 when no chart is in the cluster.
review-ui's Playground has it as **Cluster Run** (admins, at most 10 charts per run).

Command Prompt (cmd.exe):

```
curl.exe -X POST localhost:8001/api/charts/batch-run-cluster -H "Content-Type: application/json" -d "{\"clusters\":[\"C01\"],\"skip_ocr\":true}"
```

Ubuntu VM (bash):

```bash
curl -X POST localhost:8001/api/charts/batch-run-cluster -H 'Content-Type: application/json' \
  -d '{"clusters":["C01"],"skip_ocr":true}'
```

### Register charts from a CSV, then first-run them by name (2026-12-26)

`POST /api/charts/register` takes a CSV (or .xlsx) as the request body and writes, without running anything:
one `chart_list` row per chart (`source='manifest'`, hidden in review-ui until its pages arrive; a chart that
already ran keeps its source and status) with its Blob folder, and its members into `manifest_member_list` (the
same upsert as db-utilities). Columns (headers ignore case, spaces and underscores):

| Column | Meaning |
| --- | --- |
| `chart_name` (or `recordId`) | The chart folder name. Required |
| `container_name` | Blob container (else the `container_name` query parameter) |
| `input_path` | Blob folder holding the chart folder, e.g. `Raw_Input/Run3/Batch2/DEID_PNGs` (else the query's) |
| `output_path` | Folder its Processed folder goes under (default derived from input_path, as a run does) |
| `run_id`, `batch_id` | Optional |
| `DummyFirstName`, `DummyMiddleName`, `DummyLastName` (or `member_name`), `DummyDOB`, `MemberID`, `ClientID`, `ProjectID`, `ProjectScope`, `SourceName`, `RRMethod`, `Measure`, `ServiceNote` | The member, as `db-utilities/templates/manifest_template.csv`. Several rows per chart = several members; no name = chart only |

The reply lists each chart (`runnable` = it has a container and folder), members inserted / updated,
`charts_not_runnable` and `row_errors` (row number + reason).

`POST /api/charts/first-run` runs registered charts by name, the whole chain from scratch: pages downloaded,
fresh OCR (Azure Document Intelligence is billed), every stage, each chart from its recorded folder into its own
Processed folder. Options as batch-run: `skip_ocr` (default false), `only`, `run_through`, `skip_completed`,
`only_completed`, `min_run_date`, `sample`. Unknown names come back in `charts_unknown`, charts with no folder in
`charts_no_source`.

```cmd
REM Windows (Command Prompt)
curl.exe -X POST "localhost:8001/api/charts/register?container_name=imaging-pipeline" -H "Content-Type: text/csv" --data-binary @charts.csv
curl.exe -X POST localhost:8001/api/charts/first-run -H "Content-Type: application/json" -d "{\"chart_names\":[\"52765461_44709796\"]}"
```

```bash
# Ubuntu VM
curl -X POST 'localhost:8001/api/charts/register?container_name=imaging-pipeline' -H 'Content-Type: text/csv' --data-binary @charts.csv
curl -X POST localhost:8001/api/charts/first-run -H 'Content-Type: application/json' -d '{"chart_names":["52765461_44709796"]}'
```

### Rerun charts by name, the minimum: `POST /api/charts/rerun` (2026-12-09)

Only chart names: each chart from its recorded Blob folder into its own Processed folder, OCR
reused (no OCR engine runs again), page images reused, and the stages `from_stage` .. `through`.
Default (2026-12-13, user: "rerun runs full including llm and marks complete"): the whole chain,
`rotation` .. `member_decision`, run as a plain `skip_ocr` run -- quality and rotation re-measured, the
readability rule and every LLM call (rotation, readability, blank / junk, page type, Final (LLM),
encounter) redone, page sequencing and the member decision on the new values, and the chart ends
`completed` like any batch run. (Before: `kv_extract` .. `imaging_final`, which left Final (LLM), the
sequence and the member decision stale.) A page whose re-measured quality now routes it to Azure gets
its Final OCR 2 then (billed per page, usually none). Name a later `from_stage` (e.g. `dos_extract`,
`continuity`, `imaging_final`) to run less. Unknown names
come back in `charts_unknown`. A range with no OCR-side stage (rotation .. section_headers) leaves
quality and OCR alone (2026-12-10: it used to re-measure quality and reopen OCR pages it then
skipped, so the chart stayed `processing`).

Command Prompt (cmd.exe):

```
curl.exe -X POST localhost:8001/api/charts/rerun -H "Content-Type: application/json" -d "{\"chart_names\":[\"52765461_44709796\",\"52759708_47675146\"]}"
```

Ubuntu VM (bash):

```bash
curl -X POST localhost:8001/api/charts/rerun -H 'Content-Type: application/json' \
  -d '{"chart_names":["52765461_44709796","52759708_47675146"],"from_stage":"dos_extract"}'
```

### Measure RAM per stage: `MEMORY_PROFILE=true` (2026-11-25)

Set `MEMORY_PROFILE=true` in `core-pipeline/.env` (or for one start:
`MEMORY_PROFILE=true docker compose up -d worker`), then run charts as usual, OCR included.
Every stage of every chart then records the process RAM before, at its peak and after
(sampled every `MEMORY_PROFILE_INTERVAL_MS`, default 50), the spike (peak - before), what
it kept (after - before), child processes, the container's memory and its limit, and seconds.
`false` (the default) does nothing at all.

- **Logs:** one `memory <stage>: before ... peak ... spike ...` line per stage and one for
  the whole chart (`memory chart:`), so it shows in `docker compose logs` and on AKS stdout.
- **Files** (when `LOG_TO_FILE` is on): `logs/memory_stages.<date>.csv`, one row per stage
  per chart, and `logs/memory_timeline.<date>.csv`, one row per second while a stage runs.
  Dated, so the log purge removes them.
- **Clean numbers:** several charts in one process share its RAM, and the `concurrent`
  column says when that happened. For per-stage numbers, run with `BATCH_WORKERS=1`, or use
  queue workers, which run one chart each.
- Code: `core-pipeline/common/memory_profile.py`, called around each stage by `apps/worker/runner.py`.
- The one-worker test on the queue set-up, step by step: [`specials/MEMORY_TEST.md`](specials/MEMORY_TEST.md).

### The one-worker memory test (2026-12-26)

The test shows which stage costs what, what each model adds, and whether memory climbs from chart to chart (a leak) or drops back after each one.

**Two more files** (with `MEMORY_PROFILE=true`):
- `logs/memory_charts.<date>.csv`: one row per chart once it is released. It gives the RSS at the chart's end, after `gc.collect` and after `malloc_trim`, plus the container's anon / file split.
- `logs/memory_models.<date>.csv`: one row per model load, with the MB it added and its seconds. Covers GLiNER, Docling, MiniLM, page leaf, encounter, blank / junk BERT, heading, signature and handwriting.

`memory_stages` now also has the container's anon (process heap) and file (reclaimable cache) MB at each stage's peak.

**Run it:**
1. Use one worker, so stages never overlap: `BATCH_WORKERS=1`, `MEMORY_PROFILE=true`, `LOG_TO_FILE=true`, `LOCAL_FILES=true`.
2. Run 3–5 charts in a row, small to large (about 20, 100, 300+ pages), OCR included.
3. Read the report.

Windows Command Prompt (local core-pipeline):

```bat
cd core-pipeline
set BATCH_WORKERS=1
set MEMORY_PROFILE=true
uvicorn apps.orchestrator_api.main:app --host 0.0.0.0 --port 8001
REM second window, once the charts are done:
python ..\utilities\memory_report.py logs
```

Ubuntu VM (Docker):

```bash
cd core-pipeline
BATCH_WORKERS=1 MEMORY_PROFILE=true docker compose up -d --force-recreate
# run the charts (batch-run with chart_list), then:
python3 ../utilities/memory_report.py logs --date "$(date +%F)"
```

**The report:**
1. Per stage: the median spike, retained, peak, and the container's anon / file. It warns if stages overlapped.
2. Chart over chart: the RSS after trim. Flat means no leak. A climb of over 200 MB across the charts is flagged as a leak.
3. Model loads.

The CSVs hold only numbers and stage / chart names, no page content.

### Keep nothing on local disk: `LOCAL_FILES=false` (AKS, 2026-11-26)

`LOCAL_FILES` defaults to `true`. With `false`, in both `.env` files:

- **core-pipeline** writes no log files, `run_stats` files, memory CSVs or purge marks. Run stats still go to the database (`run_usage`).
- **The chart's working folder** is deleted as soon as its run ends, even if the run failed (`chart_run.execute_run`, the queue worker's path).
  - While a chart runs, the folder still holds the page images and the OCR the stages pass along.
  - The results are in the database, and in Blob when the run had a write path.
  - A later `skip_ocr` run fetches the OCR back from Blob. An `only` run cannot use an earlier run's files on a later run.
- **review-ui** keeps no thumbnail disk cache, and the file-based page-annotations route answers 501.

On a database-only setup (`DB_BACKEND=cosmos`), nothing imports `psycopg`, so an image can leave it out. The AKS images do.


---

## 5. Queue mode and the API key (phase 4)

Two settings in `core-pipeline/.env` (section 14) change how `/api/charts/run` and
`/api/charts/batch-run` do the work. Both default to today's behaviour.

| Setting | Default | Meaning |
|---|---|---|
| `RUN_MODE` | `inline` | `inline`: the API runs the chart itself, in the background. `queue`: the API puts one message per chart on the Service Bus queue and the workers run it |
| `SERVICEBUS_CONNECTION_STRING`, `SERVICEBUS_QUEUE` | —, `chart-runs` | The queue (sessions on). Never logged: logs and `/health` show only `sb://<namespace>/ (key ***)` |
| `WORKER_LOCK_RENEW_HOURS` | `6` | How long a worker keeps renewing the 5-minute session lock for one chart |
| `API_KEY_REQUIRED` | `false` | `true` **and** `ORCHESTRATOR_API_KEY` set: every POST needs `X-API-Key: <key>`, else 401; with `API_KEY_ON_READS=true` too (AKS, 2026-12-31 client DevOps review) reads (GET) need it as well, and only `/health`, `/ready` and Swagger (`/docs`, `/openapi.json`) stay open. review-ui's Playground sends the key (`ORCHESTRATOR_API_KEY` in its `.env`) |
| `MODELS_REQUIRED` | `false` | `true` (the AKS worker, 2026-12-31 client DevOps review): the queue worker checks every model at startup (GLiNER, Docling, handwriting, blank / junk, page leaf, encounter, RapidOCR, Tesseract, KV extraction) and exits naming each one that is missing, instead of running degraded. Off on the VM |

**How a queued run works.**

- `POST /api/charts/run` registers the chart, creates a `pipeline_jobs` row (`stage_name`
  `queued_run`, status `queued`) and sends one message with `session_id` = the chart name.
  It answers 202 with `run_id` (the job id) and `poll: /api/runs/{run_id}`.
- `POST /api/charts/batch-run` lists the charts with the same filters as inline (`chart_list`,
  `skip_completed` / `only_completed` / `min_run_date`, `sample`) and sends one message per
  chart. A local folder is listed at once (the reply has `charts_queued` and every `run_id`);
  a blob prefix is listed in the background (the reply says so; `GET /api/jobs` shows the runs).
- The message body: `{"kind":"run","run_id":123,"trigger_id":"T…","request":{<the run body>},"min_run_date":null}`.
- A worker (`python -m apps.worker.queue_worker`) takes the next free session, runs the chart
  exactly as inline mode does, then completes the message and marks the job `completed`.
  A failed run is abandoned and marked `failed`; Service Bus delivers it again (to any worker)
  and moves it to the dead-letter queue after 5 deliveries. Two runs of one chart never overlap
  (same session). SIGTERM lets the current chart finish first.
- `GET /api/runs/{run_id}` returns the job row and the chart's status; `?wait=60` (max 60)
  waits for `completed` / `failed`.
- `/health` shows `run_mode`, `api_key_required` and, in queue mode, `queue.reachable`
  (checked once at API start; restart the API to check again).

Start a worker without Docker (one terminal per worker; each loads its own models):

```bash
# macOS / Ubuntu VM
cd core-pipeline && source .venv/bin/activate
python -m apps.worker.queue_worker
```

```bat
:: Windows (Command Prompt)
cd core-pipeline && .venv\Scripts\activate.bat
python -m apps.worker.queue_worker
```

With Docker: `docker compose up -d --build --scale worker=3` (in `core-pipeline/`).

Run a chart and wait for it, with the key:

```bash
# macOS / Ubuntu VM
KEY=$(grep '^ORCHESTRATOR_API_KEY=' core-pipeline/.env | cut -d= -f2-)
RUN=$(curl -s -X POST localhost:8001/api/charts/run -H 'Content-Type: application/json' \
  -H "X-API-Key: $KEY" \
  -d '{"input_type":"blob","container_name":"imaging-pipeline",
       "input_path":"Raw_Input/Run1/Batch1/DEID_PNGs","chart_name":"52743839_44976074",
       "output_path":"Processed/Run1"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["run_id"])')
curl -s "localhost:8001/api/runs/$RUN?wait=60" | python3 -m json.tool
```

```bat
:: Windows (Command Prompt), API on the VM; paste the key from the VM's core-pipeline\.env
set "KEY=<ORCHESTRATOR_API_KEY>"
curl -s -X POST http://172.20.4.170:8001/api/charts/run -H "X-API-Key: %KEY%" -H "Content-Type: application/json" -d "{\"input_type\":\"blob\",\"container_name\":\"imaging-pipeline\",\"input_path\":\"Raw_Input/Run1/Batch1/DEID_PNGs\",\"chart_name\":\"52743839_44976074\",\"output_path\":\"Processed/Run1\"}"
:: the answer has a run_id; then:
curl -s "http://172.20.4.170:8001/api/runs/<run_id>?wait=60"
```

Without `API_KEY_REQUIRED=true`, leave the header out. A queued run that fails five times is in
the queue's dead-letter sub-queue (Azure portal → Service Bus → `chart-runs` → Dead-letter).

### The fast lane: `chart-fast-lane` (2026-12-26)

A request that carries the urgent key goes on its own queue, and every worker checks that queue before any other. Without the key nothing changes, and the urgent queue stays empty.

**Set it up once:**
1. In Azure: Service Bus → Queues → **+ Queue**, named `chart-fast-lane`, with **Enable sessions** on (like `chart-runs`).
2. In `core-pipeline/.env` on the API **and** the workers:
   - `SERVICEBUS_QUEUE_URGENT=chart-fast-lane`
   - `URGENT_API_KEY=<a long random value>`
   - `URGENT_WAIT_SECONDS=1`
   - `SERVICEBUS_CONNECTION_STRING_URGENT=<connection string>` when `SERVICEBUS_CONNECTION_STRING` ends in `;EntityPath=chart-runs` (a key for that one queue: workers log "The queue name provided does not match the EntityPath"). Make it in Azure: `chart-fast-lane` → Shared access policies → + Add, Send + Listen, copy its primary connection string. Empty: the fast lane uses `SERVICEBUS_CONNECTION_STRING`, which must then be a namespace-level key (no EntityPath).
3. Restart the API and the workers. A worker's start-up log shows `urgent queue: chart-fast-lane ... (checked first, before every chart)`.

**Use it:** add the header `X-Urgent-Key: <URGENT_API_KEY>` to any run call: `run`, `batch-run`, `rerun`, `first-run`, `batch-run-tag` or `batch-run-cluster`. The body is the same as without it.

| Header | Result |
|---|---|
| none | the normal queues, as before |
| right key | every chart of the request on `chart-fast-lane`, with no large / normal split. The reply's `runs[].queue` says `chart-fast-lane` |
| wrong key | 403, nothing queued |
| any key, but no urgent lane set up (or `RUN_MODE=inline`) | 400, nothing queued |

```bash
# Ubuntu VM
UKEY=$(grep '^URGENT_API_KEY=' core-pipeline/.env | cut -d= -f2-)
curl -s -X POST localhost:8001/api/charts/first-run -H 'Content-Type: application/json' \
  -H "X-Urgent-Key: $UKEY" -d '{"chart_names":["52743839_44976074"]}'
```

```bat
:: Windows (Command Prompt), API on the VM; paste the key from the VM's core-pipeline\.env
set "UKEY=<URGENT_API_KEY>"
curl -s -X POST http://172.20.4.170:8001/api/charts/first-run -H "X-Urgent-Key: %UKEY%" -H "Content-Type: application/json" -d "{\"chart_names\":[\"52743839_44976074\"]}"
```

**In Swagger** (`http://<host>:8001/docs`): each run API (`run`, `batch-run`, `rerun`, `first-run`, `batch-run-tag`, `batch-run-cluster`, `/v1/charts/run`) has an optional **X-Urgent-Key** field. Fill it on that call to send it down the fast lane; leave it empty for the normal queues. **Authorize** holds only `X-API-Key`.

**How fast it starts:**
- A worker never stops a running chart. An urgent chart starts on the next worker that becomes free, ahead of everything waiting in the other queues.
- An idle worker sees it within about 25 seconds: before each wait on its own queue, it looks at the urgent queue for `URGENT_WAIT_SECONDS`.
- If every worker is busy, the urgent chart waits for the first one to finish. To have room always, keep one worker free (or add one).
- `X-API-Key` still applies on top when `API_KEY_REQUIRED=true`.

## 6. Step-by-step chart APIs (phase 5)

New routes under `/v1` (the `/api/...` routes are unchanged). Each names a **target**; the
call runs only the target's stages that are not yet done, then stops.

| Endpoint | Target | Stages (in chain order) | `result` |
|---|---|---|---|
| `POST /v1/charts/run` | `full` | all 15 | chart status, page types, member verdict, dates |
| `POST /v1/charts/{chart_name}/ocr` | `ocr` | rotation, ocr_quality, ocr_prelim, ocr_final1, ocr_final2, section_headers | per page: `engine` (best of azuredocintel / docling / tesseract), `chars`, `chars_by_engine`, `quality` |
| `POST /v1/charts/{chart_name}/page-type` | `page-type` | ocr + kv_extract, blank_junk:2, page_subtype | per page: `page_type`, `page_subtype`, `blank_junk` |
| `POST /v1/charts/{chart_name}/member-verify` | `member-verify` | ocr + kv_extract, blank_junk:2, member_verify | `summary` (member_verification_summary) + `wrong_member_pages` |
| `POST /v1/charts/{chart_name}/dos` | `dos` | page-type + dos_extract | per page dates + `documents` (consecutive pages sharing document-level dates) |
| `GET /v1/runs/{run_id}?wait=N` | — | — | `/api/runs/{run_id}` plus `target` and, when completed, `result` |

The map lives in `core-pipeline/apps/worker/targets.py`.

**Body** (all optional on `/v1/charts/{chart_name}/...`; `chart_name` required on `/v1/charts/run`):
`input_type`, `container_name`, `input_path`, `output_path`, `chart_name`, `skip_ocr`, `rerun`.
A chart already registered needs no body: blob charts are re-read from their stored
`blob_path`, local charts run on their workspace (in `RUN_MODE=queue` a local chart needs
`input_type` + `input_path`). An unregistered chart without a source is a 404.

**What runs.** For each stage of the target, in order, `page_stage_status` is read
(`pages_needing_stage`). The run starts at the first stage not `completed`/`skipped` on every
page and takes every later stage of the target too (they read its output); `rerun=true` takes
all of them. Nothing missing → **200 at once** with the stored `result` (a second call is
instant, no run is created). Otherwise a run is created (`pipeline_jobs`, `stage_name`
`v1_<target>`) and handed to the same path as `/api/charts/run` with `only` = those stages:
a thread in the API (`inline`) or one Service Bus message (`queue`, the body also carries
`target`). The answer is **202** with `run_id` and `stages`; `?wait=N` (max 60) waits and
answers 200 with `result` when it finishes in time. A second call while the same target's
run is queued/running returns that run (`already_running: true`). The stages that run
reprocess every page (as `/api/charts/run` does); `skip_ocr: true` reuses OCR and avoids the
stage-5 bill. With `API_KEY_REQUIRED=true` every `/v1` POST needs `X-API-Key`.

Not built yet: the plan's `version` / `input_hash` staleness — a canon or model change does
not by itself make a completed stage count as missing; pass `rerun: true`.

```bash
# macOS / Ubuntu VM — DOS for a chart already registered, wait up to 60 s
curl -s -X POST "localhost:8001/v1/charts/52743839_44976074/dos?wait=60" \
  -H "X-API-Key: $KEY" | python3 -m json.tool

# a new chart from Blob: OCR only, then poll
RUN=$(curl -s -X POST localhost:8001/v1/charts/52743839_44976074/ocr -H 'Content-Type: application/json' \
  -H "X-API-Key: $KEY" \
  -d '{"input_type":"blob","container_name":"imaging-pipeline","input_path":"Raw_Input/Run1/Batch1/DEID_PNGs"}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin).get("run_id",""))')
curl -s "localhost:8001/v1/runs/$RUN?wait=60" | python3 -m json.tool
```

```bat
:: Windows (Command Prompt), API on the VM (set KEY as above)
curl -s -X POST -H "X-API-Key: %KEY%" "http://172.20.4.170:8001/v1/charts/52743839_44976074/dos?wait=60"
curl -s -X POST -H "X-API-Key: %KEY%" "http://172.20.4.170:8001/v1/charts/52743839_44976074/page-type?wait=60"
curl -s -X POST http://172.20.4.170:8001/v1/charts/52743839_44976074/member-verify -H "X-API-Key: %KEY%" -H "Content-Type: application/json" -d "{\"input_type\":\"blob\",\"container_name\":\"imaging-pipeline\",\"input_path\":\"Raw_Input/Run1/Batch1/DEID_PNGs\"}"
curl -s "http://172.20.4.170:8001/v1/runs/<run_id>?wait=60"
```

Without `API_KEY_REQUIRED=true`, leave the header out.
