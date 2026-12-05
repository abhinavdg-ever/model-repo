# VM guide: how the whole thing works and how it is deployed

A quick, end-to-end picture. It covers **today** (Postgres; the API runs charts itself),
**after phase 4** (Service Bus queue and workers), and the release path from the Mac to
the client VM. Detail lives in:
- [FLOW.md](../FLOW.md): what each stage does;
- [API.md](../API.md): environment, models and the API;
- §5.1 below: the copy into Azure DevOps (robocopy + the DevOps `.gitignore`).

---

## 1. The pieces

| Piece | What it is | Runs where | Port |
|---|---|---|---|
| **core-pipeline** | The chart pipeline (15 stages) plus its API | Ubuntu VM, Docker | 8001 |
| **review-ui backend** | FastAPI over the database and Blob; ground-truth saves | Ubuntu VM, Docker | 4000 (host) → 3000 |
| **review-ui frontend** | React app served by nginx; talks only to the backend (`BACKEND_URL`) | Ubuntu VM, Docker (or any host) | 4001 (host) → 3001 |
| **review-ui-client** | The client's copy of review-ui, with its own DB | Separate deployment | 5000 / 5001 |
| **db-utilities** | One-off jobs: load manifests and ground truth into the database | Ubuntu VM, Docker (`docker compose run --rm`) | — |
| **Postgres** | Every result, ground truth, user, and `run_usage` monitoring | Azure / VM | 5432 |
| **Azure Blob** | Raw input pages, processed page images | Azure | — |
| **Azure Doc Intelligence** | Final OCR 2 (billed per page) | Azure | — |
| **Service Bus** `codingbusstd` / queue `chart-runs` | Job queue (created; used from phase 4) | Azure | — |
| **Cosmos** `medicalimagingtest` | Future database (reachable, empty; used from phase 2) | Azure | — |

The deployments **share data, not code**. They never write into each other's folders.
review-ui reads only the database and Blob.

---

## 2. Full flow of one chart (today)

```
 Playground (review-ui, admin) / curl / script
        │  POST /api/charts/run  or  /api/charts/batch-run
        ▼
 ┌──────────── core-pipeline container (port 8001) ────────────┐
 │ apps/orchestrator_api  → 202 Accepted, chart_id              │
 │        │ background task (BATCH_WORKERS charts at once,      │
 │        ▼                  STAGE_WORKERS pages at once)       │
 │ apps/worker/runner.py  — the 15-stage chain                  │
 │   download pages from Blob → core-pipeline/outputs/charts/   │
 │   1 rotation+quality+handwriting  2 Tesseract                │
 │   3 blank/junk 1   4 RapidOCR   5 Doc Intel ($)              │
 │   6 section headers  7 key/value  8 blank/junk 2             │
 │   9 member  10 codable  11 DOS  12 continuity                │
 │   13 encounter type  14 sequencing  15 final values          │
 │   uses modules/ (logic), models/ (weights), resources/canon/ │
 └───────────────┬────────────────────────────┬────────────────┘
                 │ every stage writes          │ processed page images
                 ▼                             ▼
          ┌────────────┐                ┌────────────┐
          │  Postgres  │                │ Azure Blob │
          │ results,   │                │ pages      │
          │ run_usage  │                └─────┬──────┘
          └─────┬──────┘                      │
                │ read (+ ground-truth saves)  │ images
                ▼                             ▼
          review-ui backend (4000) ◀── review-ui frontend (4001) ◀── reviewer's browser
```

Step by step:
1. **Trigger.** An admin presses Run in the review-ui Playground, or someone calls the API with
   `curl`. The API answers `202` at once with the chart id.
2. **Intake.** The pages are copied from Blob (`input_path`) into
   `core-pipeline/outputs/charts/<chart>/`. That folder is scratch.
3. **The chain.** Stages 1–15 run in order. Each page's result is written to Postgres as the
   stage finishes. One bad page is recorded as an error, and the rest of the chart carries on.
4. **Monitoring.** When the chart ends, one `run_usage` row is written:
   - time and seconds per stage;
   - Doc Intel pages and cost;
   - LLM tokens (none yet).
5. **Review.** review-ui shows the chart from Postgres, with page images from Blob. Reviewers
   save ground truth back to Postgres.
6. **Housekeeping.** It runs once a day, on the first run of the day:
   - logs older than 7 days are deleted;
   - chart scratch folders not used for 7 days are deleted.

Progress: `GET /api/charts/{chart_id}`, or the chart list in review-ui.

