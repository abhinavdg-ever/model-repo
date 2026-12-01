#!/usr/bin/env python3
"""
cerner_patient.py - two small steps against an Oracle Health (Cerner) FHIR R4 tenant.

Step 1  validate   Reads .env, checks every value, then proves it works:
                   server answers (metadata) and the client ID + secret get a token.
Step 2  find       Takes a patient name and date of birth, returns the Patient ID.

    python cerner_patient.py validate
    python cerner_patient.py find "DOE, JANE" 1958-04-02
    python cerner_patient.py find "Jane Doe" 1958-04-02

.env (same folder):
    CERNER_TENANT_ID=ec2458f2-1e24-41c8-b71b-0e701af7583d
    CERNER_FHIR_BASE=https://fhir-ehr.cerner.com/r4/<tenant-id>
    CERNER_TOKEN_URL=https://authorization.cerner.com/tenants/<tenant-id>/protocols/oauth2/profiles/smart-v1/token
    CERNER_CLIENT_ID=...
    CERNER_CLIENT_SECRET=...
    CERNER_SCOPES=system/Patient.read        (optional; this is the default)
"""
from __future__ import annotations

import base64
import os
import re
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

GUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
FHIR_JSON = "application/fhir+json"


def load_settings() -> dict:
    s = {k: (os.getenv(f"CERNER_{k}") or "").strip() for k in
         ("TENANT_ID", "FHIR_BASE", "TOKEN_URL", "CLIENT_ID", "CLIENT_SECRET", "SCOPES")}
    s["FHIR_BASE"] = s["FHIR_BASE"].rstrip("/")
    s["SCOPES"] = s["SCOPES"] or "system/Patient.read"
    return s


def secure(url: str) -> bool:
    u = urlparse(url)
    return u.scheme == "https" or u.hostname in ("localhost", "127.0.0.1")   # http only for local tests


def get_token(s: dict, http: httpx.Client) -> dict:
    basic = base64.b64encode(f"{s['CLIENT_ID']}:{s['CLIENT_SECRET']}".encode()).decode()
    r = http.post(s["TOKEN_URL"],
                  data={"grant_type": "client_credentials", "scope": s["SCOPES"]},
                  headers={"Authorization": f"Basic {basic}", "Accept": "application/json"})
    if r.status_code >= 400:
        raise RuntimeError(f"token request failed: HTTP {r.status_code} {r.text[:200]}")
    body = r.json()
    if "access_token" not in body:
        raise RuntimeError("token response had no access_token")
    return body


# ---------------------------------------------------------------- Step 1
def validate(s: dict, http: httpx.Client) -> bool:
    ok = True

    def check(passed: bool, msg: str) -> None:
        nonlocal ok
        print(("  OK    " if passed else "  FAIL  ") + msg)
        ok &= passed

    print("Settings")
    for k in ("TENANT_ID", "FHIR_BASE", "TOKEN_URL", "CLIENT_ID", "CLIENT_SECRET"):
        check(bool(s[k]), f"CERNER_{k} is set")
    if not ok:
        return False
    t = s["TENANT_ID"]
    check(bool(GUID.match(t)), "tenant ID looks like a GUID (8-4-4-4-12)")
    check(secure(s["FHIR_BASE"]), "base URL uses https")
    check(s["FHIR_BASE"].endswith(f"/r4/{t}"), "base URL ends with /r4/<tenant ID>")
    check(secure(s["TOKEN_URL"]), "token URL uses https")
    check(f"/tenants/{t}/" in s["TOKEN_URL"], "token URL contains /tenants/<tenant ID>/")
    check(s["TOKEN_URL"].rstrip("/").endswith("/token"), "token URL ends with /token")
    if not ok:
        return False

    print("Connection")
    try:
        r = http.get(f"{s['FHIR_BASE']}/metadata", headers={"Accept": FHIR_JSON})
        check(r.status_code == 200, f"FHIR server answers (metadata HTTP {r.status_code})")
        if r.status_code == 200:
            v = r.json().get("fhirVersion", "?")
            check(v.startswith("4."), f"FHIR version {v} (R4)")
    except httpx.HTTPError as e:
        check(False, f"FHIR server reachable ({type(e).__name__})")
        return False
    try:
        tok = get_token(s, http)
        check(True, f"client ID + secret accepted; token valid {tok.get('expires_in', '?')} s")
        granted = tok.get("scope", "")
        print(f"        granted scopes: {granted or '(not returned)'}")
        check("Patient.read" in granted or "Patient.r" in granted or not granted,
              "Patient read scope granted")
    except (RuntimeError, httpx.HTTPError) as e:
        check(False, str(e))
        print("        -> check the client ID / secret, and that the facility enabled the app")
    return ok


