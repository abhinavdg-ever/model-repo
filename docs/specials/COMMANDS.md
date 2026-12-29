# Commands cheat sheet

Everyday commands for the VM (Ubuntu, bash) and the Windows laptop (Command Prompt, cmd.exe).
Placeholders: `<PAT>` = your Azure DevOps personal access token, `<DB_PASSWORD>` = the Postgres
password, `<id>` = a container id from `docker ps`. **Never write the real values into this file**
or any file in git.

Chart list used below (Windows): `C:\Projects\Imaging Pipeline v2\review-ui\data\pipeline\charts.txt`
(one chart name per line).

---

## 1. Docker (VM, in `core-pipeline/` or `review-ui/`)

```bash
# Full reset and rebuild (-v also deletes the service's volumes)
docker compose down -v
docker system prune --volumes -f
docker compose up -d --build

# core-pipeline with the large-chart worker
docker compose --profile large down -v
docker builder prune -af
docker image prune -af
docker compose --profile large up -d --build --scale worker=3 --scale worker-large=1

# Rebuild without the cache
docker compose build --no-cache && docker compose up -d

# Rebuild one service only (core-pipeline: api / worker / worker-large; review-ui: backend / frontend)
docker compose up -d --build worker

# One container
docker ps                     # list running containers and their ids
docker stop <id>              # stop
docker rm <id>                # remove

# Logs
docker compose logs -f --tail 200 worker
docker compose logs -f --tail 200 api

# Disk space
docker system df
df -h
```

## 2. Health checks (VM)

```bash
curl -s localhost:8001/health | python3 -m json.tool    # which optional features are on
curl -s localhost:8001/ready                            # 503 unless the DB is reachable and seeded
curl -s localhost:4000/docs > /dev/null && echo review-ui backend up
```

Windows: use `curl.exe`, not `curl`.

## 3. Run charts (core-pipeline API)

```bash
# One chart from Blob
curl -X POST localhost:8001/api/charts/run -H 'Content-Type: application/json' \
  -H 'X-API-Key: <ORCHESTRATOR_API_KEY>' \
  -d '{"input_type":"blob","container_name":"imaging-pipeline","input_path":"Raw_Input/Run1/Batch1/DEID_PNGs",
       "chart_name":"<chart>","output_path":"Processed/Run1"}'

# Re-run a list of charts without re-OCR (no Doc Intel bill)
curl -X POST localhost:8001/api/charts/batch-run -H 'Content-Type: application/json' \
  -H 'X-API-Key: <ORCHESTRATOR_API_KEY>' \
  -d '{"input_type":"blob","container_name":"imaging-pipeline","input_path":"<input path>",
       "chart_list":["<chart 1>","<chart 2>"],"skip_ocr":true}'

# Fast lane: add -H 'X-Urgent-Key: <URGENT_API_KEY>' to a run call
```

`X-API-Key` is needed only when `API_KEY_REQUIRED=true`. Swagger: `http://<host>:8001/docs`.

CLI (inside core-pipeline, no API):

```bash
python cli.py stages                     # the stages in order
python cli.py status <chart_id>          # a chart's stage progress
python cli.py usage --days 14            # daily runs, pages, Doc Intel and LLM cost
python cli.py run --chart-name <chart> --only member_verify
```

## 4. Service Bus queue

```bash
python utilities/purge_queue.py --dry-run           # counts only
python utilities/purge_queue.py --yes               # empty chart-runs and chart-runs-large
python utilities/purge_queue.py --queue chart-runs --yes
python utilities/purge_queue.py --yes --keep-jobs   # leave pipeline_jobs as they are
```

## 5. Azure DevOps git

```bash
git remote set-url origin https://<PAT>@dev.azure.com/AdvantmedDevOps/AI%20Project%20POC/_git/AI%20Project%20POC
# SSH form:
#   git@ssh.dev.azure.com:v3/AdvantmedDevOps/AI%20Project%20POC/AI%20Project%20POC

git clone -b imaging-client-ui "https://AdvantmedDevOps@dev.azure.com/AdvantmedDevOps/AI%20Project%20POC/_git/AI%20Project%20POC" imaging-client-ui
git push azure imaging-pipeline

git status
git log -1 --format='%h %s'      # which commit is deployed
git pull
```

A PAT in a remote URL is stored in `.git/config` in plain text: prefer the credential prompt, and
revoke a PAT that was ever shown on screen (DevOps → User settings → Personal access tokens).

## 6. Postgres

```bash
docker exec -it postgres-db psql -U postgres          # VM, the Postgres container
```

