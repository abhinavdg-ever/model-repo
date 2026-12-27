# Next steps after the 2026-12-27 changes

What to do, in order, now that monorepo `bc5dbfd2`, review-ui-client `15c5f53` and aks-deployment `aff4c6a` are
pushed. Each command comes in two forms: Windows Command Prompt (cmd.exe) and the Ubuntu VM (bash). Values in
`<angle brackets>` are placeholders. Steps marked **optional** can be skipped.

## What changed today

| Area | Change | Needs |
|---|---|---|
| Member LLM | Second-name / second-DOB cut 0.75 (was 0.80); MANIFEST in every member prompt, used with caution; a name with a labelled form (legal, preferred, AKA, maiden, original) gives one name; two different DOBs mean match No and Final (LLM) shows every DOB; `mem.two_dobs` (M4) always sent | Deploy core-pipeline, re-run charts |
| Accuracy | Scored on the backend (`review-ui/backend/app/services/accuracy_scoring`); on Cosmos, score docs in `metrics` partition `score` | Deploy review-ui |
| Calibration | Removed: High / Medium / Low from the fixed cut-offs only | Deploy review-ui; optional SQL |
| Deployment versions | `DEPLOYMENT_VERSION` stamped on Cosmos docs; the previous version kept as `@<old>`; picker in the profile menu | Cosmos only |
| db-utilities | `copy-to-cosmos --deployment`, `clear --deployment`; clear also removes the charts' `metrics` docs | Nothing to run |
| Models | No model changed today | Copy only to a host that lacks them |

The prompt changes live in `core-pipeline/resources/canon/` (`llm_canon.json`, `llm_scenarios.json`,
`llm_packs/PATIENT.txt`). They ship in the code and the images. AKS reads the canon from the image
(`RESOURCES_CANON_FROM_BLOB=false`); keep it that way: `publish_resources.py --canon` uploads only the top-level
`.json` files, not `llm_packs/*.txt`.

## 1. Get the code onto the VM

1. Windows laptop: download the GitHub ZIP of `main`, unzip it, robocopy it into the Azure DevOps folder with the
   DevOps `.gitignore`, commit and push ([VM_GUIDE.md](VM_GUIDE.md) section 5 has the exact robocopy lines).
2. VM: pull.

```bash
# Ubuntu VM
cd ~/advantmed-imaging-pipeline && git pull && git log --oneline -1
```

## 2. Models

Nothing changed today, so skip this unless a host is new or `/health` reports a model missing.

### 2a. VM: copy the weights by hand

Weights are never in git. Copy the folders under `core-pipeline/models/` from a host that has them (the Mac):

```bash
# Mac -> VM
cd "<repo>/core-pipeline"
find models -name '._*' -delete
scp -r models/* <user>@<vm>:~/advantmed-imaging-pipeline/core-pipeline/models/
```

```bat
:: Windows Command Prompt -> VM
cd <repo>\core-pipeline
scp -r models\* <user>@<vm>:~/advantmed-imaging-pipeline/core-pipeline/models/
```

Folders the pipeline loads: `blank-junk`, `continuity`, `docling`, `encounter`, `hw`, `kv-extraction`,
`layout_heron`, `ner`, `page-family`, `rapidocr`, `semantic-model`, `sequencing`, `signature_detr`. Folders named
`*_before_*` are old copies and need not be copied.

Check after the rebuild (step 3): every `*.ready` in `/health` is true.

```bash
curl -s localhost:8001/health | python3 -m json.tool | grep -i ready
```

### 2b. AKS: publish the weights to Blob

The AKS workers (`RESOURCES_FROM_BLOB=true`) download models from the Blob container `imaging-models` at start.
From the Mac (needs the storage keys in `core-pipeline/.env`), or ask Claude Code for `/publish_models`:

```bash
cd "<repo>/core-pipeline" && source .venv/bin/activate
find models -name '._*' -delete
python ../utilities/publish_resources.py --all --version <YYYY-MM-DD> --dry-run   # lists models and total size
python ../utilities/publish_resources.py --all --version <YYYY-MM-DD>             # about 5 GB
python ../utilities/publish_resources.py --list                                   # live version per model
```

```bat
:: Windows Command Prompt
cd <repo>\core-pipeline
.venv\Scripts\activate.bat
python ..\utilities\publish_resources.py --all --version <YYYY-MM-DD> --dry-run
python ..\utilities\publish_resources.py --all --version <YYYY-MM-DD>
python ..\utilities\publish_resources.py --list
```

