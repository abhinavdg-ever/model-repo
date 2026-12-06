"""Stage: LLM assist (2026-12-05, user) -- Extracted (LLM assist) for DOS, member and provider signature.

Runs after extraction and before continuity, which reads its answers (2026-12-05, user: "continuity
to take post llm inputs only"); the document positions its cases need come from continuity's
preliminary pass (``preliminary_documents``). Three values per
field: Extracted (the DOS / member stages), Extracted (LLM assist) (this stage: the ``llm_*``
columns of ``dos_extraction_results`` / ``member_extraction_results``) and Final (imaging_final,
built from Extracted (LLM assist)). review-ui shows Extracted (LLM assist) as "Extracted".

* Which pages: ``cases.py`` (DOS D1-D5, member M1-M2). Every other page gets a copy of Extracted
  (``llm_method`` 'extracted'), so the column is always filled.
* One call per page (2026-12-05, user: a single pass): every extraction module the page was flagged
  for and that is on (DOS ``LLM_DOS``, member ``LLM_MEMBER``, provider signature ``LLM_PROVIDER``) is
  asked in the same call, which answers {"dos": .., "member": .., "provider": ..}. The image always
  goes when the provider question is asked (the ink). Blank / junk is not here: its short-page judge
  runs in blank_junk pass 2.
* DOS part: the page (OCR text and / or image, ``LLM_ASSIST_INPUT``), Key/Value Extract's DOS rows
  for it, and the previous / next pages' extractions (their DOS, Key/Value dates, page type and
  continuity position; not their text or image) and the document's date.
* Member part: the page, Key/Value Extract's name and DOB rows, and the manifest member.
* The answer is checked: a date must be a real date; a name must be on the page. Otherwise, or
  when the call fails, the module is off (``LLM_ENABLED`` master, ``LLM_DOS`` / ``LLM_MEMBER``) or Azure
  OpenAI is not configured, the page keeps
  Extracted and ``llm_detail`` says why.
* Confidence: the LLM's own, at most 0.90 when it changes the value; agreeing with Extracted, the
  higher of the two, at most 0.95.
* Every call's tokens: ``staging/llm_usage.json`` (module extraction, step llm_assist, one row per
  page; its ``modules`` column names what the call answered) and run_usage. Every case and answer:
  ``staging/llm_assist.json``; ``llm_detail.modules`` on each row says what the page's call covered.
"""
from __future__ import annotations

import json
import logging
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Optional

from common.db import (
    connect,
    get_blank_junk_final,
    get_dos_map,
    get_member_extraction_map,
    get_ocr_texts,
    get_page_classification_map,
    get_provider_signature_map,
    get_quality_map,
    set_dos_llm_assist,
    set_member_llm_assist,
    set_provider_llm_assist,
)
from apps.worker.stages._support import best_page_text, mark_completed, stage_run
from modules.llm_assist import cases

logger = logging.getLogger(__name__)

STAGE = "llm_assist"
STEP = "llm_assist"  # its rows in staging/llm_usage.json
MODULE = "extraction"  # one call per page; the row's modules column names dos / member / provider
OUTPUT_FILE = "llm_assist.json"
PAGE_CHARS = 3500
SENTENCE_CHARS = 240
KV_ROWS_SHOWN = 8
WORKERS = 4
CHANGED_MAX = 0.90
AGREED_MAX = 0.95
INPUTS = ("both", "image", "text")

DOS_SYSTEM = (
    "You check the date of service (DOS) read from one page of a scanned US medical record. The DOS is "
    "the date the patient was seen for the visit, procedure or service the page documents -- not a date "
    "of birth, print / fax / signature date, lab collection date of an old result, or a future appointment. "
    "A page that continues a document normally has the document's date; a different date there is "
    "usually a history, lab or print date, unless the page is itself a new visit. You get the CURRENT "
    "page (text and / or image), the key/value extractor's DOS candidates for it (with their key and "
    "sentence), what was extracted on the previous and next pages, and the document's date. Answer JSON "
    'only: {"dos_from": "YYYY-MM-DD" or null, "dos_to": "YYYY-MM-DD" or null, "confidence": 0-1, '
    '"reason": "one short sentence, no names, no IDs"}. dos_to is dos_from for a single day. null '
    "when the page shows no date of service."
)

