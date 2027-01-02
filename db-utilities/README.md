# db-utilities

One-off jobs that load reference data into the shared database. A separate deployment:
its own code, Docker image and `.env`. It is not part of core-pipeline or review-ui and
shares only the tables (`schema/schema.sql`).

| Job | Loads | Into |
|---|---|---|
| `manifest` | batch manifests (`metadata_R1_B1.csv`, .xlsx): a file, a folder, or a Blob prefix | `manifest_member_list` (upsert per record id + member) |
| `metadata-extra` | fills the batch CSVs from the client's `metadata_extra.csv` dump; `--load` then loads them | the CSV files, then `manifest_member_list` |
| `ground-truth` | the client's page ground truth (CSV / XLSX, a file or folder) | `page_ground_truth` (+ a `bulk_upload` entry per page) |
| `sequence` | only the Sequence column of a ground-truth sheet | `page_ground_truth.page_sequence` |
| `copy-to-cosmos` | from Postgres, by tag: results (pages, jobs, usage), manifest, ground truth, users, deletions | Cosmos |
| `copy-to-postgres` | charts whole from Cosmos (pages, every result, member summary) | Postgres |
| `clear` | deletes charts (some or all) | Postgres, Cosmos or both |

Copy guide (tags, chart selection, safety, Cosmos count queries): [`docs/specials/COPY_DATA.md`](../docs/specials/COPY_DATA.md).

Every job upserts, so running it again is safe. A manifest can be loaded before or after
its charts run: `record_id` is the chart name, and member verification reads the table.

## Quick load: one command (Postgres and Cosmos)

```bash
# Mac / Ubuntu VM
./load.sh manifest     /path/to/metadata_R1_B1.csv
./load.sh ground-truth /path/to/ground_truth.csv
./load.sh manifest     /path/to/metadata_R1_B1.csv --to postgres     # or --to cosmos
```

```powershell
# Windows (PowerShell)
.\load.ps1 manifest     C:\data\metadata_R1_B1.csv
.\load.ps1 ground-truth C:\data\ground_truth.csv
.\load.ps1 manifest     C:\data\metadata_R1_B1.csv -To postgres
```

- Writes to **both Postgres and Cosmos** by default (`--to` / `-To` picks one). Without it,
  `DB_BACKEND` in `.env` decides.
- A file, an `.xlsx`, or a folder of them. With Docker running it copies the file into
  `./input` and uses the image; otherwise it uses `.venv` (made on first use).
- Column templates: `templates/manifest_template.csv` (one row per member: `recordId` is the
  chart name) and `templates/ground_truth_template.csv` (one row per page: `Chart_Name`, `Id` =
  page number or file stem). Only the columns a sheet has are written.
- `.env` needs `DATABASE_URL` and the `COSMOS_*` values (the same as `core-pipeline/.env`).

## Docker (the VM)

```bash
# Ubuntu VM, once
cd ~/advantmed-imaging-pipeline/db-utilities
cp .env.example .env            # DATABASE_URL and AZURE_STORAGE_* as in core-pipeline/.env
docker compose build

# each load: put the file in ./input (read-only at /input), then
docker compose run --rm db-utilities manifest --local /input/metadata_R1_B1.csv
docker compose run --rm db-utilities manifest --local /input/                 # every file in the folder
docker compose run --rm db-utilities manifest --blob-prefix Manifests/R1/     # straight from Blob
docker compose run --rm db-utilities metadata-extra --metadata-dir /input --load
docker compose run --rm db-utilities ground-truth --local /input/ground_truth.xlsx
docker compose run --rm db-utilities sequence /input/ground_truth.csv --dry-run
```

`/input` is read-only, so `metadata-extra` without `--dry-run` needs a writable mount:
`docker compose run --rm -v "$PWD/input:/input" db-utilities metadata-extra --metadata-dir /input --load`.