# ---------------------------------------------------------------- Step 2
def split_name(name: str) -> tuple[str, str]:
    """'DOE, JANE' or 'Jane Doe' -> (family, given)."""
    name = " ".join(name.split())
    if "," in name:
        family, given = (p.strip() for p in name.split(",", 1))
    else:
        parts = name.split(" ")
        family, given = parts[-1], " ".join(parts[:-1])
    return family, given.split(" ")[0] if given else ""


def find_patients(s: dict, http: httpx.Client, name: str, dob: str) -> list[dict]:
    try:
        date.fromisoformat(dob)
    except ValueError:
        raise ValueError(f"date of birth must be YYYY-MM-DD (got '{dob}')") from None
    family, given = split_name(name)
    if not family:
        raise ValueError("couldn't read a family name")
    token = get_token(s, http)["access_token"]
    params = [("family", family), ("birthdate", dob), ("_count", "20")]
    if given:
        params.append(("given", given))           # Oracle: given only works with family
    r = http.get(f"{s['FHIR_BASE']}/Patient", params=params,
                 headers={"Authorization": f"Bearer {token}", "Accept": FHIR_JSON})
    if r.status_code >= 400:
        raise RuntimeError(f"Patient search failed: HTTP {r.status_code} {r.text[:200]}")
    out = []
    for e in r.json().get("entry", []):
        p = e.get("resource", {})
        if p.get("resourceType") != "Patient":
            continue
        n = (p.get("name") or [{}])[0]
        out.append({"id": p.get("id"),
                    "name": n.get("text") or f"{' '.join(n.get('given', []))} {n.get('family', '')}".strip(),
                    "birthDate": p.get("birthDate", ""), "gender": p.get("gender", "")})
    return out


def get_patient_id(name: str, dob: str) -> str:
    """For use from other code: returns the Patient ID, or raises if not exactly one match."""
    s = load_settings()
    with httpx.Client(timeout=30) as http:
        matches = find_patients(s, http, name, dob)
    if len(matches) != 1:
        raise LookupError(f"{len(matches)} patients matched")
    return matches[0]["id"]


def main() -> None:
    args = sys.argv[1:]
    s = load_settings()
    with httpx.Client(timeout=30) as http:
        if args[:1] == ["validate"]:
            sys.exit(0 if validate(s, http) else 1)
        if args[:1] == ["find"] and len(args) == 3:
            try:
                matches = find_patients(s, http, args[1], args[2])
            except (ValueError, RuntimeError, httpx.HTTPError) as e:
                sys.exit(f"Error: {e}")
            if len(matches) == 1:
                print(matches[0]["id"])           # just the ID, easy to use in scripts
                return
            print(f"{len(matches)} patients matched - needs review:" if matches else "No patient matched.",
                  file=sys.stderr)
            for m in matches:
                print(f"  {m['id']}  {m['name']}  {m['birthDate']}  {m['gender']}", file=sys.stderr)
            sys.exit(2)
    sys.exit(__doc__)


if __name__ == "__main__":
    main()