MEMBER_SYSTEM = (
    "You read who the patient is on one page of a scanned US medical record. The patient is the person "
    "the page is about -- not the provider, a guarantor, an insured parent, a contact or a family member "
    "listed in history. You get the CURRENT page (text and / or image), the key/value extractor's name "
    "and date-of-birth candidates (with their key and sentence) and the member the chart was requested "
    "for. Give the patient's name exactly as written on the page (it may differ from the requested "
    "member); never a name that is not on the page. Answer JSON only: "
    '{"patient_name": string or null, "patient_dob": "YYYY-MM-DD" or null, "confidence": 0-1, '
    '"reason": "one short sentence, no names, no dates"}.'
)


PROVIDER_SYSTEM = (
    "You check the provider signature on one page of a scanned US medical record. A page is signed when a "
    "treating provider (MD, DO, NP, PA, ...) signed or authenticated it: a handwritten signature, an "
    "electronic signature line ('Electronically signed by', 'Signed by', 'Authenticated by', 'Attested by') "
    "or a signature block that closes the note with the provider's name and credentials. Not a signature: a "
    "provider named in the header or as the PCP / referring / ordering provider, a patient, guardian or "
    "witness signature, an empty signature line, a fax or print stamp. You get the CURRENT page (text and / "
    "or image) and the key/value extractor's signature, provider-name and credential candidates. Answer JSON "
    'only: {"signed": true or false, "provider_name": string or null (as printed, without credentials), '
    '"credentials": string or null (e.g. "MD"), "confidence": 0-1, "reason": "one short sentence, no names"}.'
)


def settings() -> dict[str, Any]:
    from common import config
    from modules.blank_junk import llm_judge

    s = llm_judge.settings()
    send = str(getattr(config, "LLM_ASSIST_INPUT", "both") or "both").strip().lower()
    master = bool(getattr(config, "LLM_ENABLED", True))
    return {**s, "master": master, "dos": master and bool(getattr(config, "LLM_DOS", True)),
            "member": master and bool(getattr(config, "LLM_MEMBER", True)),
            "provider": master and bool(getattr(config, "LLM_PROVIDER", True)), "input": send if send in INPUTS else "both"}


def status(module: Optional[str] = None) -> dict[str, Any]:
    """For /health: each module (dos, member) on, and if not, why (never the key). ``module``: that
    module's {enabled, ready, reason}."""
    s = settings()
    missing = [f"AZURE_OPENAI_{k.upper()}" for k in ("endpoint", "key", "deployment") if not s[k]]
    modules: dict[str, Any] = {}
    for name, switch in (("dos", "LLM_DOS"), ("member", "LLM_MEMBER"), ("provider", "LLM_PROVIDER")):
        enabled = bool(s[name])
        reason = None if enabled and not missing else (
            "LLM_ENABLED is off" if not s["master"] else f"{switch} is off" if not enabled else f"missing {', '.join(missing)}")
        modules[name] = {"enabled": enabled, "ready": reason is None, "reason": reason}
    if module is not None:
        return modules[module]
    ready = any(m["ready"] for m in modules.values())
    reasons = "; ".join(f"{k}: {v['reason']}" for k, v in modules.items() if v["reason"])
    return {"enabled": s["dos"] or s["member"] or s["provider"], "ready": ready, "reason": reasons or None,
            "deployment": s["deployment"] or None, "input": s["input"], "modules": modules}


# --- the call --------------------------------------------------------------------------------


def call(messages: list[dict[str, Any]], chart_id: Optional[int] = None, answers: int = 1) -> dict[str, Any]:
    """One chat call (retried as the blank / junk judge does): {"json", "tokens", "model"} or {"error"}."""
    import time

    from common import llm_usage
    from modules.blank_junk import llm_judge

    s = settings()
    url = f"{s['endpoint']}/openai/deployments/{s['deployment']}/chat/completions?api-version={s['api_version']}"
    body = llm_judge.request_body(messages, s["deployment"], s.get("reasoning_effort") or "minimal")  # type: ignore[arg-type]
    if not llm_judge.reasoning_model(s["deployment"]):
        body["max_tokens"] = 300 * max(1, answers)
    last = ""
    for attempt in range(llm_judge.ATTEMPTS):
        try:
            data = llm_judge._post(url, s["key"], body)
        except urllib.error.HTTPError as exc:
            last = f"HTTP {exc.code}"
            if exc.code not in (408, 429, 500, 502, 503, 504):
                break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last = type(exc).__name__
        else:
            content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
            out: dict[str, Any] = {"tokens": llm_usage.tokens_of(data.get("usage")), "model": s["deployment"]}
            try:
                found = json.loads(content)
                out["json"] = found if isinstance(found, dict) else None
            except (TypeError, ValueError):
                out["json"] = None
            if out["json"] is None:
                out["error"] = "the answer was not the JSON asked for"
            return out
        time.sleep(min(8.0, 1.0 * 2 ** attempt))
    return {"error": last or "failed"}


