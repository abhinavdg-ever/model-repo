"""Stage ``llm_page_type`` (2026-12-12, user; overhaul doc stage 5): the low-confidence page types go to
the LLM before continuity, because continuity reads page types. It replaces the ``llm_assist`` stage at
the same place in the chain.

* Which pages: the page-type stage's flags (``staging/llm_flags.csv`` module page_type: T1 a page type
  under ``flags.T1.confidence_below``, T2 Others), never a Blank / Junk page. No budget.
* The call (task ``page_type``): the page's lines with their positions and its section headers -- or its
  image INSTEAD when it is handwritten, mixed, a form, visual or read Low -- with the top leaves and
  their probabilities, the previous and next pages' types, the previous page's encounter type and the
  encounter model's. The LLM keeps the encounter: never an unrelated family at random inside a note.
* The answer: a taxonomy leaf -> ``page_classification.llm_*`` (Final's vote reads it,
  ``values.apply_to_classification``); its encounter type (from the page alone, null when not stated)
  updates the page's Extracted encounter type (``llm_detail.encounter``, read by continuity). Each
  confidence = min(original + 0.20, the LLM's) (``confidence.after_llm``).
* Member, DOS and signature questions are NOT asked here: they stay in the page's cart
  (``staging/llm_flags.csv``) for ``llm_final`` (stage 8). Their ``llm_*`` columns get a copy of
  Extracted on every page (method ``extracted``), so no earlier run's answer is read as this run's.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

from apps.worker.stages._support import mark_completed, stage_run
from common import llm_checks, llm_flags, llm_usage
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
    set_page_type_llm,
    set_provider_llm_assist,
)
from modules.llm_assist import caller, cases, layout

logger = logging.getLogger(__name__)

STAGE = "llm_page_type"
MODULE = "page_type"
TASK = "page_type"
IMAGE_KINDS = ("handwritten", "mixed", "form", "visual")


def _image_instead(quality: dict[str, Any], has_text: bool) -> bool:
    """Handwritten, mixed, a form, visual or read Low -> the image instead of the text."""
    kind = str(quality.get("printed_or_handwritten") or "").strip().lower()
    detail = quality.get("quality_detail") if isinstance(quality.get("quality_detail"), dict) else {}
    doc_type = str((detail or {}).get("document_type") or "").strip().lower()
    grade = str(quality.get("final_quality") or quality.get("quality_tag") or "").strip().lower()
    return not has_text or kind in IMAGE_KINDS or doc_type in IMAGE_KINDS or grade == "low"


def encounter_types() -> list[str]:
    from modules.continuity import encounter

    return list(encounter.canon()["classes"])


def encounter_of(kind: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The page's Extracted encounter answer: the LLM's (``llm_detail.encounter``) when it gave one,
    else the encounter model's (``axes.encounter_model``)."""
    from modules.continuity import encounter
    from modules.page_classify import result as page_result

    detail = kind.get("llm_detail")
    if isinstance(detail, str):
        import json

        try:
            detail = json.loads(detail)
        except ValueError:
            detail = None
    found = (detail or {}).get("encounter") if isinstance(detail, dict) else None
    if isinstance(found, dict) and found.get("class"):
        return found
    return encounter.model_answer(page_result.stored(kind))


def values(kind: dict[str, Any], *, headers: tuple[str, ...], previous: Optional[dict[str, Any]],
           following: Optional[dict[str, Any]]) -> dict[str, Any]:
    """The prompt's FACTS for one page."""
    from modules.llm_assist import prompts
    from modules.llm_assist.stage import page_type_candidates, page_type_path

    numbered = page_type_candidates(kind)
    model = encounter_of(kind) or {}
    prev_encounter = encounter_of(previous or {}) if previous else None
    return {
        "top_leaves_with_probabilities": [{k: c[k] for k in ("n", "path", "score") if k in c} for c in numbered],
        "section_headers": list(headers) or "none",
        "prev_type": page_type_path(previous or {}) if previous else "none (first page)",
        "prev_encounter": (prev_encounter or {}).get("class") or "none",
        "next_type": page_type_path(following or {}) if following else "none (last page)",
        "encounter_type": model.get("class") or "none",
        "encounter_conf": model.get("p") if model.get("p") is not None else "none",
        "leaf_list": "\n" + "\n".join(prompts.page_type_paths()),
        "encounter_types": encounter_types(),
    }


