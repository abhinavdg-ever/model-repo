"""Stage ``llm_page_type`` (2026-12-12, user; overhaul doc stage 5): the low-confidence page types go to
the LLM before continuity, because continuity reads page types. It replaces the ``llm_assist`` stage at
the same place in the chain.

* Which pages: the page-type stage's flags (``staging/llm_flags.csv`` module page_type: T1 a page type
  under ``flags.T1.confidence_below``, T2 Others), never a Blank / Junk page. No budget.
* The call (task ``page_type``): the page's lines with their positions and its section headers -- or its
  image INSTEAD when it is handwritten, mixed, a form, visual or read Low -- with the top leaves and
  their probabilities, the previous and next pages' types, the previous page's encounter type and the
  encounter model's. The LLM keeps the encounter: never an unrelated family at random inside a note.
* The answer (2026-12-12, user: Extracted = the stage tables, Final = imaging_final, Final (LLM) =
  imaging_final_llm): a taxonomy leaf and the page's encounter type, kept in
  ``staging/llm_answers.json`` (common/llm_answers) for llm_final, which writes them on the page's
  imaging_final_llm row. Continuity and Final read the model's page type and encounter. Each
  confidence = min(original + 0.20, the LLM's) (``confidence.after_llm``).
* Member, DOS and signature questions are NOT asked here: they stay in the page's cart
  (``staging/llm_flags.csv``) for ``llm_final``.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

from apps.worker.stages._support import mark_completed, stage_run
from common import llm_answers, llm_checks, llm_flags, llm_usage
from common.db import (
    connect,
    get_blank_junk_final,
    get_ocr_texts,
    get_page_classification_map,
    get_quality_map,
)
from modules.llm_assist import caller, cases, layout

logger = logging.getLogger(__name__)

STAGE = "llm_page_type"
MODULE = "page_type"
TASK = "page_type"
# 2026-12-21 (user: "For visual, uncertain, handwritten - image should go"): Uncertain too.
IMAGE_KINDS = ("handwritten", "mixed", "form", "visual", "uncertain")


def _image_instead(quality: dict[str, Any], has_text: bool) -> bool:
    """Handwritten, mixed, a form, visual, uncertain or read Low -> the image instead of the text."""
    kind = str(quality.get("printed_or_handwritten") or "").strip().lower()
    detail = quality.get("quality_detail") if isinstance(quality.get("quality_detail"), dict) else {}
    doc_type = str((detail or {}).get("document_type") or "").strip().lower()
    grade = str(quality.get("final_quality") or quality.get("quality_tag") or "").strip().lower()
    return not has_text or kind in IMAGE_KINDS or doc_type in IMAGE_KINDS or grade == "low"


def page_kind(quality: dict[str, Any]) -> str:
    """The page's kind from the quality stage: printed, handwritten, mixed, form, visual ..."""
    detail = quality.get("quality_detail") if isinstance(quality.get("quality_detail"), dict) else {}
    return str(quality.get("document_type") or (detail or {}).get("document_type")
               or quality.get("printed_or_handwritten") or "unknown").strip().lower()


PROGRESS_NOTE = "Progress Note"


def keeps_progress_note(kind: str, own: Optional[dict[str, Any]], previous: Optional[dict[str, Any]],
                        following: Optional[dict[str, Any]]) -> bool:
    """2026-12-13 (user: "Tell LLM not to change visual pages within the progress notes"): a visual page
    whose own, previous or next type is a Progress Note keeps its type -- the LLM's change is refused."""
    return kind == "visual" and any(str((row or {}).get("page_type") or "").strip() == PROGRESS_NOTE
                                    for row in (own, previous, following))


def encounter_types() -> list[str]:
    from modules.continuity import encounter

    return list(encounter.canon()["classes"])