def _page_parts(chart_name: str, page_name: str, text: str, send: str) -> list[dict[str, Any]]:
    from modules.blank_junk.llm_review import image_part

    parts: list[dict[str, Any]] = []
    image = image_part(chart_name, page_name) if send in ("both", "image") else None
    if send != "image" or image is None:
        parts.append({"type": "text", "text": "CURRENT PAGE -- OCR text:\n" + ((text or "")[:PAGE_CHARS] or "(no OCR text)")})
    if image is not None:
        parts += [{"type": "text", "text": "CURRENT PAGE -- image:"}, image]
    return parts


def _kv_view(rows: list[dict[str, Any]], *keys: str) -> list[dict[str, Any]]:
    out = []
    for row in rows[:KV_ROWS_SHOWN]:
        view = {k: row.get(k) for k in keys if row.get(k) not in (None, "")}
        if view.get("sentence"):
            view["sentence"] = str(view["sentence"])[:SENTENCE_CHARS]
        out.append(view)
    return out


MODULES = ("dos", "member", "provider")
SYSTEMS = {"dos": DOS_SYSTEM, "member": MEMBER_SYSTEM, "provider": PROVIDER_SYSTEM}
QUESTIONS = {"dos": "the CURRENT page's date of service", "member": "who the patient on the CURRENT page is",
             "provider": "whether the CURRENT page is signed by a provider, and by whom"}
COMBINED_SYSTEM = (
    "You check values read from one page of a scanned US medical record. You are asked one or more of the "
    "questions below, only those listed in ASK. Answer JSON only, one key per question asked, each holding "
    'that question\'s JSON answer: {"dos": {...}, "member": {...}, "provider": {...}}.'
)


def page_messages(chart_name: str, page: dict[str, Any], facts: dict[str, dict[str, Any]], text: str,
                  send: str) -> list[dict[str, Any]]:
    """One call for every module the page was flagged for (2026-12-05, user: a single pass)."""
    modules = [m for m in MODULES if m in facts]
    system = COMBINED_SYSTEM + "".join(f"\n\n### {m}\n{SYSTEMS[m]}" for m in modules)
    parts = [{"type": "text", "text": "ASK: " + ", ".join(modules)},
             {"type": "text", "text": "FACTS (JSON, by question):\n" + json.dumps(facts, default=str)}]
    # The provider question needs the ink: the image goes with it whatever the input mode.
    parts += _page_parts(chart_name, page["page_name"], text, "both" if "provider" in modules and send == "text" else send)
    parts.append({"type": "text", "text": "Give " + "; ".join(f"{m}: {QUESTIONS[m]}" for m in modules) + "."})
    return [{"role": "system", "content": system}, {"role": "user", "content": parts}]


def split_answer(got: dict[str, Any], modules: list[str]) -> dict[str, dict[str, Any]]:
    """The one call's result as each module's {json, error, model, tokens}; the tokens go on the
    first module only (they are counted once, on the call's usage row)."""
    out: dict[str, dict[str, Any]] = {}
    whole = got.get("json") if isinstance(got.get("json"), dict) else None
    for m in modules:
        one: dict[str, Any] = {k: got[k] for k in ("model",) if got.get(k)}
        if "error" in got and whole is None:
            one["error"] = got["error"]
        else:
            part = (whole or {}).get(m)
            if isinstance(part, dict):
                one["json"] = part
            else:
                one["error"] = f"the answer had no '{m}' part"
        out[m] = one
    return out