def answer(found: Optional[dict[str, Any]], kind: dict[str, Any]) -> Optional[dict[str, Any]]:
    """{path, page_type, page_subtype, category, confidence, agrees, encounter} or None (not a leaf of
    the taxonomy). ``encounter``: {class, p, source} or None."""
    from modules import confidence as conf
    from modules.llm_assist.stage import page_type_answer, page_type_candidates, page_type_path

    if not isinstance(found, dict):
        return None
    reshaped = {**found, "path": found.get("leaf") or found.get("path")}
    checked = page_type_answer(reshaped, page_type_candidates(kind), page_type_path(kind),
                               kind.get("classification_category"), cases.number(kind.get("confidence")))
    if checked is None:
        return None
    checked["confidence"] = conf.after_llm(cases.number(kind.get("confidence")), found.get("confidence"))
    enc = found.get("encounter_type")
    names = {n.casefold(): n for n in encounter_types()}
    if isinstance(enc, str) and enc.strip().casefold() in names:
        before = encounter_of(kind) or {}
        checked["encounter"] = {"class": names[enc.strip().casefold()], "source": "llm",
                                "p": conf.after_llm(cases.number(before.get("p")), found.get("encounter_confidence")),
                                "model_class": before.get("class"), "model_p": before.get("p")}
    else:
        checked["encounter"] = None
    return checked


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    from modules.blank_junk.stage import section_heading_canon
    from modules.llm_assist.stage import status

    with stage_run(chart_id, STAGE, force=force) as ctx:
        with connect() as conn:
            final_bj = get_blank_junk_final(conn, chart_id)
            kinds = get_page_classification_map(conn, chart_id)
            quality = get_quality_map(conn, chart_id)
            dos = get_dos_map(conn, chart_id)
            members = get_member_extraction_map(conn, chart_id)
            signatures = get_provider_signature_map(conn, chart_id)
            raws = {e: get_ocr_texts(conn, chart_id, e) for e in layout.ENGINES}
        pages = sorted(ctx.pages, key=lambda p: (int(p.get("page_number") or 0), p["id"]))
        flag = {pid: str((row or {}).get("blank_junk_flag") or "") for pid, row in final_bj.items()}
        content = [p for p in pages if flag.get(p["id"]) not in ("blank", "junk", "duplicate")]
        at = {p["id"]: i for i, p in enumerate(content)}
        flagged = {pid: f.get(MODULE) for pid, f in llm_flags.read(ctx.chart_name).items()
                   if f.get(MODULE) and pid in at and pid in kinds}
        headers = section_heading_canon(ctx.chart_name)
        on = bool(status(MODULE)["ready"])

        def page_raws(pid: int) -> dict[str, Any]:
            return {e: raws[e].get(pid) for e in layout.ENGINES}

        def ask(pid: int) -> dict[str, Any]:
            i = at[pid]
            page = content[i]
            previous = kinds.get(content[i - 1]["id"]) if i > 0 else None
            following = kinds.get(content[i + 1]["id"]) if i + 1 < len(content) else None
            facts = values(kinds[pid], headers=tuple(headers.get(page["page_name"]) or ()), previous=previous,
                           following=following)
            text = layout.layout_text(page_raws(pid))[0]
            if _image_instead(quality.get(pid) or {}, bool((text or "").strip())):
                return caller.ask(TASK, facts, module=MODULE, images=[("this page", caller.page_image(ctx.chart_name, page["page_name"]))],
                                  chart_id=chart_id, page_id=pid, codes=tuple(f.get("code") for f in flagged[pid]))
            return caller.ask(TASK, facts, module=MODULE, text=text, chart_id=chart_id, page_id=pid,
                              codes=tuple(f.get("code") for f in flagged[pid]))

        answers: dict[int, dict[str, Any]] = {}
        if on and flagged:
            from modules.llm_assist.stage import _canon_value

            with ThreadPoolExecutor(max_workers=max(1, int(_canon_value("workers", 2)))) as pool:
                futures = {pid: pool.submit(ask, pid) for pid in flagged}
            answers = {pid: f.result() for pid, f in futures.items()}

        rows, changed = [], 0
        with connect() as conn:
            for page in pages:
                pid = page["id"]
                kind = kinds.get(pid)
                if kind is not None:
                    changed += _write_page_type(conn, chart_id, page, kind, flagged.get(pid), answers.get(pid), rows)
                _copy_extracted(conn, chart_id, pid, dos.get(pid), members.get(pid), signatures.get(pid))
                if pid in ctx.todo:
                    mark_completed(conn, ctx, pid)
        llm_checks.record(ctx.chart_name, STAGE, rows)
        llm_usage.record(ctx.chart_name, MODULE, STAGE, llm_checks.usage_rows(rows, MODULE, STAGE))
        # The one-stage files of runs before the overhaul: no stale rows.
        llm_usage.record(ctx.chart_name, "llm", "llm_assist", [])
        summary = {"flagged": len(flagged), "asked": len(answers), "changed": changed, "llm_on": on}
        logger.info("llm_page_type: %d page(s) with a low-confidence page type, %d asked, %d changed%s",
                    len(flagged), len(answers), changed, "" if on else " (LLM_PAGE_TYPE off)")
        return summary