One model only: `--model <name>` in place of `--all`. Pods take a new version on their next start (step 4.4).
To roll back, publish the old folder again under a new version.

## 3. Deploy on the VM

```bash
# Ubuntu VM
cd ~/advantmed-imaging-pipeline/core-pipeline
docker compose up -d --build
curl -fsS localhost:8001/ready && curl -s localhost:8001/health | python3 -m json.tool | head -40

cd ../review-ui
docker compose up -d --build
curl -fsS localhost:4000/docs > /dev/null && echo review-ui-up
```

No new `.env` key is needed today. `.env` must still match `.env.example` (same keys, same order).

## 4. Deploy on AKS

1. **Optional, to keep today's Cosmos output viewable:** raise `DEPLOYMENT_VERSION` (for example `1.0` to `1.1`) in
   the worker and orchestrator ConfigMaps (`apps/worker/.env.development`, `apps/orchestrator_api/.env.development`).
   The first write of a chart under the new version keeps its old output as `@1.0`; the profile menu's Deployment
   picker switches between them. Leave it at `1.0` to overwrite.
2. Build the four images from aks-deployment `aff4c6a`:

   ```bash
   cd aipoc-imaging-frontend && docker build -t ai-poc-img-frontend .
   cd ../aipoc-imaging-service
   docker build -f Dockerfile.api    -t ai-poc-img-orc-api .
   docker build -f Dockerfile.ui-api -t ai-poc-img-ui-api .
   docker build -f Dockerfile.worker -t ai-poc-img-worker .   # worker and worker-large
   ```

3. Push them to the registry and roll them out through the Azure DevOps release as usual.
4. If models were published (step 2b), restart the workers so they pull the new version:
   `kubectl rollout restart deployment/<worker> deployment/<worker-large> -n <namespace>`.

## 5. Postgres: the pending SQL (optional, by hand)

The code runs with or without these. Back up first, then apply in this order:

```bash
# Ubuntu VM
cd ~/advantmed-imaging-pipeline
pg_dump "$DATABASE_URL" -Fc -f backup_2026-12-27.dump
for f in chart_spanish_share pipeline_stage_cleanup drop_part2 drop_unused_columns drop_confidence_calibration; do
  psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f schema/pending/2026-12-27_$f.sql || break
done
psql "$DATABASE_URL" -c "SELECT stage_name, pass_no, seq FROM pipeline_stage ORDER BY seq;"
```

```bat
:: Windows Command Prompt
pg_dump "%DATABASE_URL%" -Fc -f backup_2026-12-27.dump
for %f in (chart_spanish_share pipeline_stage_cleanup drop_part2 drop_unused_columns drop_confidence_calibration) do psql "%DATABASE_URL%" -v ON_ERROR_STOP=1 -f schema\pending\2026-12-27_%f.sql
psql "%DATABASE_URL%" -c "SELECT stage_name, pass_no, seq FROM pipeline_stage ORDER BY seq;"
```

What each file does: [schema/pending/README.md](../../schema/pending/README.md). An empty `pipeline_stage` makes
`/ready` return 503: the last query must list the stages.

## 6. Cosmos: check, clear, copy

All from `db-utilities/`, with core-pipeline's venv (its Cosmos code writes the same documents the pipeline does).
`charts.txt` = one chart name per line. Every command without `--yes` only counts.

```bash
# Mac / Ubuntu VM
cd <repo>/db-utilities
PY=../core-pipeline/.venv/bin/python
```

```bat
:: Windows Command Prompt
cd <repo>\db-utilities
set PY=..\core-pipeline\.venv\Scripts\python.exe
```

### 6a. Check access

```bash
python3 ../utilities/cosmos_containers.py check --read-only    # every container readable
python3 ../utilities/cosmos_containers.py check                # also writes and deletes one probe doc
```

```bat
python ..\utilities\cosmos_containers.py check --read-only
```

### 6b. Clear charts (optional)

Choose one. Each first prints counts; add `--yes` to delete (it asks you to type the database name). Deleted
documents cannot be brought back: copy them first (6c, `copy-to-postgres`) if they may be needed.