def provider_answer(found: Optional[dict[str, Any]], text: str, signed: bool, name: Optional[str],
                    extracted: Optional[float]) -> Optional[dict[str, Any]]:
    """The checked signature answer {signed, name, credentials, confidence, agrees}, or None when it is
    not usable. A name that is not in the OCR text is dropped (a handwritten signer may be ink only)."""
    if not isinstance(found, dict) or not isinstance(found.get("signed"), bool):
        return None
    llm_signed = found["signed"]
    llm_name = str(found.get("provider_name") or "").strip() or None if llm_signed else None
    if llm_name and not cases.name_on_page(llm_name, text):
        llm_name = None
    credentials = str(found.get("credentials") or "").strip()[:60] or None if llm_signed else None
    agrees = llm_signed == signed
    return {"signed": llm_signed, "name": llm_name or (name if llm_signed and agrees else None),
            "credentials": credentials, "agrees": agrees,
            "confidence": combined_confidence(_stated(found), extracted, agrees)}


def _note_end(pid: int, continuity: dict[int, dict[str, Any]], kinds: dict[int, dict[str, Any]]) -> bool:
    """The page is the note-end page of a Progress Note document (2026-12-05, user: the page the
    provider signs; continuity.pn_sections, or the document's last page when none is signed).
    Without the sections (an older preview): the last page of a Progress Note document."""
    from modules.page_classify.result import names_of

    c = continuity.get(pid) or {}
    if "is_note_end" in c and any(row.get("pn_section") for row in continuity.values()
                                  if row.get("document_seq") == c.get("document_seq")):
        return bool(c.get("is_note_end"))
    if c.get("position") not in ("last", "single"):
        return False
    doc = c.get("document_seq")
    pages = [p for p, row in continuity.items() if row.get("document_seq") == doc] if doc is not None else [pid]
    return any("Progress Note" in names_of(kinds.get(p) or {}) for p in pages)


def _stated(found: dict[str, Any]) -> float:
    n = cases.number(found.get("confidence"))
    return 0.5 if n is None else max(0.0, min(1.0, n))


def combined_confidence(stated: float, extracted: Optional[float], agrees: bool) -> float:
    """The LLM's own confidence, at most 0.90 when it changes the value; agreeing, the higher of the
    two, at most 0.95."""
    if agrees:
        return round(min(AGREED_MAX, max(stated, extracted or 0.0)), 4)
    return round(min(CHANGED_MAX, stated), 4)


def dos_answer(found: Optional[dict[str, Any]], own_from: Optional[str], own_to: Optional[str],
               extracted: Optional[float]) -> Optional[dict[str, Any]]:
    """The checked DOS answer {from, to, confidence, agrees} or None when it is not usable."""
    if not isinstance(found, dict):
        return None
    raw_from, raw_to = found.get("dos_from"), found.get("dos_to")
    dos_from = cases.iso(raw_from) if raw_from not in (None, "", "null") else None
    if raw_from not in (None, "", "null") and dos_from is None:
        return None
    dos_to = (cases.iso(raw_to) if raw_to not in (None, "", "null") else None) or dos_from
    if dos_from and dos_to and dos_to < dos_from:
        dos_to = dos_from
    agrees = dos_from == own_from and (dos_to or None) == ((own_to or own_from) or None)
    return {"from": dos_from, "to": dos_to, "agrees": agrees,
            "confidence": combined_confidence(_stated(found), extracted, agrees)}


def member_answer(found: Optional[dict[str, Any]], text: str, name: Optional[str], dob: Optional[str],
                  extracted: Optional[float]) -> Optional[dict[str, Any]]:
    """The checked member answer {name, dob, confidence, agrees} or None when it is not usable (a
    name not on the page, a DOB that is not a date)."""
    if not isinstance(found, dict):
        return None
    llm_name = str(found.get("patient_name") or "").strip() or None
    if llm_name and not cases.name_on_page(llm_name, text):
        return None
    raw_dob = found.get("patient_dob")
    llm_dob = cases.iso(raw_dob) if raw_dob not in (None, "", "null") else None
    if raw_dob not in (None, "", "null") and llm_dob is None:
        return None
    agrees = cases._person_key(llm_name) == cases._person_key(name) and llm_dob == dob
    return {"name": llm_name, "dob": llm_dob, "agrees": agrees,
            "confidence": combined_confidence(_stated(found), extracted, agrees)}


# --- the stage -------------------------------------------------------------------------------


