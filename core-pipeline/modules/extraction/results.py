"""Rows the extraction writes for provider signature and additional page details.

The signature columns follow the electronic-signature extractor
(Key, Region, Scale, Sentence, Ner_Text, ProviderName, SignatureDate, Score, Source).
Page number columns follow the printed-page extractor. Section headers stay the
JSON array already stored on the OCR page.
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from modules import confidence as conf

from .util.dates import canonical_date


def _text(hit: Optional[dict[str, Any]], name: str) -> Optional[str]:
    if not hit:
        return None
    value = str(hit.get(name) or "").strip()
    return value or None


def _iso_date(raw: Optional[str]) -> Optional[str]:
    """Printed signature date ('03/15/2024', '15 Mar 2024') as YYYY-MM-DD."""
    text = (raw or "").strip()
    if not text:
        return None
    iso = canonical_date(text)
    return iso if re.fullmatch(r"\d{4}-\d{2}-\d{2}", iso) else None


def _score(hit: Optional[dict[str, Any]]) -> Optional[float]:
    if not hit or hit.get("score") in (None, ""):
        return None
    try:
        return round(float(hit["score"]), 4)
    except (TypeError, ValueError):
        return None


def _model_score(hit: Optional[dict[str, Any]]) -> Optional[float]:
    if not hit:
        return None
    try:
        return float(hit["model_score"]) if hit.get("model_score") not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _confidence(hit: Optional[dict[str, Any]]) -> Optional[float]:
    """A row's confidence (2026-11-19, user; was the model_score alone, 2026-11-14): the
    row's rule ``score`` x the LightGBM ``model_score`` (``confidence.kv_row``). Model only:
    its p; rule score only: ``confidence.rules_find`` (0.60). None when neither scored it."""
    if not hit:
        return None
    return conf.kv_row(_score(hit), _model_score(hit))


def row_confidence(hit: Optional[dict[str, Any]]) -> Optional[float]:
    """A staged row's confidence on the one scale (``_confidence``), for other stages."""
    return _confidence(hit)


def _name_key(name: Optional[str]) -> frozenset[str]:
    return frozenset(w for w in re.findall(r"[a-z]+", (name or "").casefold()) if len(w) > 1)


def _named_confidence(named: dict[str, Any], provider_hits: Optional[list[dict[str, Any]]]) -> Optional[float]:
    """Credentials (2026-11-14, user): the KV model never scores a credentials row. When
    the credentials sit with a provider_name row for the same person, that row's model
    probability (``_confidence``); otherwise found by the rules: ``confidence.rules_find`` (0.60,
    2026-11-19, user)."""
    want = _name_key(split_name_credentials(_text(named, "provider_name"))[0])
    same = [
        item for item in _as_hits(provider_hits)
        if item.get("model_score") not in (None, "") and want
        and len(want & _name_key(split_name_credentials(caps_credentials_only(_text(item, "value")))[0])) >= min(2, len(want))
    ]
    if not same:
        return conf.rules_find()
    best = max(same, key=lambda item: float(item["model_score"]))
    return _confidence(best)


def _as_hits(hit: Any) -> list[dict[str, Any]]:
    if hit is None:
        return []
    if isinstance(hit, list):
        return [item for item in hit if isinstance(item, dict)]
    if isinstance(hit, dict):
        return [hit]
    return []


# Credentials from provider_name/suffixes.txt that are normally printed in mixed case
# (normalized: lower case, no dots or spaces). Accepted when they start with a capital.
MIXED_CASE_CREDENTIALS = frozenset({
    "phd", "psy-d", "psyd", "pharmd", "edd", "med", "chb", "mbchb", "bch", "bchir", "cpht",
})


def _is_caps(token: str) -> bool:
    letters = [char for char in token if char.isalpha()]
    return bool(letters) and all(char.isupper() for char in letters)


def _printed_as_credential(token: str, norm: str) -> bool:
    """In capitals, or one of MIXED_CASE_CREDENTIALS starting with a capital."""
    if _is_caps(token):
        return True
    letters = [char for char in token if char.isalpha()]
    return norm in MIXED_CASE_CREDENTIALS and bool(letters) and letters[0].isupper()