| Goal | Command (bash; in cmd use `%PY%`) |
|---|---|
| Count only, some charts | `$PY -m dbutil clear --db cosmos --chart-list charts.txt` |
| Clear some charts | `$PY -m dbutil clear --db cosmos --chart-list charts.txt --yes` |
| Clear every chart | `$PY -m dbutil clear --db cosmos --all --yes` |
| Clear one kept older deployment only | `$PY -m dbutil clear --db cosmos --all --deployment 1.0 --yes` |
| Also the manifest and ground truth | add `--everything` (users always stay) |

A clear removes each chart's chart doc, pages, runs (jobs and usage) and its `metrics` cost, summary and score docs.
Manifest, ground truth (reviewer and QA) and users stay unless `--everything`.

### 6c. Fill Cosmos again

- **Re-run** (step 7): with `DB_BACKEND=cosmos` or `both` the pipeline writes Cosmos itself. Nothing else to do.
- **Or copy from Postgres** (charts already run there):

  ```bash
  $PY -m dbutil copy-to-cosmos --chart-list charts.txt --dry-run              # counts
  $PY -m dbutil copy-to-cosmos --chart-list charts.txt                        # or --all, --since-last
  $PY -m dbutil copy-to-cosmos --chart-list charts.txt --deployment 1.1       # stamp a deployment version
  ```

  QA ground truth is not copied by this job yet.
- **Manifest / ground truth after `--everything`:** load them again with `./load.sh manifest <file>` and
  `./load.sh ground-truth <file>` (Windows: `load.ps1`), which write both databases.

### 6d. Check what is there

The Accuracy page lists every chart that has ground truth. Its first load after a clear or a run is slower once while
the summary and score docs are rebuilt. The profile menu's Deployment picker lists the versions each chart keeps.

## 7. Re-run the reviewed charts

The member changes apply only to charts run after the deploy. Reuse the OCR so Azure Document Intelligence is not
billed again (`skip_ocr`):

```bash
# Ubuntu VM
curl -X POST localhost:8001/api/charts/batch-run -H 'Content-Type: application/json' \
  -d '{"input_type":"blob","container_name":"<container>","input_path":"<input path>","output_path":"<output path>",
       "skip_ocr":true,"chart_list":["<chart 1>","<chart 2>"]}'
curl -s localhost:8001/api/charts/<chart_id>      # progress
```

```bat
:: Windows Command Prompt
curl.exe -X POST localhost:8001/api/charts/batch-run -H "Content-Type: application/json" -d "{\"input_type\":\"blob\",\"container_name\":\"<container>\",\"input_path\":\"<input path>\",\"output_path\":\"<output path>\",\"skip_ocr\":true,\"chart_list\":[\"<chart 1>\",\"<chart 2>\"]}"
```

Leave out `chart_list` to run the whole drop. A chart with no OCR yet is OCR'd (and billed) whatever `skip_ocr` says.

## 8. Check the results

1. **Accuracy page.** Note the headline numbers before the review-ui deploy (step 3/4) and compare after it, same
   charts and ground truth: scoring alone should not move them. After the re-run (step 7) the member numbers may move.
2. **Member pages.** In `staging/llm_checks.csv` (member rows) and Page Details:
   - a labelled name ("Name (Legal name: Name)"): one name, the manifest's form, else the plain name;
   - two DOBs: both shown, the manifest's first, match No, Accuracy DOB side No;
   - a second patient name scored 0.75 to 0.80: sent to the LLM (`mem.two_people`).
3. **Member LLM volume.** M4 is on again and the cut went down: compare the member rows of `staging/llm_usage.csv`
   (and the LLM cost page) with an earlier run.

## 9. Open items

| Item | What is needed |
|---|---|
| SonarQube | Your answers: the client's quality gate, and which repo is scanned |
| Browser scorer | Retire `accuracy.ts` scoring from the Accuracy page once step 8.1 shows equal numbers (it still scores QA ground truth and the chart view's ticks) |
| `docs/specials/MEMBER_LOGIC.md` | Written 2026-11-19, before the member LLM: replace with the member doc or delete |
| QA ground truth copies | `copy-to-cosmos` / `copy-to-postgres` do not copy QA ground truth yet |
| `publish_resources.py --canon` | Uploads only top-level `.json`, not `llm_packs/*.txt`: fix before ever setting `RESOURCES_CANON_FROM_BLOB=true` |
| Excel compare presence labels | A Yes / No label checks that a value exists, not that it is the member's |
| Postgres retirement | Decide when everything runs on Cosmos only; until then database changes go to `schema/pending/` |