def _neighbour(page: Optional[dict[str, Any]], own: dict[int, Optional[str]], kv: dict[int, list[str]],
               continuity: dict[int, dict[str, Any]], kinds: dict[int, dict[str, Any]],
               flags: dict[int, str]) -> Optional[dict[str, Any]]:
    if page is None:
        return None
    pid = page["id"]
    c = continuity.get(pid) or {}
    return {"page_number": page.get("page_number"), "blank_junk": flags.get(pid) or "main",
            "document": c.get("document_seq"), "position": c.get("position"),
            "page_type": (kinds.get(pid) or {}).get("page_type"), "extracted_dos": own.get(pid),
            "key_value_dates": kv.get(pid) or []}


def _visit_document(pid: int, continuity: dict[int, dict[str, Any]], kinds: dict[int, dict[str, Any]]) -> bool:
    """The page's document needs a DOS: not every page a default-DOS (non-visit) type."""
    from modules.continuity.engine import uses_default_final_dos
    from modules.page_classify.result import names_of

    doc = (continuity.get(pid) or {}).get("document_seq")
    pages = [p for p, c in continuity.items() if c.get("document_seq") == doc] if doc is not None else [pid]
    return not all(uses_default_final_dos(*names_of(kinds.get(p) or {})) for p in pages)