---

## 3. Full flow after phase 4 (queue + workers)

```
 caller ──X-API-Key──▶ orchestrator API (1 copy, small, no ML)
                           │ 1 message per chart, session = chart_id
                           ▼
                  Service Bus queue "chart-runs"
                     │            │            │
                     ▼            ▼            ▼
                  worker 1     worker 2     worker 3     (docker compose --scale worker=3)
                  1 chart      1 chart      1 chart      each loads models once at start
                     └────────────┴─────┬──────┘
                                        ▼  write results directly
                               Postgres (→ Cosmos later) + Blob
```

- **The orchestrator does not process charts.** It checks the API key, records the run, puts
  one message per chart on the queue, and answers `202` with a `run_id`.
- **Workers pull.** Each worker takes one chart at a time. A free worker takes the next message,
  so a batch of 100 charts spreads itself over the workers. Add a worker and it simply starts
  pulling. No code changes and no restart of the others.
- **Session = chart name.** Two runs of the same chart are never processed at once.
- **A crash is safe.**
  - If a worker dies, its message returns to the queue after the 5-minute lock expires.
    Another worker picks it up and runs the chart again (its pages are reused; the stages
    re-run, as every API run does).
  - After 5 failed deliveries the message goes to the dead-letter queue, where you can see it.
