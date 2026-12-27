# Next steps: the release runbook

One checklist for every release, in three parts: **Monorepo** (core-pipeline and our review-ui on the VM),
**Client UI** (review-ui-client on the VM, ports 5000 / 5001) and **AKS**. Each part runs top to bottom; skip a step
marked *only when* if it does not apply. Commands come as Windows Command Prompt (cmd.exe) and Ubuntu VM (bash);
`<angle brackets>` are placeholders.

## This release (2026-12-27)

Pushed: monorepo `a2d9a150`, review-ui-client `15c5f53`, aks-deployment `78fe57d`.

| Part | Change | Steps needed |
|---|---|---|
| Monorepo | Member LLM: second-name / second-DOB cut 0.75 (was 0.80); MANIFEST in every member prompt, used with caution; a name with a labelled form (legal, preferred, AKA, maiden, original) gives one name; two different DOBs mean match No, Final (LLM) shows every DOB; `mem.two_dobs` (M4) always sent | A1, A3, A5, A6 |
| Monorepo | Accuracy scored on the backend (`review-ui/backend/app/services/accuracy_scoring`) | A1, A3, A6 |
| Monorepo | Calibration removed (High / Medium / Low from fixed cut-offs); `schema/pending/` holds 5 optional SQL files | A4 (optional) |
| Monorepo | db-utilities: `copy-to-cosmos --deployment`, `clear --deployment`, clear removes `metrics` docs too | none |
| Client UI | The same review-ui changes (backend scoring, two-DOB rule, calibration removed, deployment picker) | B2, B3, B4 |
| AKS | All of the above; Cosmos score docs in `metrics` partition `score`; `DEPLOYMENT_VERSION` keeps older output as `@<old>` | C2, C4, C5, C7, C8; C6 optional |
| All | No model changed | A2 / C3 not needed |

The prompts live in `core-pipeline/resources/canon/` and ship inside the code and the images. AKS reads the canon
from the image (`RESOURCES_CANON_FROM_BLOB=false`): keep it so, because `publish_resources.py --canon` uploads only
top-level `.json` files, not `llm_packs/*.txt`.

---

## A. Monorepo (VM: core-pipeline and review-ui)

### A1. Get the code onto the VM

1. Windows laptop: download the GitHub ZIP of `main` (model-repo), unzip it, robocopy it into the Azure DevOps
   folder with the DevOps `.gitignore`, commit and push. The exact robocopy lines: [VM_GUIDE.md](VM_GUIDE.md) section 5.
2. VM:

```bash
cd ~/advantmed-imaging-pipeline && git pull && git log --oneline -1
```

### A2. Models (only when a model changed or `/health` reports one missing)

Weights are never in git. Copy the folders under `core-pipeline/models/` from a host that has them:

```bash
# Mac -> VM
cd "<repo>/core-pipeline"
find models -name '._*' -delete
scp -r models/<folder> <user>@<vm>:~/advantmed-imaging-pipeline/core-pipeline/models/     # or models/* for all
```

```bat
:: Windows Command Prompt -> VM
cd <repo>\core-pipeline
scp -r models\<folder> <user>@<vm>:~/advantmed-imaging-pipeline/core-pipeline/models/
```

Folders the pipeline loads: `blank-junk`, `continuity`, `docling`, `encounter`, `hw`, `kv-extraction`,
`layout_heron`, `ner`, `page-family`, `rapidocr`, `semantic-model`, `sequencing`, `signature_detr`. `*_before_*`
folders are old copies: never copy them.

### A3. Deploy

```bash
# VM
cd ~/advantmed-imaging-pipeline
python3 utilities/env_sync.py core-pipeline        # only when .env.example gained keys: .env in its order, values kept
python3 utilities/env_sync.py review-ui
cd core-pipeline && docker compose up -d --build
curl -fsS localhost:8001/ready && curl -s localhost:8001/health | python3 -m json.tool | grep -i ready   # all true
cd ../review-ui && docker compose up -d --build
curl -fsS localhost:4000/docs > /dev/null && echo review-ui-up
```

### A4. Postgres changes (only when `schema/pending/` has new files; optional)

The code runs with or without them. Back up, apply in date order, check `pipeline_stage` still lists the stages
(empty = `/ready` 503). This release's files:

```bash
# VM (Postgres in the postgres-db container)
docker exec postgres-db pg_dump -U postgres -d <database> -Fc -f /tmp/backup_2026-12-27.dump
docker cp ~/advantmed-imaging-pipeline/schema postgres-db:/tmp/schema
for f in chart_spanish_share pipeline_stage_cleanup drop_part2 drop_unused_columns drop_confidence_calibration; do
  docker exec postgres-db psql -U postgres -d <database> -v ON_ERROR_STOP=1 -f /tmp/schema/pending/2026-12-27_$f.sql || break
done
docker exec postgres-db psql -U postgres -d <database> -c "SELECT stage_name, pass_no, seq FROM pipeline_stage ORDER BY seq;"
```