```sql
\l                                   -- databases
\c imaging_outputs                   -- switch database
\dt                                  -- tables
SELECT status, count(*) FROM chart_list GROUP BY status;
SELECT stage_name, pass_no, seq FROM pipeline_stage ORDER BY seq;
```

Apply a pending change (VM):

```bash
docker exec -i postgres-db psql -U postgres -d imaging_outputs -v ON_ERROR_STOP=1 < schema/pending/<file>.sql
```

## 7. Copy charts to the client database (Windows, cmd.exe, in `utilities\`)

```bat
set "SOURCE_DATABASE_URL=postgresql+psycopg://aiuser:<DB_PASSWORD>@172.20.4.170:5432/imaging_outputs"
set "TARGET_DATABASE_URL=postgresql+psycopg://aiuser:<DB_PASSWORD>@172.20.4.170:5432/imaging_outputs_client"

python clone_client_db.py --charts-file "C:\Projects\Imaging Pipeline v2\review-ui\data\pipeline\charts.txt" --update --dry-run
python clone_client_db.py --charts-file "C:\Projects\Imaging Pipeline v2\review-ui\data\pipeline\charts.txt" --update --with-ground-truth
```

`--dry-run` counts only. Modes: `--update` (replace those charts), `--add` (only new ones),
`--replace` (whole client DB). `--since <date>` instead of a list.

### Pull the client's ground truth back into ours (Windows, cmd.exe, in `utilities\`)

```bat
set "CLIENT_DATABASE_URL=postgresql+psycopg://aiuser:<DB_PASSWORD>@172.20.4.170:5432/imaging_outputs_client"
set "DATABASE_URL=postgresql+psycopg://aiuser:<DB_PASSWORD>@172.20.4.170:5432/imaging_outputs"

python pull_client_ground_truth.py                                   &REM dry run: what would change
python pull_client_ground_truth.py --apply --backup                  &REM back up ours, then copy
python pull_client_ground_truth.py --apply --charts-file "C:\Projects\Imaging Pipeline v2\review-ui\data\pipeline\charts.txt"
python pull_client_ground_truth.py --apply --add-users               &REM also create the client's reviewers (inactive)
python pull_client_ground_truth.py --list-backups
python pull_client_ground_truth.py --restore gt_backup_<YYYYMMDD_HHMMSS>   &REM undo
```

Copies page ground truth, chart ground truth, encounter reviews, the Reviewed mark and QA files, chart by
chart (only charts the client has ground truth for); ours for those charts is replaced. Postgres only.

## 8. Tag charts (Windows, cmd.exe, in `utilities\`)

```bat
set "DATABASE_URL=postgresql+psycopg://aiuser:<DB_PASSWORD>@172.20.4.170:5432/imaging_outputs"

python tag_chart.py --from-file "C:\Projects\Imaging Pipeline v2\review-ui\data\pipeline\charts.txt" --tag Manual_Ground_Truth
python tag_chart.py --from-file "C:\Projects\Imaging Pipeline v2\review-ui\data\pipeline\charts.txt" --tag Original_Ground_Truth
python tag_chart.py --from-file "C:\Projects\Imaging Pipeline v2\review-ui\data\pipeline\charts.txt" --tag Expanded_Ground_Truth_10KBatch
python tag_chart.py --from-file "C:\Projects\Imaging Pipeline v2\review-ui\data\pipeline\charts.txt" --tag 10KRun_Batch1

python tag_chart.py --list-tags                                   # every tag with its chart count
python tag_chart.py --from-file "<list>" --remove 10KRun_Batch1   # remove a tag from those charts
python tag_chart.py --remove 10KRun_Batch1                        # remove it from every chart
```

## 9. Other utilities (repo root)

```bash
python3 utilities/env_sync.py --check core-pipeline review-ui    # .env vs .env.example, report only
python3 utilities/env_sync.py core-pipeline review-ui            # bring .env in line (keeps values)

python3 utilities/create_user.py <username> --name "<Display Name>" --role reviewer
python3 utilities/delete_charts.py --charts-file charts.txt            # dry run
python3 utilities/delete_charts.py --charts-file charts.txt --yes      # really delete
python3 utilities/refresh_chart_status.py --run R3 --batch B5 --dry-run
python3 utilities/memory_report.py --date 2026-12-29
python3 utilities/publish_resources.py --list                          # models on Blob
python3 utilities/publish_resources.py --all                           # upload every model folder
bash utilities/sync_client_ui.sh                                       # review-ui -> review-ui-client (Mac)
```

## 10. db-utilities (in `db-utilities/`)