def caps_credentials_only(name: Optional[str]) -> Optional[str]:
    """The provider name with its trailing credentials kept only when the document
    prints them in capitals ("RD", "R.D.", "MD"), or in their usual mixed case for
    MIXED_CASE_CREDENTIALS ("PhD", "PharmD"). A credential spelled otherwise is
    rejected and removed: "Rd" is a road, "Md" a state. The name keeps at least two
    words before its credentials, so "Doe, Ed" is left alone."""
    if not name:
        return name
    from .provider_name.extract import _norm_suffix, load_suffixes

    catalog = load_suffixes()
    pieces = [piece.split() for piece in name.split(",")]
    flat = [(at, token) for at, tokens in enumerate(pieces) for token in tokens]
    start = len(flat)
    while start > 0 and _norm_suffix(flat[start - 1][1]) in catalog:
        start -= 1
    if start < 2:
        return name
    rejected = {
        index
        for index in range(start, len(flat))
        if not _printed_as_credential(flat[index][1], _norm_suffix(flat[index][1]))
    }
    if not rejected:
        return name
    kept: list[list[str]] = [[] for _ in pieces]
    for index, (at, token) in enumerate(flat):
        if index not in rejected:
            kept[at].append(token)
    return ", ".join(" ".join(tokens) for tokens in kept if tokens) or None


def _credential_catalog() -> set[str]:
    """Normalized credentials: provider_name/suffixes.txt and provider_credentials_reference.json."""
    from .provider_credentials.extract import load_credentials
    from .provider_name.extract import load_suffixes

    return set(load_suffixes()) | set(load_credentials())


def _is_credential(token: str, catalog: set[str]) -> bool:
    """A credential token as printed: in the catalog, and in capitals (or its usual mixed
    case, 'PhD'), so 'Md' (a state) and 'Rd' (a road) are not."""
    from .provider_name.extract import _norm_suffix

    bare = token.strip(",.;:()[]")
    norm = _norm_suffix(bare)
    if norm and norm in catalog and _printed_as_credential(bare, norm):
        return True
    # Combined credentials: 'APRN.CNP', 'MD/PhD'.
    parts = [part for part in re.split(r"[./]", bare) if part]
    return len(parts) > 1 and all(
        _norm_suffix(part) in catalog and _printed_as_credential(part, _norm_suffix(part)) for part in parts
    )