```powershell
# Windows (PowerShell), Docker Desktop
cd db-utilities
Copy-Item .env.example .env
docker compose build
docker compose run --rm db-utilities manifest --local /input/metadata_R1_B1.csv
docker compose run --rm db-utilities ground-truth --local /input/ground_truth.xlsx
```

## Without Docker (Mac)

```bash
cd db-utilities
python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
cp .env.example .env
python -m dbutil manifest --local "/path/to/metadata_R1_B1.csv"
python -m dbutil ground-truth --local "/path/to/ground_truth.xlsx"
python -m dbutil                                    # lists the jobs
```

Each job prints a JSON summary: files read, rows inserted / updated / skipped, charts.

## Copy between Postgres and Cosmos, and clear either

Run with core-pipeline's venv: the copies use its Cosmos store code, so the documents match what
the pipeline writes. `charts.txt` = one chart name per line (`#` comments ignored).

```bash
cd db-utilities
PY=../core-pipeline/.venv/bin/python          # Windows: ..\core-pipeline\.venv\Scripts\python.exe

$PY -m dbutil copy-to-cosmos   --chart-list charts.txt --dry-run   # counts only
$PY -m dbutil copy-to-cosmos   --chart-list charts.txt             # or --all, --since-last
$PY -m dbutil copy-to-cosmos   --chart-list charts.txt --deployment 1.1   # stamp a deployment version
$PY -m dbutil copy-to-cosmos   --users                             # every user only
$PY -m dbutil copy-to-cosmos   --manifest                          # every manifest row only
$PY -m dbutil copy-to-cosmos   --ground-truth                      # every chart's ground truth only
$PY -m dbutil copy-to-cosmos   --ground-truth --chart-list charts.txt   # ground truth of these charts only
$PY -m dbutil copy-to-cosmos   --all --results                     # chart results only (pages, runs, usage, cost)
```

What to copy: `--results` (chart, pages, every result, runs / jobs, usage, cost), `--manifest`, `--ground-truth`
(page labels + history, member decision, encounters, reviewed mark, allocation), `--users`, `--deletions`. Combine
any. None given = results + manifest + ground truth + deletions; **users only with `--users`**. Which charts:
`--chart` / `--chart-list` / `--all` / `--changed-since` / `--since-last` (manifest / ground truth / users /
deletions alone need none: every chart that has them). The `--since-last` mark moves only on a full copy.

```bash
$PY -m dbutil copy-to-postgres --chart-list charts.txt --dry-run
$PY -m dbutil copy-to-postgres --chart-list charts.txt             # or --all

$PY -m dbutil clear --db both --chart-list charts.txt              # counts only
$PY -m dbutil clear --db both --chart-list charts.txt --yes        # asks for the database name
$PY -m dbutil clear --db cosmos --all --yes                        # every chart
$PY -m dbutil clear --db cosmos --all --deployment 1.0 --yes       # one kept older deployment only
```

- **Names:** Postgres keeps its column names; Cosmos keeps its own field names. One map,
  `FINAL_TO_COSMOS` in `core-pipeline/common/db/cosmos_store.py`, renames them on the way in and
  back on the way out, so the two copies match column for column.
- **copy-to-postgres** matches charts by name and pages by chart + page name, maps Cosmos ids to
  Postgres ids and replaces each chart's result rows. Postgres ground truth is never touched.
- **clear** removes the chart, its pages, results, jobs and usage. The manifest, ground truth and
  users stay unless `--everything` (users always stay). In Cosmos the charts' cost and summary docs
  (`metrics`) go too. Without `--yes` it only counts.
- **Deployment versions (Cosmos only):** `copy-to-cosmos` stamps `--deployment`, else the chart's own
  version in Cosmos, else `DEPLOYMENT_VERSION` (default 1.0); a new version keeps the old output as
  `chart@<old>` / `page-<id>@<old>`, and kept versions are never pruned. `copy-to-postgres` copies each
  chart's newest run. `clear --deployment V` deletes just that kept older version.