```bat
:: Windows Command Prompt, with psql and DATABASE_URL set
pg_dump "%DATABASE_URL%" -Fc -f backup_2026-12-27.dump
for %f in (chart_spanish_share pipeline_stage_cleanup drop_part2 drop_unused_columns drop_confidence_calibration) do psql "%DATABASE_URL%" -v ON_ERROR_STOP=1 -f schema\pending\2026-12-27_%f.sql
```

What each file does: [schema/pending/README.md](../../schema/pending/README.md).

### A5. Re-run charts (only when pipeline logic changed)

`skip_ocr` reuses the OCR, so Azure Document Intelligence is not billed again (a chart with no OCR yet is still
OCR'd). Leave out `chart_list` to run the whole drop.

```bash
# VM
curl -X POST localhost:8001/api/charts/batch-run -H 'Content-Type: application/json' \
  -d '{"input_type":"blob","container_name":"<container>","input_path":"<input path>","output_path":"<output path>",
       "skip_ocr":true,"chart_list":["<chart 1>","<chart 2>"]}'
curl -s localhost:8001/api/charts/<chart_id>      # progress
```

```bat
curl.exe -X POST localhost:8001/api/charts/batch-run -H "Content-Type: application/json" -d "{\"input_type\":\"blob\",\"container_name\":\"<container>\",\"input_path\":\"<input path>\",\"output_path\":\"<output path>\",\"skip_ocr\":true,\"chart_list\":[\"<chart 1>\"]}"
```

### A6. Check

1. **Accuracy page (4001):** note the headline numbers before the deploy, compare after on the same charts and
   ground truth. This release: backend scoring alone must not move them; the re-run may move member numbers.
2. **This release's member pages** (`staging/llm_checks.csv` member rows, Page Details): a labelled name shows one
   name (the manifest's form, else the plain one); two DOBs show both, the manifest's first, match No; a second
   patient name scored 0.75–0.80 now goes to the LLM.
3. **LLM volume:** compare the member rows of `staging/llm_usage.csv` (and the LLM cost page) with an earlier run.

---

## B. Client UI (review-ui-client: ports 5000 / 5001, database `imaging_outputs_client`)

Its `backend/` and `frontend/` are copies of review-ui: change review-ui, never the client repo.

### B1. Sync and push (Mac; only when review-ui changed)

```bash
cd "<repo>"                                   # monorepo, review-ui committed first
bash utilities/sync_client_ui.sh              # copies review-ui's committed backend + frontend
cd review-ui-client
find . -name '._*' -delete
git add -A backend frontend && git commit -m "Sync from review-ui: <what>" && git push origin main
```

### B2. Get it to Azure DevOps (Windows)

```bat
cd /d %USERPROFILE%\Downloads
rmdir /s /q ui-temp-main 2>nul
tar -xf ui-temp-main.zip
robocopy "%USERPROFILE%\Downloads\ui-temp-main" "C:\work\client-ui-devops" /MIR /NFL /NDL /NP /XF .env .env.bak-* ._* /XD .git node_modules .venv "%USERPROFILE%\Downloads\ui-temp-main\data" "C:\work\client-ui-devops\data"
```

(ZIP from github.com/abhinavdg-ever/ui-temp → Code → Download ZIP.) Then push `C:\work\client-ui-devops` to Azure
DevOps as usual.

### B3. Deploy on the VM

```bash
cd <client-ui folder>
git pull
python3 ~/advantmed-imaging-pipeline/utilities/env_sync.py .        # .env in the example's order, values kept
docker compose up -d --build
curl -fsS localhost:5000/health && echo OK
```

Database changes for the client database follow A4 with `-d imaging_outputs_client` (optional; same files).

### B4. Check

Open port 5001: Page Details shows one **Algorithm** column; the Accuracy page loads and its numbers match before
and after the deploy.

---

## C. AKS (aks-deployment: Cosmos only)

### C1. Sync from the monorepo (Mac; every release)

```bash
cd "<aks repo>"
bash tools/sync_from_monorepo.sh             # must exit 0 (cosmos_only check, no VM hosts)
find . -name '._*' -not -path './.git/*' -delete
git diff | grep '^+' | grep -ciE 'postgres|psycopg|psql'     # must print 0
# frontend changed: type check
ln -s "<repo>/review-ui/frontend/node_modules" aipoc-imaging-frontend/node_modules
(cd aipoc-imaging-frontend && npx tsc --noEmit -p .); rm aipoc-imaging-frontend/node_modules
git add -A && git commit -m "Sync from monorepo @ <commit>" && git push origin main
```

### C2. Deployment version (only to keep the current Cosmos output viewable)

Raise `DEPLOYMENT_VERSION` (for example `1.0` → `1.1`) in `apps/worker/.env.development` and
`apps/orchestrator_api/.env.development` (the ConfigMaps). The first write of each chart under the new version keeps
its old output as `@1.0`; the profile menu's Deployment picker switches between them. Leave it unchanged to overwrite.

### C3. Models (only when a model changed)

The workers (`RESOURCES_FROM_BLOB=true`) download models from Blob container `imaging-models` when they start.
From the Mac with storage keys in `core-pipeline/.env` (or ask Claude Code for `/publish_models`):

```bash
cd "<repo>/core-pipeline" && source .venv/bin/activate
find models -name '._*' -delete
python ../utilities/publish_resources.py --model <name> --version <YYYY-MM-DD> --dry-run   # or --all (about 5 GB)
python ../utilities/publish_resources.py --model <name> --version <YYYY-MM-DD>
python ../utilities/publish_resources.py --list
```

```bat
cd <repo>\core-pipeline
.venv\Scripts\activate.bat
python ..\utilities\publish_resources.py --model <name> --version <YYYY-MM-DD> --dry-run
python ..\utilities\publish_resources.py --model <name> --version <YYYY-MM-DD>
python ..\utilities\publish_resources.py --list
```

Roll back: publish the old folder again under a new version.

### C4. Build the images

```bash
cd aipoc-imaging-frontend && docker build -t ai-poc-img-frontend .
cd ../aipoc-imaging-service
docker build -f Dockerfile.api    -t ai-poc-img-orc-api .
docker build -f Dockerfile.ui-api -t ai-poc-img-ui-api .
docker build -f Dockerfile.worker -t ai-poc-img-worker .     # worker and worker-large
```

### C5. Release

Push the images to the registry and roll out through the Azure DevOps release. After C3, restart the workers so they
pull the new models: `kubectl rollout restart deployment/<worker> deployment/<worker-large> -n <namespace>`.

### C6. Cosmos: check, clear, copy (optional)

From `db-utilities/` with core-pipeline's venv. `charts.txt` = one chart name per line. Without `--yes` every
command only counts; with it, it asks you to type the database name. Deleted documents cannot be brought back.

```bash
cd "<repo>/db-utilities"
PY=../core-pipeline/.venv/bin/python                         # cmd: set PY=..\core-pipeline\.venv\Scripts\python.exe
python3 ../utilities/cosmos_containers.py check --read-only  # access to every container
```

| Goal | Command (cmd: `%PY%`) |
|---|---|
| Count, some charts | `$PY -m dbutil clear --db cosmos --chart-list charts.txt` |
| Clear some charts | `$PY -m dbutil clear --db cosmos --chart-list charts.txt --yes` |
| Clear every chart | `$PY -m dbutil clear --db cosmos --all --yes` |
| Clear one kept older deployment | `$PY -m dbutil clear --db cosmos --all --deployment 1.0 --yes` |
| Also manifest and ground truth | add `--everything` (users always stay) |
| Copy charts from Postgres | `$PY -m dbutil copy-to-cosmos --chart-list charts.txt --dry-run`, then without `--dry-run` (or `--all`, `--since-last`; `--deployment 1.1` to stamp a version) |
| Reload manifest / ground truth | `./load.sh manifest <file>`, `./load.sh ground-truth <file>` (Windows: `load.ps1`) |

A clear removes each chart's chart doc, pages, runs and `metrics` cost / summary / score docs; manifest, ground truth
(reviewer and QA) and users stay unless `--everything`. `copy-to-cosmos` does not copy QA ground truth yet.

### C7. Re-run charts (only when pipeline logic changed)

Same body as A5, sent to the AKS orchestrator with its key:

```bash
curl -X POST https://<orchestrator host>/api/charts/batch-run -H 'Content-Type: application/json' \
  -H 'X-API-Key: <ORCHESTRATOR_API_KEY>' \
  -d '{"input_type":"blob","container_name":"<container>","input_path":"<input path>","output_path":"<output path>","skip_ocr":true}'
```

### C8. Check

The Accuracy page's first load after a run or clear is slower once while summary and score docs are rebuilt. Then
check as in A6, and the profile menu's Deployment picker lists the versions each chart keeps.

---

## Open items

| Item | What is needed |
|---|---|
| SonarQube | Your answers: the client's quality gate, and which repo is scanned |
| Browser scorer | Retire `accuracy.ts` scoring on the Accuracy page once A6.1 shows equal numbers (it still scores QA ground truth and the chart view's ticks) |
| `docs/specials/MEMBER_LOGIC.md` | Written 2026-11-19, before the member LLM: replace with the member doc or delete |
| QA ground truth copies | `copy-to-cosmos` / `copy-to-postgres` do not copy it yet |
| `publish_resources.py --canon` | Uploads only top-level `.json`, not `llm_packs/*.txt`: fix before setting `RESOURCES_CANON_FROM_BLOB=true` |
| Excel compare presence labels | A Yes / No label checks a value exists, not that it is the member's |
| Postgres retirement | Decide when everything runs on Cosmos only; until then database changes go to `schema/pending/` |
