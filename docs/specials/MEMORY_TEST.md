# Memory test: one queue worker

Run this on the queue set-up (`RUN_MODE=queue`, Service Bus, the `worker` service in Docker Compose) to measure what
one worker needs. A queue worker runs one chart at a time, so each stage's numbers are its own. The result: the
memory each stage takes, whether memory comes back between charts, and what each model adds when it loads.

## What it answers

| Question | Where to read it |
|---|---|
| Which stage needs the most memory, and how much? | Report part 1: spike and peak per stage |
| Does memory come back after each chart, or keep climbing (a leak)? | Report part 2: RSS after trim, chart over chart |
| What does each model cost when it loads? | Report part 3: MB added per model |
| Which stage uses the most CPU, and how many cores does a worker need? | Report part 1b: CPU seconds, average and peak cores per stage, against the CPU limit (2026-12-31) |
| How many workers fit on the machine? | Highest container peak, plus 20%, per worker |

## 1. Pick the charts

Three to five charts of different sizes, already in Blob:

| Chart | Pages |
|---|---|
| small | about 20 |
| medium | about 150 |
| large | 500 or more |

A chart over `LARGE_CHART_PAGES` (100 in `.env.example`) goes on the large queue when `SERVICEBUS_QUEUE_LARGE` is
set. For the test, either leave that unset so one `worker` runs everything, or test `worker-large` on its own run.
Run the large chart last.

## 2. Settings

In `core-pipeline/.env` (the other lines stay as they are):

```
RUN_MODE=queue
MEMORY_PROFILE=true
MEMORY_PROFILE_INTERVAL_MS=50
LOG_TO_FILE=true
LOCAL_FILES=true
```

`LOG_TO_FILE` and `LOCAL_FILES` are on by default; the memory CSVs are only written when both are on.

## 3. Start one worker

Ubuntu VM (bash):

```bash
cd core-pipeline
docker compose up -d --build api
docker compose up -d --scale worker=1 worker
docker compose logs -f worker | grep -E "memory |ready"
```

Without Docker (Mac), two terminals from `core-pipeline` with the venv active:

```bash
uvicorn apps.orchestrator_api.main:app --host 0.0.0.0 --port 8001
python -m apps.worker.queue_worker
```

No other worker may read the same queue during the test, or charts go to it instead.

## 4. Run the charts

```bash
curl -X POST localhost:8001/api/charts/first-run -H 'Content-Type: application/json' \
  -d '{"chart_names": ["<small>", "<medium>", "<large>"]}'
curl -s localhost:8001/api/charts/<large>          # until it is done
docker stats --no-stream                           # container memory, live
```

Add `-H "X-API-Key: <key>"` when `API_KEY_REQUIRED=true`.

## 5. The report

The worker writes four CSVs per day in `core-pipeline/logs` (mounted from the container): `memory_stages`,
`memory_charts`, `memory_models`, `memory_timeline`. They hold only numbers and stage / chart names, no page content.

Ubuntu VM (bash), from the repo root:

```bash
python3 utilities/memory_report.py core-pipeline/logs --date 2026-12-28
```

Windows Command Prompt (CSVs copied to the laptop):

```
python utilities\memory_report.py C:\path\to\logs --date 2026-12-28
```

Leave out `--date` to read every day in the folder. The files are deleted with the other logs after 7 days.

## 6. Read the result

- **CPU per worker:** the highest peak cores in part 1b sets the pod's CPU limit; the average cores, its request. The same `MEMORY_PROFILE=true` run records it (columns `cpu_*` in `memory_stages`, `cpu_cores` in `memory_timeline`).
- **Per worker:** the highest container peak in part 1, plus 20%. Workers that fit = free RAM on the machine divided
  by that number.
- **Leak check:** in part 2, RSS after trim should settle after the first chart or two. If it climbs by several
  hundred MB on every chart, note the chart and stage rows.
- **Model loads:** part 3 shows what each model adds the first time it is used. It stays for the life of the worker.
- **Process above container?** RSS counts memory-mapped files (model weights, torch / onnxruntime libraries) that
  the container may not be charged for. `rss_anon_peak_mb` (`memory_stages`) and `rss_anon_end_mb` (`memory_charts`)
  are the process's own memory, the part that can run the container out of memory; `rss_file_*` are the mapped
  files. Size the worker by anon, and by the container's own peak.

## 7. Put it back

Set `MEMORY_PROFILE=false` in `core-pipeline/.env` and restart the worker:

```bash
docker compose up -d worker
```
