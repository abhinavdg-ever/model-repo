# Copying data between Postgres and Cosmos

Two one-off jobs in `db-utilities` move data between the databases. On the VM both run from the
`db-utilities` folder as `docker compose run --rm db-utilities <command> ...`.

| Command | From | To | Use it for |
|---|---|---|---|
| `copy-to-cosmos` | Postgres | Cosmos | Moving history, ground truth, manifests and users into Cosmos |
| `copy-to-postgres` | Cosmos | Postgres | Bringing charts run on AKS back into Postgres |

Every write is an upsert, so running a copy again is always safe. Both print progress as they go (`[i/N]` per
chart, and counts with % and time left), also through Docker logs.

## copy-to-cosmos: what to copy

It copies only what you tag. Tags can be combined.

| Tag | Copies |
|---|---|
| `--results` | The chart, its pages and every result, runs / jobs, usage and cost |
| `--manifest` | Manifest rows (the member each chart is for) |
| `--ground-truth` | Page labels with their save history, member decision, encounters, the Reviewed mark, allocation |
| `--users` | Every user and their last 50 sign-ins |
| `--deletions` | The chart deletion log |

**No tag** = results + manifest + ground truth + deletions. **Users are copied only with `--users`.**

## copy-to-cosmos: which charts

| Flag | Charts |
|---|---|
| `--chart NAME` | One chart (repeatable) |
| `--chart-list FILE` | The chart names in a .txt, one per line. With `--all` / `--since-last` / `--changed-since` it narrows them to the list |
| `--all` | Every chart in Postgres |
| `--changed-since YYYY-MM-DD` | Charts changed after that date, plus charts whose live copy to Cosmos failed |
| `--since-last` | Charts changed since the last full copy, plus failed live copies |

`--results` needs one of these. `--manifest`, `--ground-truth`, `--users` and `--deletions` on their own need
none: they cover every chart that has that data.

Other options: `--dry-run` (counts only, writes nothing), `--skip-existing` (skip charts Cosmos already has),
`--limit N`, `--workers N` (charts in parallel, default 2; lower it if Cosmos throttles), `--deployment VERSION`
(stamp a deployment version).

## Common commands on the VM

```bash
# Counts only, nothing written
docker compose run --rm db-utilities copy-to-cosmos --all --dry-run

# Everything except users, every chart
docker compose run --rm db-utilities copy-to-cosmos --all

# Users only / manifest and users
docker compose run --rm db-utilities copy-to-cosmos --users
docker compose run --rm db-utilities copy-to-cosmos --manifest --users

# Ground truth only, every chart / some charts
docker compose run --rm db-utilities copy-to-cosmos --ground-truth
docker compose run --rm db-utilities copy-to-cosmos --ground-truth --chart-list /data/charts.txt

# Chart results only
docker compose run --rm db-utilities copy-to-cosmos --all --results

# Regular catch-up: what changed since the last full copy
docker compose run --rm db-utilities copy-to-cosmos --since-last

# Resume a big copy that stopped
docker compose run --rm db-utilities copy-to-cosmos --all --skip-existing
```

## Things to know before copying

- **Start with `--dry-run`.** It reads Postgres and prints the counts without writing anything.
- **Postgres wins.** A copied chart's documents are replaced by the Postgres copy, and documents Postgres no longer
  has are removed. Ground truth entered only in Cosmos for a copied chart is lost, so leave those charts out with
  `--chart-list`.
- **The `--since-last` mark** moves only on a full copy (results + manifest + ground truth + deletions, not narrowed
  by a chart list), so a partial copy never makes the next `--since-last` skip changes. The first time, run
  `--all` once.
- **Counts are checked.** Each chart is read back from Cosmos and compared with Postgres. A mismatch prints
  `COUNT MISMATCH` and the run exits 1; re-run those charts.
- **Pacing (`--max-ru N`, default 50; `--rate N`, default 10).** At most N request units a second, measured from
  what Cosmos charges each write, and at most N requests a second, all workers together. 50 RU/s leaves half of a
  100 RU/s database for the UI and the pipeline; raise it with the throughput (e.g. `--max-ru 2000` at 4000 RU/s).
  `0` = no limit.
- **Throttling.** A request Cosmos refuses as too many (429: the database's RU/s is used up) is retried up to
  100 times, waiting up to 5 minutes in all, so a copy slows down instead of stopping. Lower `--workers` if it
  keeps happening, or raise the database's throughput.
- **One bad chart doesn't stop the rest.** It prints `FAILED` and the copy carries on.
- **Deployment versions.** The copy stamps `--deployment VERSION`, else the chart's version in Cosmos, else
  `DEPLOYMENT_VERSION` (default 1.0). Copying under a new version keeps the old output as an older version.
- **Settings.** `DATABASE_URL` and the `COSMOS_*` settings come from `db-utilities/.env`, else `core-pipeline/.env`.

## copy-to-postgres (Cosmos to Postgres)

Chart results only, one chart per transaction. No tags.

```bash
docker compose run --rm db-utilities copy-to-postgres --chart-list /data/charts.txt --dry-run   # Cosmos counts only
docker compose run --rm db-utilities copy-to-postgres --chart-list /data/charts.txt             # only these charts
docker compose run --rm db-utilities copy-to-postgres --all                                     # every chart in Cosmos
```

- **Copied:** the chart, its pages, every page result (OCR, quality, blank / junk, DOS, page type, encounter,
  continuity, Final, Final (LLM), signature, member) and the member summary. A chart's result rows in Postgres are
  replaced by Cosmos's.
- **Not copied:** jobs and run usage, ground truth, users, manifest. Postgres ground truth is never touched.
- **Versions:** only each chart's newest run; older deployment versions stay in Cosmos.
- **Ids:** Postgres keeps its own ids. Pages Postgres has and Cosmos doesn't are kept and reported.
- A chart whose counts differ is reported and the run exits 1.

## Counting documents in Cosmos

Azure Portal → the Cosmos account → **Data Explorer** → database (`COSMOS_DATABASE`, default `imaging`) → the
container → **New SQL Query**.

`SELECT VALUE COUNT(1) FROM c` counts every document, including kept older versions (ids with `@`) and helper
documents. To match what the UI shows:

| What | Container | Query |
|---|---|---|
| Charts | `charts` | `SELECT VALUE COUNT(1) FROM c WHERE c.id = 'chart'` |
| Pages (current version) | `pages` | `SELECT VALUE COUNT(1) FROM c WHERE NOT CONTAINS(c.id, '@')` |
| Ground-truth pages | `ground_truth` | `SELECT VALUE COUNT(1) FROM c WHERE STARTSWITH(c.id, 'page-')` |
| Charts with review / allocation | `ground_truth` | `SELECT VALUE COUNT(1) FROM c WHERE c.id = 'chart'` |
| Allocated charts | `ground_truth` | `SELECT VALUE COUNT(1) FROM c WHERE c.id = 'chart' AND IS_DEFINED(c.allocation.user_id)` |
| Jobs | `runs` | `SELECT VALUE COUNT(1) FROM c WHERE c.type = 'job'` |
| Manifest rows | `manifest` | `SELECT VALUE COUNT(1) FROM c` |
| Users | `users` | `SELECT VALUE COUNT(1) FROM c` |

For one chart, add `AND c.chart_name = '<chart>'`: the query then stays in one partition and costs less.