def _write_page_type(conn: Any, chart_id: int, page: dict[str, Any], kind: dict[str, Any],
                     page_flags: Optional[list[dict[str, Any]]], got: Optional[dict[str, Any]],
                     rows: list[dict[str, Any]]) -> int:
    """The page's page-type answer on its classification row (or the row cleared of an earlier run's);
    1 when the LLM changed the page type."""
    from modules.llm_assist.stage import page_type_path

    pid = page["id"]
    own = {"path": page_type_path(kind), "confidence": cases.number(kind.get("confidence"))}
    if not page_flags:
        if kind.get("llm_method"):
            set_page_type_llm(conn, chart_id=chart_id, page_id=pid, llm_page_type=None, llm_page_subtype=None,
                              llm_classification_category=None, llm_confidence=None, llm_method=None, llm_detail=None)
        return 0
    codes = " ".join(str(f.get("code")) for f in page_flags)
    if got is None:
        if kind.get("llm_method"):
            set_page_type_llm(conn, chart_id=chart_id, page_id=pid, llm_page_type=None, llm_page_subtype=None,
                              llm_classification_category=None, llm_confidence=None, llm_method=None, llm_detail=None)
        rows.append(llm_checks.row(STAGE, page, "page_type", case=codes, sent=False,
                                   not_sent_why="LLM_PAGE_TYPE off or not configured", extracted=own))
        return 0
    checked = answer(got.get("json"), kind) if "error" not in got else None
    detail = caller.stamp(got, method="llm" if checked else "rejected",
                          confidence=None if checked is None else checked["confidence"],
                          cases=codes.split(), based_on={"page_type": kind.get("page_type"),
                                                         "page_subtype": kind.get("page_subtype"), "path": own["path"]})
    if checked is None:
        detail.setdefault("error", "answer not usable (not a leaf of the taxonomy)")
        set_page_type_llm(conn, chart_id=chart_id, page_id=pid, llm_page_type=kind.get("page_type"),
                          llm_page_subtype=kind.get("page_subtype"), llm_classification_category=kind.get("classification_category"),
                          llm_confidence=own["confidence"], llm_method="rejected", llm_detail=detail)
        rows.append(llm_checks.row(STAGE, page, "page_type", case=codes, sent=True, answer=got, extracted=own,
                                   method="rejected", error=detail["error"]))
        return 0
    detail.update(answer={"path": checked["path"]}, agrees=checked["agrees"])
    if checked.get("encounter"):
        detail["encounter"] = checked["encounter"]
    set_page_type_llm(conn, chart_id=chart_id, page_id=pid, llm_page_type=checked["page_type"],
                      llm_page_subtype=checked["page_subtype"], llm_classification_category=checked["category"],
                      llm_confidence=checked["confidence"], llm_method="llm", llm_detail=detail)
    rows.append(llm_checks.row(STAGE, page, "page_type", case=codes, sent=True, answer=got, extracted=own,
                               kept={"path": checked["path"], "encounter": (checked.get("encounter") or {}).get("class")},
                               method="llm", confidence=checked["confidence"], agrees=checked["agrees"]))
    return 0 if checked["agrees"] else 1


def _copy_extracted(conn: Any, chart_id: int, pid: int, dos_row: Optional[dict[str, Any]],
                    member_row: Optional[dict[str, Any]], sig_row: Optional[dict[str, Any]]) -> None:
    """Member, DOS and signature are asked in llm_final (their cart): here their llm_* columns get a
    copy of Extracted (method ``extracted``), so an earlier run's answer is never read as this run's."""
    if dos_row is not None:
        own_from, own_to = cases.iso(dos_row.get("date_of_service_from")), cases.iso(dos_row.get("date_of_service_to"))
        set_dos_llm_assist(conn, chart_id=chart_id, page_id=pid, llm_dos_from=own_from, llm_dos_to=own_to,
                           llm_confidence=cases.number(dos_row.get("confidence")), llm_method="extracted",
                           llm_detail={"based_on": {"from": own_from, "to": own_to}, "held_for": "llm_final"})
    if member_row is not None:
        name, dob = member_row.get("extracted_name") or None, cases.iso(member_row.get("extracted_dob"))
        set_member_llm_assist(conn, chart_id=chart_id, page_id=pid, llm_name=name, llm_dob=dob,
                              llm_confidence=cases.number(member_row.get("confidence")), llm_method="extracted",
                              llm_detail={"based_on": {"name": name, "dob": dob}, "held_for": "llm_final"})
    if sig_row is not None:
        signed = bool(sig_row.get("signature_present"))
        name = sig_row.get("provider_name") or None
        set_provider_llm_assist(conn, chart_id=chart_id, page_id=pid, llm_signature_present=signed, llm_provider_name=name,
                                llm_provider_credentials=sig_row.get("provider_credentials") or None,
                                llm_confidence=cases.number(sig_row.get("confidence")), llm_method="extracted",
                                llm_detail={"based_on": {"signed": signed, "name": name}, "held_for": "llm_final"})
