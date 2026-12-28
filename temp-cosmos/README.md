# temp-cosmos (temporary, 2026-12-28)

Standalone Cosmos read / write test, counts and clear: `cosmos.py`, needs only `azure-cosmos` and `azure-identity`.
Copy this folder anywhere.

Windows (Command Prompt), inside the folder:
```
py -3.12 -m venv .venv
.venv\Scripts\activate.bat
pip install -r requirements.txt
copy .env.example .env          (fill in COSMOS_ENDPOINT; COSMOS_AUTH=entra)
az login

python cosmos.py whoami                  the principal id Cosmos sees (give it to the admin for the role)
python cosmos.py check --read-only       read every container
python cosmos.py check                   read + write + delete a probe document in every container
python cosmos.py counts                  documents per container
python cosmos.py clear --all --everything            counts only
python cosmos.py clear --all --everything --yes      deletes (asks for the database name)
```

Write / delete needs **Cosmos DB Built-in Data Contributor** for the principal `whoami` prints.
`clear` deletes documents only (charts, pages, runs, cost / summary metrics; `--everything` also manifest and
ground_truth); users, `_meta`, `_service` and the containers themselves stay.