- **Workers write to the database themselves.** Results never pass back through the API.
- **Status:** `GET /api/runs/{run_id}`, or `?wait=60` to wait for a small chart.
- **Built (2026-11-08), off by default.** `RUN_MODE=inline` (default) keeps today's flow (§2).
  Settings and the message format: [API.md §5](../API.md#5-queue-mode-and-the-api-key-phase-4).

**Switching the VM to queue mode** (Ubuntu VM, bash, in `core-pipeline/`):

```bash
# .env section 14: RUN_MODE=queue (SERVICEBUS_* already filled in)
sed -i 's/^RUN_MODE=.*/RUN_MODE=queue/' .env
docker compose up -d --build --scale worker=3
curl -s localhost:8001/health | python3 -c 'import json,sys; h=json.load(sys.stdin); print(h["run_mode"], h.get("queue"))'
docker compose logs -f worker                     # "run 123: chart ... starting / completed"
docker compose ps                                 # api + worker-1..3
```

Back to inline: `sed -i 's/^RUN_MODE=.*/RUN_MODE=inline/' .env`, then
`docker compose up -d --scale worker=0`. A worker stopped with `docker compose stop worker`
finishes its current chart first (up to 30 minutes, `stop_grace_period`); a chart cut off
after that comes back on the queue and another worker runs it.

**Large charts on their own queue** (2026-11-19). Charts over `LARGE_CHART_PAGES` (100) pages go to
a second queue that only `worker-large` reads, so they never hold up the normal workers. The page
count is `chart_list.page_count` from an earlier run, else the chart's images counted in Blob when
it is queued. Off while `SERVICEBUS_QUEUE_LARGE` is empty. One way only (2026-11-24): when no large
chart waits, `worker-large` takes the next small chart from `chart-runs` (it checks its own queue
first again after every chart); the normal workers never take a large one. A large chart queued while
`worker-large` runs a small one waits for that chart to finish. With a queue-scoped key, the small
queue is read with `SERVICEBUS_CONNECTION_STRING`, the large one with `SERVICEBUS_CONNECTION_STRING_LARGE`.

1. In Azure (portal, Service Bus namespace `codingbusstd` → Queues → + Queue): create
   `chart-runs-large` with the **same settings as `chart-runs`** (Enable sessions on, the same
   lock duration and max delivery count). Sessions must be on: the worker reads sessions.
   **The key:** if `SERVICEBUS_CONNECTION_STRING` ends in `;EntityPath=chart-runs`, it is a key
   for that one queue and cannot reach `chart-runs-large` (the worker logs "The queue name
   provided does not match the EntityPath"). Either use a namespace-level key (namespace →
   Shared access policies, Send + Listen; no EntityPath) for `SERVICEBUS_CONNECTION_STRING`,
   or add a Send + Listen policy on `chart-runs-large` (the queue → Shared access policies) and
   put its connection string in `SERVICEBUS_CONNECTION_STRING_LARGE`.
2. On the VM (Ubuntu, bash, in `core-pipeline/`):

```bash
sed -i 's/^SERVICEBUS_QUEUE_LARGE=.*/SERVICEBUS_QUEUE_LARGE=chart-runs-large/' .env
docker compose --profile large up -d --build --scale worker=3 --scale worker-large=1
docker compose logs -f worker-large               # the big charts
```

Windows Command Prompt (a laptop running queue mode, in `core-pipeline\`): set
`SERVICEBUS_QUEUE_LARGE=chart-runs-large` in `.env` with Notepad, then
`docker compose --profile large up -d --build --scale worker=3 --scale worker-large=1`.

Off again: empty `SERVICEBUS_QUEUE_LARGE` in `.env`, `docker compose up -d api`, and
`docker compose --profile large stop worker-large` once its queue is empty. A chart already
waiting on `chart-runs-large` stays there until a `worker-large` runs it.

**Stopping and emptying the queue** (2026-11-19). `utilities/purge_queue.py` deletes every waiting
message (each chart's session in turn) and the dead letters on `chart-runs` (and
`chart-runs-large` when set), then marks the `pipeline_jobs` still queued / running / retrying on
them as failed ("cancelled: queue purged by operator"). It prints counts only.

```bash
cd core-pipeline && source .venv/bin/activate      # or inside a container: docker compose run --rm api ...
docker compose stop worker                          # finish the current chart first (kill: at once)
python ../utilities/purge_queue.py --dry-run        # counts, nothing changed
python ../utilities/purge_queue.py                  # asks, then empties and marks the jobs
docker compose up -d --scale worker=3               # when ready
```

Options: `--queue NAME` (one queue), `--yes` (no question), `--keep-dead-letters`, `--keep-jobs`.
Windows Command Prompt, in `core-pipeline\` with `.venv\Scripts\activate.bat`:
`python ..\utilities\purge_queue.py --dry-run`. The counts need a key with Manage rights; without
them the purge still works.

**Turning on the API key** (after review-ui's Playground sends it): `API_KEY_REQUIRED=true` in
`.env`, `docker compose up -d api`. Every POST then needs `X-API-Key`:

```bash
# Ubuntu VM
KEY=$(grep '^ORCHESTRATOR_API_KEY=' .env | cut -d= -f2-)
curl -s -X POST localhost:8001/api/charts/run -H 'Content-Type: application/json' -H "X-API-Key: $KEY" \
  -d '{"input_type":"blob","container_name":"imaging-pipeline","input_path":"Raw_Input/Run1/Batch1/DEID_PNGs","chart_name":"52743839_44976074","output_path":"Processed/Run1"}'
curl -s "localhost:8001/api/runs/<run_id>?wait=60"
```

```bat
:: Windows laptop (Command Prompt); paste the key from the VM's .env
set "KEY=<ORCHESTRATOR_API_KEY>"
curl -s -X POST http://172.20.4.170:8001/api/charts/run -H "X-API-Key: %KEY%" -H "Content-Type: application/json" -d "{\"input_type\":\"blob\",\"container_name\":\"imaging-pipeline\",\"input_path\":\"Raw_Input/Run1/Batch1/DEID_PNGs\",\"chart_name\":\"52743839_44976074\",\"output_path\":\"Processed/Run1\"}"
curl -s "http://172.20.4.170:8001/api/runs/<run_id>?wait=60"
curl -s http://172.20.4.170:8001/health
```

**How many workers on the 16 CPU / 64 GB VM:**
- one worker uses about 10–14 GB of memory (Docling, GLiNER and BERT) and about 4–5 CPUs;
- **start with 3**;
- go to 4 only if memory stays under 48 GB during a batch;
- a second VM later is just more workers on the same queue.

---

## 4. Where everything lives on the VM

```
~/advantmed-imaging-pipeline/            (Azure DevOps checkout)
├── core-pipeline/
│   ├── .env                 settings + secrets (never pushed)
│   ├── apps/                orchestrator_api/, worker/ (runner, stages, jobs)
│   ├── common/  modules/    shared code / the logic
│   ├── resources/canon/     keyword JSONs (come with the code)
│   ├── models/              weights — copied by hand, never in git
│   ├── outputs/             scratch: charts/ (deleted after 7 unused days), debug/
│   └── logs/                daily logs (deleted after 7 days)
├── review-ui/
│   ├── .env
│   ├── backend/  frontend/
├── db-utilities/
│   ├── .env                 DATABASE_URL + AZURE_STORAGE_* (as core-pipeline)
│   └── input/               files to load (mounted read-only at /input)
├── schema/                  schema.sql (new DB), migrate.sql (existing DB)
└── utilities/  docs/
```

`tests/` is on GitHub only (the DevOps `.gitignore` keeps it out); `training/` and `scripts/` are on the Mac only (removed from GitHub 2026-11-10). None of them reach the VM.

---

## 5. Release: Mac → GitHub → Windows → Azure DevOps → VM

The 2026-11-09 release (Postgres only, with the new settings and chart re-runs) step by step:
[`RELEASE_2026-11-09.md`](RELEASE_2026-11-09.md).

```
Mac ──git push──▶ GitHub ──Download ZIP──▶ Windows laptop ──push──▶ Azure DevOps ──git pull──▶ Ubuntu VM
```

### 5.1 Windows laptop (Command Prompt), each release

```bat
:: Windows (Command Prompt)
:: 1. github.com/abhinavdg-ever/model-repo -> Code -> Download ZIP, then unpack it
cd /d %USERPROFILE%\Downloads
rmdir /s /q model-repo-main 2>nul
tar -xf model-repo-main.zip

:: 2. Copy into the DevOps folder. /MIR makes it match GitHub (deleted files go too); the
::    /XD folders (git, venvs, weights, logs, chart output, review data, db-utilities input)
::    and .env files are neither copied nor deleted. Full paths: other folders share names.
set SRC=%USERPROFILE%\Downloads\model-repo-main
set DST=C:\work\advantmed-devops
robocopy "%SRC%" "%DST%" /MIR /NFL /NDL /NP /XF .env ._* .DS_Store /XD .git .venv .venv-test node_modules "%SRC%\core-pipeline\models" "%DST%\core-pipeline\models" "%SRC%\core-pipeline\logs" "%DST%\core-pipeline\logs" "%SRC%\core-pipeline\outputs" "%DST%\core-pipeline\outputs" "%SRC%\review-ui\data" "%DST%\review-ui\data" "%SRC%\db-utilities\input" "%DST%\db-utilities\input"

:: 3. models\README.md (the only file of models\ in git); the model files themselves are
::    never touched: each host keeps its own copy.
robocopy "%SRC%\core-pipeline\models" "%DST%\core-pipeline\models" /E /NFL /NDL /NP /XF ._*

:: 4. Your DevOps .gitignore (the GitHub one was just copied over it)
copy /y C:\work\devops.gitignore "%DST%\.gitignore"

:: 5. Push C:\work\advantmed-devops to Azure DevOps as usual
```

robocopy exit codes 0–7 are success (1 = files copied); 8 or more is a failure.

**Once:** save this as `C:\work\devops.gitignore` (step 4 copies it in each release). It keeps
training, scripts, tests, `.env` files, big weights and run output out of Azure DevOps:

```gitignore
# Azure DevOps repo .gitignore (kept as C:\work\devops.gitignore, copied in each release).
# GitHub keeps everything; DevOps and the VM get only what runs.

# --- Development only: on GitHub, never on the VM ---
# leading / = the top-level folders only: core-pipeline/modules/extraction/training/ is pipeline code
/training/
/scripts/
/tests/
.venv-test/
CLAUDE.md
PLAN.md

# --- Secrets: each host keeps its own .env (made from .env.example) ---
.env
**/.env
**/.env.bak-*
!**/.env.example

# --- Models (2026-11-10): never in git; each host keeps its own core-pipeline/models/
#     (copied by hand, or from Blob with RESOURCES_FROM_BLOB=true).
core-pipeline/models/**
!core-pipeline/models/README.md

# --- Written at run time ---
core-pipeline/logs/**
!core-pipeline/logs/README.md
core-pipeline/outputs/charts/*
!core-pipeline/outputs/charts/.gitkeep
core-pipeline/outputs/metadata/*
!core-pipeline/outputs/metadata/.gitkeep
utilities/output/
db-utilities/input/*
!db-utilities/input/.gitkeep
*.log

# --- Tools and OS files ---
.venv/
**/.venv/
node_modules/
**/node_modules/
__pycache__/
*.pyc
.DS_Store
._*
```

### 5.2 Ubuntu VM (bash), each release

```bash
cd ~/advantmed-imaging-pipeline
git pull                                                     # from Azure DevOps

# Database upgrade: safe to run every release
export $(grep -E '^DATABASE_URL=' core-pipeline/.env | xargs)
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f schema/migrate.sql

# core-pipeline
cd core-pipeline
docker compose up -d --build
curl -fsS localhost:8001/ready && echo pipeline ready
curl -s localhost:8001/health | python3 -m json.tool | head -40

# review-ui (backend + frontend)
cd ../review-ui
docker compose up -d --build
curl -fsS localhost:4000/docs >/dev/null && echo review-ui up
```

If `.env.example` gained a line, copy that line into the VM's `.env`, in the same section.
The two files are kept line for line the same.

### 5.3 First-time setup on a new VM (once)

```bash
sudo apt install -y docker.io docker-compose-v2 postgresql-client
git clone <azure-devops-url> ~/advantmed-imaging-pipeline && cd ~/advantmed-imaging-pipeline

cp core-pipeline/.env.example core-pipeline/.env   # fill in DB, Blob, Doc Intel keys
cp review-ui/.env.example review-ui/.env           # same DATABASE_URL + Blob

psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f schema/schema.sql   # empty database only

# Model weights: from the Mac (or another host) into core-pipeline/models/
#   hw/ rapidocr/ docling/ semantic-model/ ner/ blank-junk/ page-family/ encounter/
scp -r models/* user@VM:~/advantmed-imaging-pipeline/core-pipeline/models/
```

From Windows the weights can be copied with `scp -r .\models\* user@VM:~/advantmed-imaging-pipeline/core-pipeline/models/`.
OpenSSH comes with Windows 10 and 11. Weights are never pushed to git. From phase 8 they
come from Blob automatically.

---

## 6. Running and watching

| Task | Ubuntu VM (bash) | Windows laptop (Command Prompt, VM at 172.20.4.170) |
|---|---|---|
| Health | `curl -s localhost:8001/health` | `curl -s http://172.20.4.170:8001/health` |
| Run one chart | see below | same body with `curl` (each `"` in the JSON written as `\"`) |
| Chart progress | `curl -s localhost:8001/api/charts/by-name/<chart>` | `curl -s http://172.20.4.170:8001/api/charts/by-name/<chart>` |
| Live logs | `docker compose logs -f api` (queue mode: `logs -f worker`), in `core-pipeline/` | — |
| Log files | `core-pipeline/logs/` | — |
| Cost and time per day | `docker compose exec api python cli.py usage --days 7` | — |
| Stage list | `curl -s localhost:8001/api/stages` | `curl -s http://172.20.4.170:8001/api/stages` |

Run one chart from Blob:

```bash
curl -X POST localhost:8001/api/charts/run -H 'Content-Type: application/json' -d '{
  "input_type":"blob","container_name":"imaging-pipeline",
  "input_path":"Raw_Input/Run1/Batch1/DEID_PNGs",
  "chart_name":"52743839_44976074","output_path":"Processed/Run1"}'
```

Re-run only some stages, without paying for OCR again:

```bash
curl -X POST localhost:8001/api/charts/run -H 'Content-Type: application/json' -d '{
  "input_type":"blob","container_name":"imaging-pipeline",
  "input_path":"Raw_Input/Run1/Batch1/DEID_PNGs","chart_name":"52743839_44976074",
  "only":["dos_extract","continuity","encounter_type","page_sequencing","imaging_final"]}'
```

`skip_ocr: true` re-runs everything except OCR, so there is no Doc Intel bill. A batch uses
`/api/charts/batch-run` with `chart_list`. Most of the time the review-ui Playground does all
of this for you.

### 6.1 A folder of charts, start to end (upload → run → review)

Example: the 9 test charts in `/Volumes/Extreme SSD/Advantmed/Training/Test Charts` (one
subfolder per chart, the folder name is the chart name).

```
Mac / laptop folder ──upload──▶ Blob raw_input/Batch1/Run1/<chart>/*.jpg
                                      │  POST /api/charts/batch-run (VM, port 8001)
                                      ▼
                     VM core-pipeline: 15 stages ──▶ Postgres (all results)
                                      │            └▶ Blob Processed/Batch1/Run1/<chart>/
                                      ▼
                     review-ui (port 4001) shows the charts from Postgres + Blob
```

**1. Upload the pages to Blob** from the machine that has the folder. The script uses the
Blob settings in `core-pipeline/.env` (`AZURE_STORAGE_ACCOUNT_NAME` must be set), skips files
already uploaded, and `--dry-run` only lists what it would send.

```bash
# Mac (or the VM, if the folder is there)
cd core-pipeline && source .venv/bin/activate
python ../utilities/upload_charts_to_blob.py "/Volumes/Extreme SSD/Advantmed/Training/Test Charts" \
  --prefix raw_input/Batch1/Run1
```

```bat
:: Windows laptop (needs Python 3.12 and core-pipeline\.venv; otherwise upload the
:: chart folders with Azure Storage Explorer into raw_input/Batch1/Run1/)
cd core-pipeline && .venv\Scripts\activate.bat
python ..\utilities\upload_charts_to_blob.py "D:\Test Charts" --prefix raw_input/Batch1/Run1
```

**2. Run them on the VM.** Every chart under the input path runs; results go to
`Processed/Batch1/Run1/<chart>/`.

```bash
# Ubuntu VM
curl -X POST localhost:8001/api/charts/batch-run -H 'Content-Type: application/json' -d '{
  "input_type":"blob","container_name":"imaging-pipeline",
  "input_path":"raw_input/Batch1/Run1","output_path":"Processed/Batch1/Run1"}'
```

```bat
:: Windows laptop (Command Prompt)
curl -s -X POST http://172.20.4.170:8001/api/charts/batch-run -H "Content-Type: application/json" -d "{\"input_type\":\"blob\",\"container_name\":\"imaging-pipeline\",\"input_path\":\"raw_input/Batch1/Run1\",\"output_path\":\"Processed/Batch1/Run1\"}"
```

**3. Watch and review.** `curl -s localhost:8001/api/charts/by-name/<chart>` shows the
stage reached; `docker compose logs -f api` shows the run. When a chart finishes, it is in
review-ui at `http://172.20.4.170:4001`. Blob paths are case-sensitive: `raw_input` and
`Raw_Input` are different folders.

**Debug mode** (`KV_DEBUG`, `DOS_DEBUG` … in `.env`): the explanation files go to
`core-pipeline/outputs/debug/`. From phase 3 they also go to Blob `debug/`. Turn it off on the
VM unless you are chasing a problem.

**Staging files** (`STAGING_DEBUG=true` in `.env`, default false): the chart's `staging/` folder
goes out with the chart, next to `imaging/` at the write path (Blob or local). Each file starts
with `about` (what the file answers, each field in words) and `summary` (one plain-English row per
page: status, the rule that decided, its probability, the features), then the detail:
`blank_junk.json`, `readability.json`, `page_classification.json` (model top 3 with
probabilities, keywords found), `continuity.json` (one row per pair of pages), `rotation.json` (turn / flip / tilt per page),
`sequencing_shadow.json` (where the sequencing model and the rules disagree; continuity's are in `continuity.json` -> `model_check` since 2026-12-05), `extraction.json`.

---

## 7. When something is wrong

| Symptom | Look at |
|---|---|
| `/ready` returns 503 | Database unreachable, or `pipeline_stage` empty: run `schema/migrate.sql` |
| A feature silently does nothing | `/health`: it names what is missing (e.g. `member_ner.ready=false` = GLiNER weights not in `models/ner`) |
| Chart stuck or failed | `docker compose logs api`, `core-pipeline/logs/core-pipeline.log` (older days: `.log.<date>`), `GET /api/charts/by-name/<chart>` (`error_message` per page) |
| review-ui shows no image | Blob settings in `review-ui/.env` (`AZURE_STORAGE_*`); the image is read from Blob only |
| review-ui shows no chart | Both `.env` files must point at the **same** `DATABASE_URL` |
| Doc Intel cost jumped | `python cli.py usage --days 7`; use `skip_ocr` or `only` for re-runs |
| Out of memory | Lower `BATCH_WORKERS` / `STAGE_WORKERS` (today) or the worker count (phase 4) |

---

## 8. What changes in later phases (and what you will do on the VM)

| Phase | What changes for you |
|---|---|
| 2: DB toggle | `DB_BACKEND=postgres\|cosmos\|both` in **both** core-pipeline and review-ui `.env` (already there and checked at start; `/health` shows `db_backend`). `both` writes to both stores and reads Postgres. Only `postgres` is wired today, so keep it until cutover |
| 3: outputs and debug | Nothing to do. Scratch is wiped after each run, and debug also goes to Blob |
| 4: queue and workers | **Built 2026-11-08, off by default.** `RUN_MODE=queue` in `.env`, then `docker compose up -d --build --scale worker=3` (§3). The key: `API_KEY_REQUIRED=true` once the Playground sends `X-API-Key: <ORCHESTRATOR_API_KEY>` (use a long random value, 32+ characters); until then leave it `false` |
| 7: Postgres → Cosmos | Run the migration utility once. `DB_BACKEND=both` for a week (both stores written), then `DB_BACKEND=cosmos` in both `.env` files |
| 8: resources from Blob | No more `scp` of weights. A new model or canon version is published to Blob, and workers pick it up |
