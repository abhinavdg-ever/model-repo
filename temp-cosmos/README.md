# temp-cosmos (temporary, 2026-12-28)

Standalone: copy this folder anywhere. `cosmos.py` = Cosmos read / write test, counts, clear, and the
Postgres <-> Cosmos copies. `vendor/` holds the copy code (core-pipeline `common/db`, db-utilities `dbutil`), so
the documents match what the pipeline writes.

Windows (Command Prompt), inside the folder:
```
py -3.12 -m venv .venv
.venv\Scripts\activate.bat
pip install -r requirements.txt
copy .env.example .env            fill in COSMOS_ENDPOINT, and DATABASE_URL for the copies
notepad charts.txt                create it: your chart names, one per line (not in git)
az login

python cosmos.py whoami                   the principal id Cosmos sees (give it to the admin for the role)
python cosmos.py check --read-only        read every container
python cosmos.py check                    read + write + delete a probe document in every container
python cosmos.py counts                   documents per container
python cosmos.py clear --all --everything            counts only
python cosmos.py clear --all --everything --yes      deletes (asks for the database name)
python cosmos.py copy-to-cosmos --dry-run       the charts in charts.txt
python cosmos.py copy-to-cosmos
python cosmos.py copy-to-postgres --dry-run
```

- `COSMOS_AUTH`: `entra` = your `az login` user (managed identity left out); `managed_identity` on the VM;
  `browser`; `key` + `COSMOS_KEY`.
- Write / delete / copy into Cosmos needs **Cosmos DB Built-in Data Contributor** for the principal `whoami` prints.
- The copies need Postgres reachable (`DATABASE_URL`), e.g. 172.20.4.170:5432 from the VM network.
- `clear` deletes documents only (charts, pages, runs, cost / summary metrics; `--everything` also manifest and
  ground_truth); users, `_meta`, `_service` and the containers themselves stay.
- `charts.txt` in this folder is the default list for the copies and `clear` (no `--all`). Copy options are db-utilities': `--chart-list`, `--all`, `--dry-run`, `--deployment 1.1`, `--skip-existing`.
- Speed: `clear` deletes 8 documents at a time, the copy does 2 charts at a time (`--workers N` for either). Throttled
  requests (429 Too Many Requests) are retried for up to 5 minutes; if they still fail, use `--workers 2` or `1`.
- Stop anytime with Ctrl+C (twice if it waits); both are safe to run again: clear deletes what is left, the copy replaces each chart whole.