def preliminary_documents(chart_id: int, chart_name: str, pages: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """page_id -> {"document_seq", "position"}: continuity's documents on the Extracted values
    (continuity.stage.preview). Any error leaves {} (the cases that need a document do not fire)."""
    try:
        from modules.continuity.stage import preview

        return preview(chart_id, chart_name, pages)
    except Exception as exc:  # noqa: BLE001 - LLM assist must never stop the chart
        logger.warning("llm assist chart=%s: preliminary documents not worked out (%s)", chart_name, str(exc)[:200])
        return {}


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    from common import llm_usage
    from modules.extraction import staging as extraction_staging

    s = settings()
    ready = {m: bool(status(m)["ready"]) for m in ("dos", "member", "provider")}
    with stage_run(chart_id, STAGE, force=force) as ctx:
        with connect() as conn:
            final_bj = get_blank_junk_final(conn, chart_id)
            dos = get_dos_map(conn, chart_id)
            members = get_member_extraction_map(conn, chart_id)
            signatures = get_provider_signature_map(conn, chart_id)
            kinds = get_page_classification_map(conn, chart_id)
            quality = get_quality_map(conn, chart_id)
            texts_by_engine = {e: get_ocr_texts(conn, chart_id, e) for e in ("tesseract", "docling", "azuredocintel")}
        # 2026-12-05 (user): continuity runs after this stage and reads its answers, so the
        # documents here are continuity's preliminary ones (Extracted values, nothing written).
        continuity = preliminary_documents(chart_id, ctx.chart_name, ctx.pages)
        staged = extraction_staging.read(ctx.chart_name)
        flags = {pid: str((row or {}).get("blank_junk_flag") or "") for pid, row in final_bj.items()}
        pages = sorted(ctx.pages, key=lambda p: (int(p.get("page_number") or 0), p["id"]))

        def text_of(pid: int) -> str:
            return best_page_text(final2=texts_by_engine["azuredocintel"].get(pid),
                                  final1=texts_by_engine["docling"].get(pid),
                                  prelim=texts_by_engine["tesseract"].get(pid), quality_row=quality.get(pid)) or ""

        def rows_of(page: dict[str, Any], field: str) -> list[dict[str, Any]]:
            sp = staged.page(page["page_name"]) if staged is not None else None
            return list(sp.rows(field)) if sp is not None else []

        own = {p["id"]: cases.iso((dos.get(p["id"]) or {}).get("date_of_service_from")) for p in pages}
        kv = {p["id"]: cases.kv_dates(rows_of(p, "dos")) for p in pages}
        doc_date = cases.document_dates([p for p in pages if flags.get(p["id"]) not in cases.NOT_SENT_FLAGS],
                                        continuity, own)
        mains = [p for p in pages if flags.get(p["id"]) not in cases.NOT_SENT_FLAGS]
        index = {p["id"]: i for i, p in enumerate(mains)}

        jobs: list[tuple[str, dict[str, Any], list[str], dict[str, Any]]] = []
        for page in mains:
            pid = page["id"]
            row = dos.get(pid)
            if row is not None:
                position = (continuity.get(pid) or {}).get("position")
                reasons = cases.dos_cases(
                    pid, own_from=own[pid], confidence=cases.number(row.get("confidence")), position=position,
                    document_date=doc_date.get(pid), kv_rows=rows_of(page, "dos"),
                    visit_document=_visit_document(pid, continuity, kinds))
                if reasons:
                    i = index[pid]
                    facts = {
                        "page_number": page.get("page_number"), "page_type": (kinds.get(pid) or {}).get("page_type"),
                        "document_position": position, "document_date": doc_date.get(pid),
                        "extracted_dos": {"from": own[pid], "to": cases.iso(row.get("date_of_service_to")),
                                          "confidence": cases.number(row.get("confidence"))},
                        "key_value_dos_candidates": _kv_view(rows_of(page, "dos"), "key", "sentence", "value", "dos_from",
                                                             "dos_to", "tier", "score", "model_score", "accepted", "selected"),
                        "previous_page": _neighbour(mains[i - 1] if i > 0 else None, own, kv, continuity, kinds, flags),
                        "next_page": _neighbour(mains[i + 1] if i + 1 < len(mains) else None, own, kv, continuity, kinds, flags),
                    }
                    jobs.append(("dos", page, reasons, facts))
            member = members.get(pid)
            if member is not None:
                reasons = cases.member_cases(name=member.get("extracted_name"), dob=member.get("extracted_dob"),
                                             confidence=cases.number(member.get("confidence")),
                                             name_rows=rows_of(page, "name"))
                if reasons:
                    facts = {
                        "requested_member": {"name": member.get("provided_name"), "dob": cases.iso(member.get("provided_dob"))},
                        "extracted": {"name": member.get("extracted_name"), "dob": cases.iso(member.get("extracted_dob")),
                                      "confidence": cases.number(member.get("confidence"))},
                        "key_value_name_candidates": _kv_view(rows_of(page, "name"), "key", "sentence", "value", "score",
                                                              "model_score", "accepted", "selected"),
                        "key_value_dob_candidates": _kv_view(rows_of(page, "dob"), "key", "sentence", "value", "score",
                                                             "model_score", "accepted", "selected"),
                    }
                    jobs.append(("member", page, reasons, facts))
            signature = signatures.get(pid)
            if signature is not None:
                reasons = cases.provider_cases(signature=signature, credential_rows=rows_of(page, "provider_credentials"),
                                               esig_rows=rows_of(page, "electronic_signature"),
                                               note_end=_note_end(pid, continuity, kinds))
                if reasons:
                    facts = {
                        "page_type": (kinds.get(pid) or {}).get("page_type"),
                        "document_position": (continuity.get(pid) or {}).get("position"),
                        "extracted": {"signed": bool(signature.get("signature_present")),
                                      "provider_name": signature.get("provider_name"),
                                      "credentials": signature.get("provider_credentials"),
                                      "confidence": cases.number(signature.get("confidence"))},
                        "key_value_signature_candidates": _kv_view(rows_of(page, "electronic_signature"), "key", "region",
                                                                   "sentence", "provider_name", "designation", "source",
                                                                   "score", "model_score", "accepted", "selected"),
                        "key_value_provider_name_candidates": _kv_view(rows_of(page, "provider_name"), "key", "region",
                                                                       "sentence", "value", "accepted", "selected"),
                        "key_value_credential_candidates": _kv_view(rows_of(page, "provider_credentials"), "key", "region",
                                                                    "sentence", "value", "accepted", "selected"),
                    }
                    jobs.append(("provider", page, reasons, facts))

        # One call per page for every module it was flagged for (and that is on): a single pass.
        reasons_of = {(kind, page["id"]): reasons for kind, page, reasons, _f in jobs}
        calls: dict[int, dict[str, Any]] = {}
        for kind, page, _r, facts in jobs:
            if ready[kind]:
                calls.setdefault(page["id"], {"page": page, "facts": {}})["facts"][kind] = facts
        modules_of = {pid: [m for m in MODULES if m in c["facts"]] for pid, c in calls.items()}
        results: dict[int, dict[str, Any]] = {}
        if calls:
            batch = {pid: page_messages(ctx.chart_name, c["page"], c["facts"], text_of(pid), s["input"])
                     for pid, c in calls.items()}
            with ThreadPoolExecutor(max_workers=WORKERS) as pool:
                futures = {pid: pool.submit(call, messages, chart_id, len(modules_of[pid])) for pid, messages in batch.items()}
            results = {pid: f.result() for pid, f in futures.items()}
            # 2026-12-06 (user): each call's tokens on its page's page_usage row, with the modules it
            # answered and the case codes that sent it.
            from modules.blank_junk.llm_judge import record_usage

            for pid, got in results.items():
                if got.get("tokens"):
                    record_usage(chart_id, got.get("model") or "", {}, page_id=pid,
                                 modules=tuple(modules_of[pid]),
                                 cases=tuple(r for m in modules_of[pid] for r in reasons_of.get((m, pid), [])),
                                 tokens=got["tokens"])
        answers: dict[tuple[str, int], dict[str, Any]] = {
            (m, pid): one for pid, got in results.items() for m, one in split_answer(got, modules_of[pid]).items()}

        usage_rows: list[dict[str, Any]] = []
        log: list[dict[str, Any]] = []
        sent = changed = 0
        with connect() as conn:
            for page in pages:
                pid = page["id"]
                if pid in dos:
                    row = dos[pid]
                    own_to = cases.iso(row.get("date_of_service_to"))
                    extracted_conf = cases.number(row.get("confidence"))
                    value = {"llm_dos_from": own[pid], "llm_dos_to": own_to, "llm_confidence": extracted_conf,
                             "llm_method": "extracted"}
                    detail: dict[str, Any] = {"based_on": {"from": own[pid], "to": own_to}}
                    key = ("dos", pid)
                    if key in reasons_of:
                        detail["cases"] = reasons_of[key]
                        detail["modules"] = modules_of.get(pid) or []
                        got = answers.get(key) or {"error": status("dos")["reason"] or "not called"}
                        detail.update({k: got.get(k) for k in ("error", "model") if got.get(k)})
                        checked = dos_answer(got.get("json"), own[pid], own_to, extracted_conf) if "error" not in got else None
                        if got.get("json") is not None:
                            detail["answer"] = {k: got["json"].get(k) for k in ("dos_from", "dos_to", "confidence", "reason")}
                        if checked is not None:
                            value = {"llm_dos_from": checked["from"], "llm_dos_to": checked["to"],
                                     "llm_confidence": checked["confidence"], "llm_method": "llm"}
                            detail["agrees"] = checked["agrees"]
                            changed += 0 if checked["agrees"] else 1
                        elif "error" not in got:
                            detail["error"] = "answer not usable (not a date)"
                        log.append({"page": page["page_name"], "page_number": page.get("page_number"), "field": "dos",
                                    **detail, "llm_assist": value})
                    set_dos_llm_assist(conn, chart_id=chart_id, page_id=pid, llm_detail=detail, **value)
                if pid in members:
                    m = members[pid]
                    name, dob = m.get("extracted_name") or None, cases.iso(m.get("extracted_dob"))
                    extracted_conf = cases.number(m.get("confidence"))
                    value = {"llm_name": name, "llm_dob": dob, "llm_confidence": extracted_conf, "llm_method": "extracted"}
                    detail = {"based_on": {"name": name, "dob": dob}}
                    key = ("member", pid)
                    if key in reasons_of:
                        detail["cases"] = reasons_of[key]
                        detail["modules"] = modules_of.get(pid) or []
                        got = answers.get(key) or {"error": status("member")["reason"] or "not called"}
                        detail.update({k: got.get(k) for k in ("error", "model") if got.get(k)})
                        checked = member_answer(got.get("json"), text_of(pid), name, dob, extracted_conf) if "error" not in got else None
                        if got.get("json") is not None:
                            detail["answer"] = {k: got["json"].get(k) for k in ("patient_name", "patient_dob", "confidence", "reason")}
                        if checked is not None:
                            value = {"llm_name": checked["name"], "llm_dob": checked["dob"],
                                     "llm_confidence": checked["confidence"], "llm_method": "llm"}
                            detail["agrees"] = checked["agrees"]
                            changed += 0 if checked["agrees"] else 1
                        elif "error" not in got:
                            detail["error"] = "answer not usable (a name not on the page or a DOB that is not a date)"
                        log.append({"page": page["page_name"], "page_number": page.get("page_number"), "field": "member",
                                    **detail, "llm_assist": value})
                    set_member_llm_assist(conn, chart_id=chart_id, page_id=pid, llm_detail=detail, **value)
                if pid in signatures:
                    sig = signatures[pid]
                    signed = bool(sig.get("signature_present"))
                    name, creds = sig.get("provider_name") or None, sig.get("provider_credentials") or None
                    extracted_conf = cases.number(sig.get("confidence"))
                    value = {"llm_signature_present": signed, "llm_provider_name": name, "llm_provider_credentials": creds,
                             "llm_confidence": extracted_conf, "llm_method": "extracted"}
                    detail = {"based_on": {"signed": signed, "name": name}}
                    key = ("provider", pid)
                    if key in reasons_of:
                        detail["cases"] = reasons_of[key]
                        detail["modules"] = modules_of.get(pid) or []
                        got = answers.get(key) or {"error": status("provider")["reason"] or "not called"}
                        detail.update({k: got.get(k) for k in ("error", "model") if got.get(k)})
                        checked = provider_answer(got.get("json"), text_of(pid), signed, name, extracted_conf) if "error" not in got else None
                        if got.get("json") is not None:
                            detail["answer"] = {k: got["json"].get(k) for k in ("signed", "provider_name", "credentials", "confidence", "reason")}
                        if checked is not None:
                            value = {"llm_signature_present": checked["signed"], "llm_provider_name": checked["name"],
                                     "llm_provider_credentials": checked["credentials"] or (creds if checked["agrees"] else None),
                                     "llm_confidence": checked["confidence"], "llm_method": "llm"}
                            detail["agrees"] = checked["agrees"]
                            changed += 0 if checked["agrees"] else 1
                        elif "error" not in got:
                            detail["error"] = "answer not usable (no signed true / false)"
                        log.append({"page": page["page_name"], "page_number": page.get("page_number"), "field": "provider",
                                    **detail, "llm_assist": value})
                    set_provider_llm_assist(conn, chart_id=chart_id, page_id=pid, llm_detail=detail, **value)
                got = results.get(pid)
                if got is not None and got.get("tokens"):
                    sent += 1
                    usage_rows.append(llm_usage.row(page.get("page_number") or page["page_name"], MODULE, STEP,
                                                    got.get("model") or "", got["tokens"],
                                                    modules=", ".join(modules_of[pid])))
                if pid in ctx.todo:
                    mark_completed(conn, ctx, pid)

        for old in MODULES:  # the per-module rows of runs before the single pass
            llm_usage.record(ctx.chart_name, old, STEP, [])
        llm_usage.record(ctx.chart_name, MODULE, STEP, usage_rows)
        call_log = [{"page": calls[pid]["page"]["page_name"], "page_number": calls[pid]["page"].get("page_number"),
                     "modules": ", ".join(modules_of[pid]), "error": results.get(pid, {}).get("error"),
                     "tokens": results.get(pid, {}).get("tokens")} for pid in calls]
        _write_log(ctx.chart_name, log, status(), call_log)
        state = status()
        summary = {"cases": len(jobs), "pages_sent": len(calls), "sent": sent, "changed": changed, "ready": ready, "reason": state["reason"]}
        logger.info("llm assist: %s case(s), %s call(s) (one per page), %s value(s) changed%s", len(jobs), sent, changed,
                    f" ({state['reason']})" if state["reason"] else "")
        return summary


def _write_log(chart_name: str, log: list[dict[str, Any]], state: dict[str, Any],
               call_log: Optional[list[dict[str, Any]]] = None) -> None:
    """``staging/llm_assist.json``: every call (page, the modules it asked), every field sent, why, the
    answer and the value kept."""
    try:
        from common.config import staging_dir

        path = staging_dir(chart_name) / OUTPUT_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {"chart_name": chart_name, "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "status": {k: state.get(k) for k in ("enabled", "ready", "reason", "deployment", "input", "modules")},
                "cases_about": cases.__doc__, "calls": call_log or [], "pages": log}
        path.write_text(json.dumps(body, indent=1, default=str), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001 - the log is for people, not the run
        logger.warning("llm_assist.json not written for %s: %s", chart_name, exc)