```bash
docker compose run --rm db-utilities manifest --local /input/<manifest>.csv
docker compose run --rm db-utilities ground-truth --local /input/<ground truth>.xlsx
docker compose run --rm db-utilities copy-to-cosmos --chart-list /input/charts.txt
docker compose run --rm db-utilities copy-to-postgres --chart-list /input/charts.txt
docker compose run --rm db-utilities clear --to cosmos --chart-list /input/charts.txt
```

## 11. Cosmos test kit (`temp-cosmos/`, temporary)

```bash
python cosmos.py whoami
python cosmos.py check --read-only
python cosmos.py counts
python cosmos.py copy-to-cosmos              # charts.txt next to the script
python cosmos.py clear --everything          # asks first; keeps users
```

## 12. Swagger UI: what to paste

**core-pipeline:** `http://<host>:8001/docs`. Click **Authorize** first and paste `<ORCHESTRATOR_API_KEY>` in
`X-API-Key` (only needed when `API_KEY_REQUIRED=true`). For the fast lane, fill **X-Urgent-Key** on that one
call. Every run call returns 202 at once; follow progress with `GET /api/charts/{chart_id}`.

**Tags are not in Swagger.** Add / remove them with `utilities/tag_chart.py` (§8). In Swagger you *run* tagged
charts (`batch-run-tag`); in the review UI an admin can archive a tag (Users page), which hides its charts.

### Run one chart: `POST /api/charts/run`

```json
{
  "input_type": "blob",
  "container_name": "imaging-pipeline",
  "input_path": "Raw_Input/Run3/Batch5/DEID_PNGs",
  "chart_name": "<chart>",
  "output_path": "Processed/Run3",
  "skip_ocr": false
}
```

### Run a folder or a list: `POST /api/charts/batch-run`

```json
{
  "input_type": "blob",
  "container_name": "imaging-pipeline",
  "input_path": "Raw_Input/Run3/Batch5/DEID_PNGs",
  "output_path": "Processed/Run3",
  "chart_list": ["<chart 1>", "<chart 2>"],
  "skip_ocr": true,
  "skip_completed": false
}
```

Leave out `chart_list` for every chart in the folder; `"sample": 10` runs 10 of them.

### Run every chart with a tag: `POST /api/charts/batch-run-tag`

```json
{
  "tags": ["10KRun_Batch1"],
  "match": "any",
  "skip_ocr": true,
  "skip_completed": false
}
```

`"match": "all"` = only charts carrying every listed tag. Each chart is read from the Blob folder it came from.
`"min_run_date": "2026-12-27"` with `"skip_completed": true` re-runs only charts last finished before that day.

### Rerun charts by name (OCR reused): `POST /api/charts/rerun`

```json
{
  "chart_names": ["<chart 1>", "<chart 2>"],
  "from_stage": "rotation",
  "through": "member_decision"
}
```

Only the member logic again: `"from_stage": "member_verify"`.

### First run of registered charts (fresh OCR): `POST /api/charts/first-run`

```json
{
  "chart_names": ["<chart 1>", "<chart 2>"],
  "skip_ocr": false
}
```

### Register charts from a CSV / Excel: `POST /api/charts/register`

Fill the query fields (`container_name`, `input_path`, `output_path`, `run_id`, `batch_id`, `filename`), and
send the file as the body. Swagger cannot attach a file here; use curl:

```bash
curl -X POST 'localhost:8001/api/charts/register?container_name=imaging-pipeline&input_path=Raw_Input/Run3/Batch5/DEID_PNGs&run_id=R3&batch_id=B5' \
  -H 'X-API-Key: <ORCHESTRATOR_API_KEY>' -H 'Content-Type: text/csv' --data-binary @charts.csv
```

Columns: `chart_name`, plus the manifest's `DummyFirstName` / `DummyLastName` / `DummyDOB` / `MemberID` ...
Nothing runs; then call `first-run` with the names.

### Common fields

| Field | Meaning |
|---|---|
| `skip_ocr` | `true` = reuse OCR (no Doc Intel bill). Use for every re-run. |
| `only` | `["member_verify"]` = run just these stages. |
| `run_through` | `"ocr_final2"` = stop after this stage. |
| `skip_completed` | `true` = skip charts already finished. |
| `only_completed` | `true` = run only charts already finished. |
| `skip_page_download` | `true` (default) = reuse page images already downloaded. |

Stage names: `python cli.py stages`, or the error message lists them when one is wrong.

**review-ui:** `http://<host>:4000/docs`. Admin calls need a signed-in token: `POST /api/auth/login` with
`{"username": "...", "password": "..."}`, copy `token`, click **Authorize**, paste it. Archive a tag:
`PUT /api/admin/tags/archive` with `{"tag": "10KRun_Batch1", "archived": true}` (`false` brings it back).
