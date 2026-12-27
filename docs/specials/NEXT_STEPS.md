# Next steps after the 2026-12-27 changes

What to do, in order, now that monorepo `ac7723a7`, review-ui-client `15c5f53` and aks-deployment `aff4c6a` are
pushed. Commands come in two forms: Windows Command Prompt (cmd.exe) and the Ubuntu VM (bash). Values are
placeholders: use your own.

## What changed today

| Area | Change | Needs |
|---|---|---|
| Member LLM | Second-name / second-DOB cut 0.75 (was 0.80); MANIFEST in every member prompt, used with caution; a name with a labelled form (legal, preferred, AKA, maiden, original) gives one name; two different DOBs mean match No and Final (LLM) shows every DOB; `mem.two_dobs` (M4) always sent | Re-run charts |
| Accuracy | Scored on the backend (`review-ui/backend/app/services/accuracy_scoring`, a port of `accuracy.ts`); `/api/accuracy` returns `scored` per chart; on Cosmos, score docs in `metrics` partition `score` | review-ui redeploy |
| Calibration | Removed: High / Medium / Low from the fixed cut-offs only | review-ui redeploy; optional SQL |
| Deployment versions | `DEPLOYMENT_VERSION` stamped on Cosmos docs; the previous version kept as `@old`; picker in the profile menu | Cosmos only |
| db-utilities | `copy-to-cosmos --deployment`, `clear --deployment`, metrics docs cleared too | Nothing to run |

## 1. Deploy to the VM

Follow [VM_GUIDE.md](VM_GUIDE.md): GitHub ZIP on the Windows laptop, robocopy into the Azure DevOps folder with the
DevOps `.gitignore`, push, then pull and rebuild on the VM.

```bash
# Ubuntu VM
cd ~/advantmed-imaging-pipeline && git pull
cd core-pipeline && docker compose up -d --build && curl -fsS localhost:8001/ready
cd ../review-ui && docker compose up -d --build
```

Check `curl -s localhost:8001/health` names no missing feature. `.env` needs no new key today
(`DEPLOYMENT_VERSION` was added earlier; only Cosmos reads it).

## 2. Deploy to AKS

Build and roll out the images from aks-deployment `aff4c6a` (worker, orchestrator, review-ui API, frontend) as
usual. Models did not change: no `/publish_models` run is needed.

To keep the current Cosmos output viewable after the re-runs, raise `DEPLOYMENT_VERSION` (for example `1.0` to `1.1`)
in the worker and orchestrator config before re-running. The first write under the new version keeps the old output
as `@1.0`, and the profile menu's Deployment picker switches between them.

## 3. Postgres: the pending SQL (optional, by hand)

The code runs with or without these. Back up first, then apply in this order:

```bash
# Ubuntu VM
pg_dump "$DATABASE_URL" -Fc -f backup_2026-12-27.dump
for f in chart_spanish_share pipeline_stage_cleanup drop_part2 drop_unused_columns drop_confidence_calibration; do
  psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f schema/pending/2026-12-27_$f.sql || break
done
```

```bat
:: Windows Command Prompt
pg_dump "%DATABASE_URL%" -Fc -f backup_2026-12-27.dump
for %f in (chart_spanish_share pipeline_stage_cleanup drop_part2 drop_unused_columns drop_confidence_calibration) do psql "%DATABASE_URL%" -v ON_ERROR_STOP=1 -f schema\pending\2026-12-27_%f.sql
```

What each file does: [schema/pending/README.md](../../schema/pending/README.md).

## 4. Re-run the reviewed charts

The member changes apply only to charts run after the deploy. Re-use the OCR so Azure Document Intelligence is not
billed again:

```bash
# Ubuntu VM
curl -X POST localhost:8001/api/charts/batch-run -H 'Content-Type: application/json' \
  -d '{"input_type":"blob","container_name":"<container>","input_path":"<input path>","output_path":"<output path>","skip_ocr":true}'
```

```bat
:: Windows Command Prompt
curl.exe -X POST localhost:8001/api/charts/batch-run -H "Content-Type: application/json" -d "{\"input_type\":\"blob\",\"container_name\":\"<container>\",\"input_path\":\"<input path>\",\"output_path\":\"<output path>\",\"skip_ocr\":true}"
```

Add `"chart_list": [...]` to run only the reviewed charts.

## 5. Check the results

1. **Accuracy page.** Note the headline numbers before the review-ui deploy and compare after it, on the same charts
   and ground truth: they should be identical (the backend scorer matched the browser on ~120k test pages). On
   Cosmos the first load after a run is slower once while the score docs are built.
2. **Member pages.** In `staging/llm_checks.csv` (member rows) and the Page Details, look at:
   - a page with a labelled name ("Name (Legal name: Name)"): one name, the manifest's form;
   - a page with two DOBs: both shown, the manifest's first, match No;
   - a second patient name scored 0.75 to 0.80: now sent to the LLM (`mem.two_people`).
3. **Member LLM volume.** M4 is on again and the cut went down, so more member calls are expected: compare the member
   rows of `staging/llm_usage.csv` with an earlier run.

## 6. Open items

| Item | What is needed |
|---|---|
| SonarQube | Your answers: the client's quality gate, and which repo is scanned (aks-deployment or the monorepo) |
| Browser scorer | Retire `accuracy.ts` scoring from the Accuracy page once step 5.1 shows equal numbers (it still scores QA ground truth and the chart view's ticks) |
| `docs/specials/MEMBER_LOGIC.md` | Written 2026-11-19, before the member LLM: replace it with the member doc ("Member name, DOB and ID: extraction, LLM, confidence and scoring") or delete it |
| QA ground truth copies | The db-utilities copy jobs (`copy-to-cosmos`, `copy-to-postgres`) do not copy QA ground truth yet |
| Excel compare presence labels | A Yes / No label checks that a value exists, not that it is the member's (the Accuracy view checks identity) |
| Postgres retirement | Decide when review-ui and core-pipeline switch to Cosmos only; until then new database changes go to `schema/pending/` |