def split_name_credentials(text: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """'WILLIAM J WALL III, MD' -> ('WILLIAM J WALL III', 'MD'); 'Meghan Newman , DNP' ->
    ('Meghan Newman', 'DNP'); 'LAUBERT CNP, MATTHEW' -> ('LAUBERT, MATTHEW', 'CNP'). The
    credentials are every credential token, in order, joined with ', '."""
    if not text or not text.strip():
        return None, None
    catalog = _credential_catalog()
    name_parts: list[str] = []
    creds: list[str] = []
    for piece in text.split(","):
        kept = []
        for token in piece.split():
            if kept or name_parts:
                if _is_credential(token, catalog):
                    bare = token.strip(",;:()[]")
                    # 'M.D.' keeps its dots; a sentence's full stop after 'MD.' does not stay.
                    if "." not in bare.rstrip("."):
                        bare = bare.rstrip(".")
                    if bare not in creds:
                        creds.append(bare)
                    continue
            kept.append(token)
        if kept:
            name_parts.append(" ".join(kept))
    name = ", ".join(name_parts).strip(" ,") or None
    return name, ", ".join(creds) or None


def _best(rows: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The highest-scoring row; a tie (or no score) goes to the earliest."""
    best = None
    for row in rows:
        if best is None or (_score(row) or -1.0) > (_score(best) or -1.0):
            best = row
    return best


# The provider-signature rule a row was written by. 1 (or none): the provider name carries
# its credentials, one provider. 2 (2026-10-18): bare name, provider_credentials and every
# accepted signer in signers. review-ui reads a row by its version.
PROVIDER_VERSION = 2
# Confidence = the signature row's (``_confidence``, 2026-11-14: its model_score); the page's
# is the lowest of its signers'. The 0.75 / 0.9 factors were dropped (section 12).
# A row counts (electronic signature, provider name, credentials) when the rules accepted
# it, or its score is above this.
COUNTS_ABOVE = 0.7


def _counts(row: dict[str, Any]) -> bool:
    """Accepted, or scored above COUNTS_ABOVE."""
    return bool(row.get("accepted", True)) or (_score(row) or 0.0) > COUNTS_ABOVE


def credentials_in_sentence(sentence: Optional[str]) -> Optional[str]:
    """Every credential of provider_credentials_reference.json in the sentence, in order
    ('… WILLIAM J WALL III, MD on …' -> 'MD'), joined with ', '. A needs_comma code (ST, ET ...)
    only right after a comma."""
    from .provider_credentials.extract import _norm, load_credentials, needs_comma

    catalog = set(load_credentials())
    comma_only = needs_comma()
    found: list[str] = []
    previous = ""
    for token in (sentence or "").split():
        before, previous = previous, token
        if _norm(token.strip(",;:()[]").rstrip(".")) in comma_only and not before.endswith(","):
            continue
        if _is_credential(token, catalog):
            bare = token.strip(",;:()[]")
            if "." not in bare.rstrip("."):
                bare = bare.rstrip(".")
            if bare not in found:
                found.append(bare)
    return ", ".join(found) or None


def _signer(row: dict[str, Any]) -> tuple[Optional[str], Optional[str]]:
    """One accepted signature's name and credentials: its ``provider_name`` (without
    credentials) and ``designation`` (else the credentials in the name); a missing name
    from its ``ner_text``, missing credentials from its ``sentence`` (the credentials canon)."""
    # A mis-cased credential ('Rd', a road; 'Md', a state) is not one: dropped first.
    name, creds = split_name_credentials(caps_credentials_only(_text(row, "provider_name")))
    creds = _text(row, "designation") or creds
    if not name:
        name = split_name_credentials(_text(row, "ner_text"))[0]
    if not creds:
        creds = credentials_in_sentence(_text(row, "sentence"))
    return name, creds


# provider_credentials values never used to derive a signer (2026-11-05, user).
IGNORED_DERIVED_CREDENTIALS = frozenset({"RN", "DO"})


def _ignored_credential(value: Optional[str]) -> bool:
    return re.sub(r"[^A-Za-z]", "", value or "").upper() in IGNORED_DERIVED_CREDENTIALS


# 2026-12-01 (user): no Electronic Signature, but provider credentials read with a score over
# CREDENTIAL_SIGNATURE_ABOVE -- at the bottom of the page (their box from CREDENTIAL_BOTTOM_FROM of the
# page height down) they are the signature, at their own confidence; elsewhere still the signature,
# at most CREDENTIAL_ELSEWHERE_CONFIDENCE.
CREDENTIAL_SIGNATURE_ABOVE = 0.8
CREDENTIAL_BOTTOM_FROM = 2 / 3
CREDENTIAL_ELSEWHERE_CONFIDENCE = 0.80
# 2026-12-02 (user): a signature towards the middle of the page's text -- its centre between
# SIGNATURE_MID_FROM and SIGNATURE_MID_UNTIL of the text's extent (the page's extracted rows, top to
# bottom; the page height when there are none) -- reads 95% of its value (2026-12-03, user; was
# capped at 95%).
SIGNATURE_MID_FROM = 0.25
SIGNATURE_MID_UNTIL = 0.75
SIGNATURE_MID_FACTOR = 0.95


def signature_in_place(row: Optional[dict[str, Any]], page_height: Any,
                       text_bounds: Optional[tuple[float, float]] = None) -> Optional[bool]:
    """2026-12-02 (user): False when the signature sits towards the middle of the page's text, True
    when it is at its top or towards its end; None when it cannot be told (no box, no extent)."""
    frac = text_position(row, page_height, text_bounds)
    return None if frac is None else not (SIGNATURE_MID_FROM < frac < SIGNATURE_MID_UNTIL)


def text_position(row: Optional[dict[str, Any]], page_height: Any,
                  text_bounds: Optional[tuple[float, float]] = None) -> Optional[float]:
    """Where a row's box centre sits in the page's text, 0 (its first line) to 1 (its last):
    the text extent ``text_bounds`` (top, bottom), else the page height. None without a box."""
    box = (row or {}).get("box")
    if not isinstance(box, (list, tuple)) or len(box) < 4:
        return None
    centre = (float(box[1]) + float(box[3])) / 2
    top, bottom = text_bounds if text_bounds is not None else (0.0, 0.0)
    if not bottom > top:
        try:
            top, bottom = 0.0, float(page_height or 0)
        except (TypeError, ValueError):
            return None
        if bottom <= 0:
            return None
    return (centre - top) / (bottom - top)


def signature_row(hit: Any = None, credential_hits: Any = None) -> Optional[dict[str, Any]]:
    """The row the page's signature was read from, as signature_fields picks it: the selected
    counted electronic signature, else the best counted one; with none, the best credentials row
    that names its provider."""
    rows = [row for row in _as_hits(hit) if _counts(row)]
    if rows:
        return _best([row for row in rows if row.get("selected")]) or _best(rows)
    named = [item for item in _as_hits(credential_hits)
             if _counts(item) and _text(item, "provider_name") and not _ignored_credential(_text(item, "value"))]
    return _best(named)


def credential_signature(credential_hits: Any, page_height: Any) -> Optional[dict[str, Any]]:
    """The credentials row that stands for a signature (no Electronic Signature on the page): a
    provider_credentials row naming its provider, scored over CREDENTIAL_SIGNATURE_ABOVE, not RN /
    DO, not a facility; the lowest one at the bottom of the page first (``at_bottom``), else the best
    scored anywhere. None when there is none."""
    from modules.names import is_facility_name

    rows = [item for item in _as_hits(credential_hits)
            if (_score(item) or 0.0) > CREDENTIAL_SIGNATURE_ABOVE and _text(item, "value")
            and _text(item, "provider_name") and not _ignored_credential(_text(item, "value"))
            and not is_facility_name(_text(item, "provider_name"))]
    if not rows:
        return None
    try:
        height = float(page_height or 0)
    except (TypeError, ValueError):
        height = 0.0

    def top(item: dict[str, Any]) -> Optional[float]:
        box = item.get("box")
        if not height or not isinstance(box, (list, tuple)) or len(box) < 4:
            return None
        return float(box[1]) / height

    bottom = [item for item in rows if (top(item) or 0.0) >= CREDENTIAL_BOTTOM_FROM]
    if bottom:
        return {"row": max(bottom, key=lambda item: (top(item) or 0.0, _score(item) or 0.0)), "at_bottom": True}
    return {"row": max(rows, key=lambda item: _score(item) or 0.0), "at_bottom": False}


def signature_fields(
    hit: Any = None,
    provider_hits: Optional[list[dict[str, Any]]] = None,
    credential_hits: Optional[list[dict[str, Any]]] = None,
    page_height: Any = None,
    text_bounds: Optional[tuple[float, float]] = None,
) -> dict[str, Any]:
    """The page's provider signature.

    ``hit`` is the page's electronic-signature rows; one counts when accepted or scored
    above COUNTS_ABOVE (0.7). Signature present = at least one signer was found (a name or
    credentials); a signature with neither is No. With **no counted signature**: Signature
    No and no provider (2026-11-05, user: the provider is looked for only with a signature).
    A ``provider_credentials`` row reading RN or DO is never used to fill a signer.

    Each accepted signature: name = its ``provider_name`` without credentials, credentials =
    its ``designation``; a missing name from its ``ner_text``, missing credentials from its
    ``sentence`` (the credentials canon).

    - **Several accepted:** that is all. A signer still missing its name or its
      credentials is removed.
    - **One counted:** a missing name from a counted ``provider_credentials`` row that
      names its provider (``credential_hits``), else the page's counted ``provider_name``
      rows (``provider_hits``, the best-scoring); missing credentials from the counted
      ``provider_credentials`` (the same provider's first).

    ``signers`` lists them, the selected one first, then by score; the same person once.
    ``provider_name`` / ``provider_credentials`` are the first signer's.

    No Electronic Signature (2026-12-01, user): a ``provider_credentials`` row naming its provider
    with a score over 0.8 is the signature (``credential_signature``) -- at the bottom of the page at its
    own confidence, elsewhere at most 80%.

    Confidence (2026-11-14, user) is each signature row's own (``_confidence``: the KV
    model_score, rules only -> backup, model vs rules -> flipped). Each signer carries its
    own; the page's is the lowest of them.
    """
    rows = [row for row in _as_hits(hit) if _counts(row)]
    # 2026-11-05 (user): a provider_credentials row reading RN or DO is never used to derive
    # a signer's name or credentials.
    credential_hits = [item for item in _as_hits(credential_hits) if not _ignored_credential(_text(item, "value"))]
    empty = {
        "signature_present": False,
        "signature_key": None, "region": None, "scale": None, "sentence": None,
        "ner_text": None, "provider_name": None, "provider_credentials": None,
        "signature_date": None, "confidence": None, "source": None, "signers": [],
        "provider_version": PROVIDER_VERSION,
    }
    if not rows:
        # 2026-12-01 (user): credentials read with a score over 0.8 stand for the signature -- at the
        # bottom of the page at their own confidence, elsewhere at most 80%.
        found = credential_signature(credential_hits, page_height)
        if found is not None:
            row = found["row"]
            name = split_name_credentials(_text(row, "provider_name"))[0] or _text(row, "provider_name")
            # The credentials row's own score (over 0.8) -- not the rules-only backup.
            confidence = round(float(_score(row) or 0.0), 4)
            if not found["at_bottom"]:
                confidence = min(float(confidence or 0.0), CREDENTIAL_ELSEWHERE_CONFIDENCE)
            signer = {"name": name, "credentials": _text(row, "value"), "signature_date": None,
                      "confidence": confidence}
            return {
                **empty,
                "signature_present": True,
                "signature_key": _text(row, "key"),
                "region": "bottom" if found["at_bottom"] else _text(row, "region"),
                "sentence": _text(row, "sentence"),
                "provider_name": name,
                "provider_credentials": signer["credentials"],
                "confidence": confidence,
                "source": "credentials_bottom" if found["at_bottom"] else "credentials",
                "signers": [signer],
            }
        # 2026-11-05 (user): no Electronic Signature -> Signature No and no provider: the
        # provider name and credentials are looked for only with a signature.
        return empty
    primary = _best([row for row in rows if row.get("selected")]) or _best(rows)
    ordered = [primary, *sorted((row for row in rows if row is not primary), key=lambda row: -(_score(row) or 0.0))]

    from modules.names import is_facility_name

    several = len(ordered) > 1
    signers: list[dict[str, Any]] = []
    dropped_facility = False
    for row in ordered:
        name, creds = _signer(row)
        # 2026-11-19 (user): a clinic / hospital / facility read as the name is no provider.
        row_dropped = False
        if name and is_facility_name(name):
            name, dropped_facility, row_dropped = None, True, True
        if not several:
            counted_creds = [item for item in _as_hits(credential_hits) if _counts(item) and _text(item, "value")]
            if not name:
                # A credential row that names its provider ('Meghan Newman' + 'FNP'), then the
                # page's provider_name rows.
                named = _best([item for item in counted_creds if _text(item, "provider_name")
                               and not is_facility_name(_text(item, "provider_name"))])
                if named is not None:
                    name = split_name_credentials(_text(named, "provider_name"))[0]
                    creds = creds or _text(named, "value")
            if not name:
                best = _best([item for item in _as_hits(provider_hits) if _counts(item) and _text(item, "value")
                              and not is_facility_name(split_name_credentials(_text(item, "value"))[0])])
                if best is not None:
                    name, from_name = split_name_credentials(_text(best, "value"))
                    creds = creds or from_name
            if not creds:
                accepted = counted_creds
                same = [
                    item for item in accepted
                    if name and _text(item, "provider_name")
                    and _text(item, "provider_name").casefold() in name.casefold()
                ]
                chosen = (same or accepted)[:1]
                if chosen:
                    creds = _text(chosen[0], "value")
        elif not (name and creds) and not row_dropped:
            continue  # several signatures: one without a name and credentials is removed
        if not name and not creds and not row_dropped:
            continue
        from modules.names import same_person

        twin = next((s for s in signers if name and s["name"] and (s["name"].casefold() == name.casefold()
                                                                    or same_person(s["name"], name))), None)
        if twin is not None:
            twin["credentials"] = twin["credentials"] or creds
            continue
        score = _confidence(row)
        if row_dropped and not name:
            # 2026-11-19 (user): the signature stands, its provider reads Not Found, capped at 0.30.
            score = conf.dropped(score)
        signers.append({
            "name": name, "credentials": creds,
            "signature_date": _iso_date(_text(row, "signature_date")), "confidence": score,
        })

    if not signers:
        # A signature with no name and no credentials anywhere is not a provider signature.
        return {**empty, "signature_present": False}
    if signature_in_place(primary, page_height, text_bounds) is False:
        # 2026-12-02 (user): towards the middle of the page's text: 95% of its value (2026-12-03).
        for signer in signers:
            if signer["confidence"] is not None:
                signer["confidence"] = round(float(signer["confidence"]) * SIGNATURE_MID_FACTOR, 4)
    lead = signers[0]
    # One signer: its confidence. Several: the mean of the listed signers (2026-11-19, user;
    # was the lowest).
    page_confidence = conf.mean(s["confidence"] for s in signers)
    return {
        **empty,
        "signature_present": True,
        "signature_key": _text(primary, "key"),
        "region": _text(primary, "region"),
        "scale": _text(primary, "scale"),
        "sentence": _text(primary, "sentence"),
        "ner_text": _text(primary, "ner_text"),
        "provider_name": lead["name"],
        "provider_credentials": lead["credentials"],
        "signature_date": lead["signature_date"],
        "confidence": page_confidence,
        "source": _text(primary, "source"),
        "signers": signers,
        **({"provider_dropped": "facility"} if dropped_facility else {}),
    }


def additional_fields(
    hit: Optional[dict[str, Any]],
    section_headers: list[dict[str, Any]],
    heading_candidates: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Printed page number plus the section-header JSON for one page. ``heading_candidates``
    is every heading row the detector found, accepted or not (see heading_candidates_of)."""
    return {
        "page_number_key": _text(hit, "key"),
        "page_number_region": _text(hit, "region"),
        "page_number_sentence": _text(hit, "sentence"),
        "page_number_value": _text(hit, "value"),
        "printed_page_no": _text(hit, "page_no"),
        "printed_page_total": _text(hit, "page_total"),
        "confidence": _confidence(hit),
        "source": _text(hit, "source"),
        "section_headers": section_headers,
        "heading_candidates": heading_candidates or {},
    }


def signature_csv_row(chart_name: str, page_name: str, page_number: Any, fields: dict[str, Any]) -> dict[str, Any]:
    row = {
        "chart_name": chart_name,
        "page_name": page_name,
        "page_number": page_number if page_number is not None else "",
    }
    for key, value in fields.items():
        if key == "signature_present":
            row[key] = "y" if value else "n"
        elif isinstance(value, (list, dict)):
            row[key] = json.dumps(value, ensure_ascii=False)
        else:
            row[key] = "" if value is None else value
    return row


def additional_csv_row(chart_name: str, page_name: str, page_number: Any, fields: dict[str, Any]) -> dict[str, Any]:
    row = {
        "chart_name": chart_name,
        "page_name": page_name,
        "page_number": page_number if page_number is not None else "",
    }
    for key, value in fields.items():
        if key == "heading_candidates":
            continue  # database only; the CSV columns are a fixed contract
        if key == "section_headers":
            row[key] = json.dumps(value or [], ensure_ascii=False)
        else:
            row[key] = "" if value is None else value
    return row


SIGNATURE_CSV_COLS = [
    "chart_name",
    "page_name",
    "page_number",
    "signature_key",
    "region",
    "scale",
    "sentence",
    "ner_text",
    "provider_name",
    "provider_credentials",
    "signature_date",
    "confidence",
    "source",
    "signature_present",
    # Every accepted signer, the selected one first: [{"name", "credentials", "signature_date"}] (JSON).
    "signers",
    "provider_version",
]

ADDITIONAL_CSV_COLS = [
    "chart_name",
    "page_name",
    "page_number",
    "page_number_key",
    "page_number_region",
    "page_number_sentence",
    "page_number_value",
    "printed_page_no",
    "printed_page_total",
    "confidence",
    "source",
    "section_headers",
]