def encounter_of(kind: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The page's Extracted encounter: the encounter model's (``axes.encounter_model``). The LLM's
    answer goes to Final (LLM) only (2026-12-12, user)."""
    from modules.continuity import encounter
    from modules.page_classify import result as page_result

    return encounter.model_answer(page_result.stored(kind))


INVOICE_LEAF = "Administrative > Billing & Invoices"


def invoice_note(page_flags: Optional[list[dict[str, Any]]]) -> str:
    """The prompt's INVOICE CHECK (flag T3, 2026-12-21, user)."""
    found = next((f for f in page_flags or [] if f.get("code") == "T3"), None)
    if found is None:
        return "none"
    said = "the rules typed this page an Invoice" if found.get("invoice_typed") else "this page has invoice wording"
    return (f"{said}: answer {INVOICE_LEAF} only when the page is a bill (charges, line items with prices, amount or "
            "balance due, bill to, invoice number) or a payment receipt (a card slip, a sale amount); otherwise its real leaf (a tracing, a form, an authorization, "
            "payment terms, a clinical page)")


def values(kind: dict[str, Any], *, headers: tuple[str, ...], previous: Optional[dict[str, Any]],
           following: Optional[dict[str, Any]], page_kind: str = "unknown",
           page_flags: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    """The prompt's FACTS for one page."""
    from modules.llm_assist import prompts
    from modules.llm_assist.stage import page_type_candidates, page_type_path

    numbered = page_type_candidates(kind)
    model = encounter_of(kind) or {}
    prev_encounter = encounter_of(previous or {}) if previous else None
    return {
        "page_kind": page_kind,
        "top_leaves_with_probabilities": [{k: c[k] for k in ("n", "path", "score") if k in c} for c in numbered],
        "section_headers": list(headers) or "none",
        "prev_type": page_type_path(previous or {}) if previous else "none (first page)",
        "prev_encounter": (prev_encounter or {}).get("class") or "none",
        "next_type": page_type_path(following or {}) if following else "none (last page)",
        "encounter_type": model.get("class") or "none",
        "encounter_conf": model.get("p") if model.get("p") is not None else "none",
        "leaf_list": "\n" + "\n".join(prompts.page_type_paths()),
        "encounter_types": encounter_types(),
        "invoice_check": invoice_note(page_flags),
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
                           following=following, page_kind=page_kind(quality.get(pid) or {}), page_flags=flagged[pid])
            text = layout.layout_text(page_raws(pid))[0]
            if _image_instead(quality.get(pid) or {}, bool((text or "").strip())):
                return caller.ask(TASK, facts, module=MODULE, images=[("this page", caller.page_image(ctx.chart_name, page["page_name"]))],
                                  chart_id=chart_id, page_id=pid, codes=tuple(f.get("code") for f in flagged[pid]))
            return caller.ask(TASK, facts, module=MODULE, text=text, chart_id=chart_id, page_id=pid,
                              codes=tuple(f.get("code") for f in flagged[pid]))

        # 2026-12-13 (user: "visual page under Progress Note -> don't send to LLM, only for page
        # classification"): a visual page beside a Progress Note is not asked its page type.
        def held(pid: int) -> bool:
            i = at[pid]
            previous = kinds.get(content[i - 1]["id"]) if i > 0 else None
            following = kinds.get(content[i + 1]["id"]) if i + 1 < len(content) else None
            # An invoice check (T3) is always asked (2026-12-21, user).
            if any(f.get("code") == "T3" for f in flagged.get(pid) or []):
                return False
            return keeps_progress_note(page_kind(quality.get(pid) or {}), kinds.get(pid), previous, following)

        visual_held = {pid for pid in flagged if held(pid)}
        answers: dict[int, dict[str, Any]] = {}
        if on and set(flagged) - visual_held:
            from modules.llm_assist.stage import _canon_value

            with ThreadPoolExecutor(max_workers=max(1, int(_canon_value("workers", 2)))) as pool:
                futures = {pid: pool.submit(ask, pid) for pid in flagged if pid not in visual_held}
            answers = {pid: f.result() for pid, f in futures.items()}

        rows, changed, kept = [], 0, {}
        for page in pages:
            kind = kinds.get(page["id"])
            if kind is not None and page["id"] in visual_held:
                from modules.llm_assist.stage import page_type_path

                rows.append(llm_checks.row(STAGE, page, "page_type",
                                           case=" ".join(str(f.get("code")) for f in flagged[page["id"]]), sent=False,
                                           not_sent_why="visual page inside a Progress Note (keeps its type)",
                                           extracted={"path": page_type_path(kind)}))
            elif kind is not None:
                changed += _page_type_answer(page, kind, flagged.get(page["id"]), answers.get(page["id"]), rows, kept)
        llm_answers.record(ctx.chart_name, STAGE, kept)
        with connect() as conn:
            for pid in list(ctx.todo):
                mark_completed(conn, ctx, pid)
        llm_checks.record(ctx.chart_name, STAGE, rows)
        llm_usage.record(ctx.chart_name, MODULE, STAGE, llm_checks.usage_rows(rows, MODULE, STAGE))
        # The one-stage files of runs before the overhaul: no stale rows.
        llm_usage.record(ctx.chart_name, "llm", "llm_assist", [])
        summary = {"flagged": len(flagged), "asked": len(answers), "changed": changed, "llm_on": on}
        logger.info("llm_page_type: %d page(s) with a low-confidence page type, %d asked, %d changed%s",
                    len(flagged), len(answers), changed, "" if on else " (LLM_PAGE_TYPE off)")
        return summary


def _page_type_answer(page: dict[str, Any], kind: dict[str, Any], page_flags: Optional[list[dict[str, Any]]],
                      got: Optional[dict[str, Any]], rows: list[dict[str, Any]], kept: dict[int, dict[str, Any]]) -> int:
    """The page's checked answer into ``kept`` (page_id -> value for llm_answers.json) and a row in
    ``rows``; 1 when the LLM changed the page type."""
    from modules.llm_assist.stage import page_type_path

    pid = page["id"]
    own = {"path": page_type_path(kind), "confidence": cases.number(kind.get("confidence"))}
    if not page_flags:
        return 0
    codes = " ".join(str(f.get("code")) for f in page_flags)
    if got is None:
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
        kept[pid] = {"method": "rejected", "detail": detail}  # sent, not used (2026-12-12, user)
        rows.append(llm_checks.row(STAGE, page, "page_type", case=codes, sent=True, answer=got, extracted=own,
                                   method="rejected", error=detail["error"]))
        return 0
    # 2026-12-21 (user): a page typed Invoice that the LLM files under Billing & Invoices stays Invoice / Invoice Page.
    if kind.get("page_type") == "Invoice" and checked["path"] == INVOICE_LEAF:
        from apps.worker.stages._support import INVOICE_PAGE_SUBTYPE, INVOICE_PAGE_TYPE

        checked.update(page_type=INVOICE_PAGE_TYPE, page_subtype=INVOICE_PAGE_SUBTYPE, agrees=True)
    detail.update(answer={"path": checked["path"]}, agrees=checked["agrees"])
    kept[pid] = {"page_type": checked["page_type"], "page_subtype": checked["page_subtype"],
                 "classification_category": checked["category"], "confidence": checked["confidence"],
                 "encounter": checked.get("encounter"), "detail": detail}
    # 2026-12-21 (user): the invoice check (T3) is answered by its leaf, and may junk the page ("It can make a page junk
    # also!"); only on a T3 page.
    if any(f.get("code") == "T3" for f in page_flags):
        from modules.llm_assist.schemas import JUNK_ANSWERS

        kept[pid]["invoice_check"] = True
        junk = (got.get("json") or {}).get("junk")
        if junk in JUNK_ANSWERS:
            kept[pid]["junk"] = junk
            checked["agrees"] = False
    rows.append(llm_checks.row(STAGE, page, "page_type", case=codes, sent=True, answer=got, extracted=own,
                               kept={"path": checked["path"], "encounter": (checked.get("encounter") or {}).get("class")},
                               method="llm", confidence=checked["confidence"], agrees=checked["agrees"]))
    return 0 if checked["agrees"] else 1
