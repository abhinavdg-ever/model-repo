# temp-cosmos (temporary, 2026-12-28)

Cosmos test / count / clear / copy in one script, `cosmos.py`. Delete this folder when done.

**Settings:** `db-utilities/.env` (already filled in): `COSMOS_ENDPOINT`, `COSMOS_DATABASE`,
`COSMOS_AUTH=entra` (your `az login` user; `managed_identity` on the VM), and `DATABASE_URL` for the copies.
Writing or deleting needs **Cosmos DB Built-in Data Contributor** on the account for whoever signs in
(`whoami` prints the principal id to give the admin).

Windows (Command Prompt), from the repo root:

```
az login
set PY=core-pipeline\.venv\Scripts\python.exe
%PY% temp-cosmos\cosmos.py whoami
%PY% temp-cosmos\cosmos.py check --read-only
%PY% temp-cosmos\cosmos.py check
%PY% temp-cosmos\cosmos.py counts
%PY% temp-cosmos\cosmos.py clear --all --everything
%PY% temp-cosmos\cosmos.py clear --all --everything --yes
copy temp-cosmos\charts.txt.example temp-cosmos\charts.txt
%PY% temp-cosmos\cosmos.py copy-to-cosmos --chart-list temp-cosmos\charts.txt --dry-run
%PY% temp-cosmos\cosmos.py copy-to-cosmos --chart-list temp-cosmos\charts.txt
```

Ubuntu VM (bash): the same with `PY=core-pipeline/.venv/bin/python`, `$PY` and `/`.

| Command | What it does |
|---|---|
| `whoami` | the principal id Cosmos sees (for the role assignment) |
| `check [--read-only]` | per container: read, then write + read + delete a probe document |
| `counts` | documents per container |
| `clear --all \| --chart-list FILE [--everything] [--yes]` | deletes chart documents (charts, pages, runs, cost / summary metrics; `--everything` also manifest + ground_truth). Users, `_meta`, `_service` stay; containers are never deleted. Counts only without `--yes` |
| `copy-to-cosmos ...` | db-utilities' Postgres -> Cosmos copy, charts whole (`--chart-list`, `--all`, `--dry-run`, `--deployment`) |
| `copy-to-postgres ...` | db-utilities' Cosmos -> Postgres copy |
