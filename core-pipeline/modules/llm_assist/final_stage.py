"""Stage ``llm_final`` (2026-12-12, user; overhaul doc stage 8): Final (LLM), the third value layer.

After imaging_final set the Final values, the pages still in doubt go to the LLM: ONE call per page
holding all its questions -- the cart kv_extract's stages held (``staging/llm_flags.csv``: member M*,
DOS D*, provider P*, continuity's split S1) and the final checks:

* signature -- signed on a Non-Codable page; signed mid-way through a Progress Note (not its note end);
  the note end of a Progress Note unsigned; a provider flag of the cart.
* DOS -- the Final DOS differs from the page's Extracted DOS; a DOS flag of the cart; an in-page split.
* member -- a member flag of the cart. The match stays No unless both name and DOB match the member.

Page type is not asked (llm_page_type did; llm_encounter checks the chart after). Duplicates, Blank /
Junk pages and very bad pages (readability Sure No) are never sent -- except a handwritten Sure No page, for member, DOS
and signature only (2027-01-02, user). At most ``final_check.max_pct``
(50) % of the chart's pages, least sure first; a page with a DOS question always goes, outside it. The
page's text, or its image when it is handwritten, mixed, a form, visual or read Low; with the previous
page's Final type, DOS, signature and last lines (context only: no value is taken from it).

2026-12-12 (user: "Extracted do the tables. Final -> imaging_final, Final_LLM -> imaging_final_llm"):
the stage first copies every page's imaging_final row into imaging_final_llm (a page the LLM is not
asked about keeps Final's values), then applies the answers the stages already got (readability from
``quality_detail.readability_llm``; blank / junk and page type from ``staging/llm_answers.json``), and
decides which pages to send from those values. Its own answers are checked as llm_assist's were (a
DOS change needs its proof line on the page; a signer on the page; a name on the page) and written on
the same row, with ``llm_detail`` {field: {method, model, prompt_version, confidence, reason}}.
Confidence min(the Final one + 0.20, the LLM's).
"""
from __future__ import annotations

import logging
import math
import re
from typing import Any, Optional

from apps.worker.stages._support import mark_completed, stage_run
from common import llm_checks, llm_flags, llm_usage
from modules.page_classify.type_specialty import fixed_specialty
from modules.imaging_final.stage import _progress_note_always_codable
from modules.page_classify.arbitration import path_of
from modules.page_classify.taxonomy import CATEGORY
from common.db import (
    connect,
    get_continuity_map,
    get_dos_map,
    get_imaging_final_map,
    get_member_extraction_map,
    get_ocr_texts,
    get_page_classification_map,
    get_provider_signature_map,
    get_quality_map,
    replace_imaging_final_llm,
    set_imaging_final_llm,
)
from modules.llm_assist import cases, layout

logger = logging.getLogger(__name__)

STAGE = "llm_final"
MODULE = "final"
SET_ASIDE = ("blank", "junk", "duplicate")
SURE_NO = ("R1", "R3", "R4", "R5")
DEFAULTS = {"max_pct": 50.0, "prev_last_lines": 3}
FIELDS = ("dos_from", "dos_to", "signature_present", "provider_name", "provider_credentials", "member_name",
          "member_dob", "member_match")


def _quality_detail(row: Any) -> dict[str, Any]:
    found = (row or {}).get("quality_detail")
    if isinstance(found, str):
        import json

        try:
            found = json.loads(found)
        except ValueError:
            found = None
    return found if isinstance(found, dict) else {}


def _encounter_type(types: list[str]) -> Optional[str]:
    """The type most of an encounter's pages have in Final (the first page's on a tie)."""
    if not types:
        return None
    from collections import Counter

    counts = Counter(types)
    return max(dict.fromkeys(types), key=lambda t: counts[t])


def _signed_or_sign_page(row: dict[str, Any], kind: Optional[dict[str, Any]] = None) -> bool:
    """The page carries a provider signature in Final, is a Demographics page, is a Progress Note / Signature page (in Final or as
    classified: 2026-12-14, user, 52744658_48213586 page 6 -- Final made it Physical Exam, the LLM junked the
    signer's page as a fax cover), or an Invoice page (2026-12-14, user: "Invoice page - please dont junk or
    send to LLM")."""
    if row.get("signature_present"):
        return True
    # 2026-12-14 (user: "Blank Junk LLM is making big demographics page as Junk"): patient information
    # (Demographics: face sheet, registration ...) in Final or as classified is never junked.
    if path_of(row.get("page_type"), row.get("page_subtype"))[0] == "Demographics":
        return True
    if kind and path_of(kind.get("page_type"), kind.get("page_subtype"))[0] == "Demographics":
        return True
    if kind:
        sub = str(kind.get("page_subtype") or "").strip().casefold()
        k1, k2 = path_of(kind.get("page_type"), kind.get("page_subtype"))[:2]
        if sub == "signature" or sub.endswith("(signature)") or (k1 == "Progress Note" and str(k2 or "").casefold() == "signature"):
            return True
    l1, l2 = path_of(row.get("page_type"), row.get("page_subtype"))[:2]
    if l1 == "Invoice":
        return True
    return l1 == "Progress Note" and str(l2 or row.get("page_subtype") or "").casefold() == "signature"


def _previous_main(pid: int, order: list[int], finals: dict[int, dict[str, Any]]) -> Optional[int]:
    """The nearest page before ``pid`` (in page order) that Final keeps as Main, or None."""
    if pid not in order:
        return None
    for q in reversed(order[:order.index(pid)]):
        if str((finals.get(q) or {}).get("blank_junk_flag") or "") not in ("blank", "junk", "duplicate"):
            # 2026-12-21 (user: "Invoice pages have no continue logic"): an Invoice page gives nothing on.
            if str((finals.get(q) or {}).get("page_type") or "") == "Invoice":
                return None
            return q if q in finals else None
    return None


def stage_answers(chart_name: str, finals: dict[int, dict[str, Any]], quality: dict[int, Any],
                  kinds: dict[int, dict[str, Any]], dos: dict[int, dict[str, Any]],
                  cont: Optional[dict[int, dict[str, Any]]] = None, order: Optional[list[int]] = None,
                  ) -> dict[int, tuple[dict[str, Any], dict[str, Any]]]:
    """page_id -> (values, detail): the answers the stages' own LLM checks gave (readability, blank /
    junk, page type), as changes to the page's Final row."""
    from common import llm_answers
    from modules.imaging_final.stage import readability_llm

    blank_junk = llm_answers.read(chart_name, "blank_junk")
    page_type = llm_answers.read(chart_name, "llm_page_type")
    # 2026-12-23 (user: "Duplicates: logic and LLM calls"): the duplicate LLM's verdicts change Final (LLM) only.
    duplicates = llm_answers.read(chart_name, "duplicates")
    # 2026-12-13 (user: "the LLM is supposed to maintain the order"; "it can change if the page type of
    # the encounter is not consistent"): a page in a multi-page document whose pages all share one
    # Final type (L1) keeps that type -- the LLM's answer changes only the sub-type under it, and an
    # answer of another type is kept in detail only. A document whose pages disagree takes the answer.
    groups = page_type_groups(finals, cont)
    out: dict[int, tuple[dict[str, Any], dict[str, Any]]] = {}
    for pid, row in finals.items():
        values: dict[str, Any] = {}
        detail: dict[str, Any] = {}
        flag = str(row.get("blank_junk_flag") or "")
        # 2026-12-19 (user): rotation's LLM answer -- Extracted and Final keep the algorithm's turn, Final (LLM)
        # takes the LLM's (the image OCR read already follows it).
        r1 = (_quality_detail(quality.get(pid)).get("rotation") or {}).get("r1") or {}
        from modules.confidence import handwritten_penalised, is_handwritten_page

        # 2027-01-02 (user: handwritten pages "penalize by 10pp"): the rotation and readability LLM's confidences too.
        pen = handwritten_penalised if is_handwritten_page(row) else (lambda v: v)
        # 2026-12-23 (user): a Blank page keeps Final's 0 degrees.
        if isinstance(r1, dict) and r1.get("llm_turn") is not None and flag != "blank":
            llm_turn = float(int(r1["llm_turn"]) % 360)
            confidences = row.get("confidences") if isinstance(row.get("confidences"), dict) else {}
            if llm_turn != float(row.get("orientation_angle") or 0) or confidences.get("orientation") != r1.get("llm_confidence"):
                values.update(orientation_angle=llm_turn, mirrored=False,
                              confidences={**confidences, "orientation": pen(r1.get("llm_confidence")),
                                           "mirrored": pen(r1.get("llm_confidence"))})
            answer = r1.get("answer") if isinstance(r1.get("answer"), dict) else {}
            detail["rotation"] = {"method": "llm", "turn": int(llm_turn), "confidence": r1.get("llm_confidence"),
                                  "agrees": llm_turn == float(row.get("orientation_angle") or 0),
                                  **{k: answer.get(k) for k in ("model", "prompt_version", "reason", "right") if answer.get(k)}}
        elif isinstance(r1, dict) and r1.get("kept") == "algorithm" and r1.get("rejected"):
            # 2027-01-01 (user): an LLM turn the algorithm's confidence or the reading check kept out is shown as such.
            detail["rotation"] = {"method": "rejected", "error": str(r1["rejected"])}
        readable = readability_llm(quality.get(pid) or {})
        raw_readable = _quality_detail(quality.get(pid)).get("readability_llm") or {}
        if not readable and isinstance(raw_readable, dict) and raw_readable.get("method") == "rejected":
            detail["readability"] = {"method": "rejected", "error": raw_readable.get("error")}
        # 2026-12-14 (user): an EKG / Holter graph Final made readable stays readable.
        if readable and flag != "blank" and row.get("readability_rule") != "EKG":
            values.update(is_readable=readable["is_readable"], readability_confidence=pen(readable.get("confidence")),
                          readability_rule="LLM")
            detail["readability"] = {"method": "llm", **readable}
        bj = blank_junk.get(pid)
        # 2026-12-19 (user; LLM design: "readability's blank sets the blank / junk verdict to Blank"): a readability
        # answer that the page is blank, at confidence 0.90 or more, when the blank / junk LLM said nothing.
        if (not bj and isinstance(raw_readable, dict) and raw_readable.get("blank") is True
                and float(raw_readable.get("confidence") or 0) >= 0.90 and flag not in ("blank", "duplicate")):
            bj = {"flag": "blank", "task": "readability_blank", "method": "llm",
                  "confidence": raw_readable.get("confidence"), "reason": raw_readable.get("reason")}
        if bj and bj.get("method") == "rejected":
            detail["blank_junk"] = {"method": "rejected", "task": bj.get("task"), "error": bj.get("error")}
            bj = None
        # 2026-12-13 (user: "Progress Note Signature Page junked ... have some post processing to get it back"): the
        # LLM never junks a page Final keeps signed, or a Progress Note / Signature page -- unless it is a
        # placeholder for a record not in the chart (bj_placeholder), or a page whose body is empty (a banner and a
        # title over nothing, 2026-12-15, user).
        if (bj and str(bj.get("flag") or "") in ("blank", "junk") and flag not in ("blank", "junk", "duplicate")
                and bj.get("task") not in ("bj_placeholder", "bj_card", "bj_contents") and not bj.get("empty_body")
                and _signed_or_sign_page(row, kinds.get(pid))):
            detail["blank_junk"] = {"method": "rejected", "task": bj.get("task"), "flag": bj.get("flag"),
                                    "error": "a signed / Progress Note Signature / Demographics / Invoice page is never junked"}
            bj = None
        if bj and flag != "duplicate" and bj.get("flag") and bj["flag"] != flag:
            new = str(bj["flag"])
            values["blank_junk_flag"] = new
            if new in ("blank", "junk"):
                # 2026-12-13 (user: "in Final LLM should clear others"): as Final's own Blank / Junk pages --
                # no page type, sub-type, DOS, encounter type or specialty, Non-Codable.
                # 2026-12-13 (user: "What's not applicable.. make it others"): the type is Others / Others,
                # as Final's own junk pages.
                values.update(codability="Non-Codable", classification_category=CATEGORY.get("Non-Codable"),
                              page_type="Others", page_subtype="Others", dos_from=None,
                              dos_to=None, encounter_type=None, specialty=None)
            elif flag in ("blank", "junk") and bj.get("task") == "bj_invoice" and bj.get("invoice"):
                # 2026-12-21 (user: "Invoice related also can it be sent to LLM?"): the LLM's invoice is the
                # Invoice page Final's invoice step makes -- Page Type Invoice / Invoice Page, Non-Codable.
                from apps.worker.stages._support import INVOICE_PAGE_SUBTYPE, INVOICE_PAGE_TYPE

                # 2026-12-23 (user: "if invoice is confirmed - then get the invoice date too"): the LLM's invoice date
                # (checked on the page), else the date the DOS stage read off the page.
                date_row = dos.get(pid) or {}
                when = bj.get("invoice_date") or cases.iso(date_row.get("date_of_service_from"))
                values.update(page_type=INVOICE_PAGE_TYPE, page_subtype=INVOICE_PAGE_SUBTYPE, codability="Non-Codable",
                              classification_category=CATEGORY.get("Non-Codable"), dos_from=when,
                              dos_to=bj.get("invoice_date") or cases.iso(date_row.get("date_of_service_to")) or when,
                              encounter_type=None, specialty=None)
                detail["invoice_locked"] = True
            elif flag in ("blank", "junk"):
                previous = _previous_main(pid, order or [], finals)
                if previous is not None:
                    # 2026-12-13 (user: "Please build"; 65240069_55025546 page 10): a page the LLM made
                    # Main again carries its note on -- the previous Main page's Final type, codability,
                    # encounter type, DOS and specialty (its own classification read it as junk).
                    from apps.worker.stages._support import not_invoice

                    prev = finals[previous]
                    prev_type, subtype = not_invoice(prev.get("page_type"), prev.get("page_subtype"))
                    values.update(page_type=prev_type,
                                  page_subtype="Others" if str(subtype or "").casefold() == "signature" else subtype,
                                  codability=prev.get("codability"), encounter_type=prev.get("encounter_type"),
                                  dos_from=prev.get("dos_from"), dos_to=prev.get("dos_to"), specialty=prev.get("specialty"))
                    detail["unjunked_from_page_id"] = previous
                else:
                    kind, date_row = kinds.get(pid) or {}, dos.get(pid) or {}
                    values.update(page_type=kind.get("page_type"), page_subtype=kind.get("page_subtype"),
                                  codability=kind.get("codability"),
                                  dos_from=cases.iso(date_row.get("date_of_service_from")),
                                  dos_to=cases.iso(date_row.get("date_of_service_to")))
            flag = new
        if bj:
            detail["blank_junk"] = {"method": "llm", **bj, "agrees": bj.get("flag") == row.get("blank_junk_flag")}
        dup = duplicates.get(pid)
        if dup:
            original = dup.get("original")
            if (dup.get("method") == "llm" and dup.get("duplicate") and original in finals
                    and str(row.get("blank_junk_flag") or "") != "duplicate"):
                # A page the LLM made a duplicate: Duplicate of N (or Junk, like a Junk original), its original's
                # values copied in llm_final's run (``take_llm_original``).
                new = str(dup.get("flag") or "duplicate")
                values.update(blank_junk_flag=new, duplicate_of_page_id=original, is_duplicate=new == "duplicate")
                if new == "junk":
                    values.update(codability="Non-Codable", classification_category=CATEGORY.get("Non-Codable"),
                                  page_type="Others", page_subtype="Others", dos_from=None, dos_to=None,
                                  encounter_type=None, specialty=None)
                flag = new
            detail["duplicate"] = dict(dup)
        # 2026-12-23 (user: "Dont give permission to overturn later"): an invoice the blank / junk LLM confirmed keeps
        # its type -- the page type LLM's answer is not used.
        if detail.get("invoice_locked"):
            if page_type.get(pid):
                detail["page_type"] = {"method": "rejected", "error": "an invoice the blank / junk LLM confirmed is kept"}
        else:
            changed, entry = page_type_change(pid, row, page_type.get(pid), flag, cont, groups)
            values.update(changed)
            if entry:
                detail["page_type"] = entry
        if values or detail:
            out[pid] = (values, detail)
    return out


def _encounter_families() -> tuple[str, ...]:
    from modules.continuity import encounter

    return tuple(encounter.canon().get("families") or ())


def page_type_groups(finals: dict[int, dict[str, Any]], cont: Optional[dict[int, dict[str, Any]]]) -> tuple[Any, Any, Any]:
    """Each Main document's size and its pages' Final types (L1), as a set and as a list (Additional pages,
    pn_section 'additional', and set-aside pages left out)."""
    doc_size: dict[Any, int] = {}
    doc_types: dict[Any, set[str]] = {}
    doc_types_list: dict[Any, list[str]] = {}
    # 2026-12-13 (user): the encounter is its Main section; Additional pages (after the note's
    # signature, pn_section 'additional') can take their own type. A page not known to be Additional
    # counts as Main (the grouping holds).
    def additional(c: dict[str, Any]) -> bool:
        return str(c.get("pn_section") or "") == "additional"

    for pid_, c in (cont or {}).items():
        if c.get("document_seq") is not None and c.get("segment_kind", "main") == "main" and not additional(c):
            doc_size[c["document_seq"]] = doc_size.get(c["document_seq"], 0) + 1
            other = finals.get(pid_) or {}
            if str(other.get("blank_junk_flag") or "") not in SET_ASIDE and str(other.get("page_type") or "").strip():
                doc_types.setdefault(c["document_seq"], set()).add(str(other["page_type"]).strip())
                doc_types_list.setdefault(c["document_seq"], []).append(str(other["page_type"]).strip())
    return doc_size, doc_types, doc_types_list


TITLE_CHANGE_MIN = 0.90


BILLING_SUBTYPES = ("billing & invoices", "superbill")


def is_billing_page(row: dict[str, Any]) -> bool:
    """An Invoice page, or Administrative > Billing & Invoices / Superbill (2027-01-02)."""
    l1 = str(row.get("page_type") or "").strip().casefold()
    l2 = str(row.get("page_subtype") or "").strip().casefold()
    return l1 == "invoice" or (l1 == "administrative" and l2 in BILLING_SUBTYPES)


def page_type_change(pid: int, row: dict[str, Any], pt: Optional[dict[str, Any]], flag: str,
                     cont: Optional[dict[int, dict[str, Any]]], groups: tuple[Any, Any, Any],
                     ) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    """The page type LLM's answer as a change to the page's row: (values, llm_detail.page_type or None). An answer of
    another type is placed in its encounter; a page whose multi-page document has one type keeps it. Used by Final
    (imaging_final, 2026-12-20) and Final (LLM)."""
    doc_size, doc_types, doc_types_list = groups
    values: dict[str, Any] = {}
    entry: Optional[dict[str, Any]] = None

    def additional(c: dict[str, Any]) -> bool:
        return str(c.get("pn_section") or "") == "additional"

    if pt and pt.get("method") == "rejected":
        entry = {"method": "rejected", "error": (pt.get("detail") or {}).get("error")}
        pt = None
    # 2026-12-21 (user: "It can make a page junk also!"): the invoice check's junk -- as Final's own junk pages.
    if pt and pt.get("junk") and flag not in SET_ASIDE:
        values.update(blank_junk_flag="junk", page_type="Others", page_subtype="Others", codability="Non-Codable",
                      classification_category=CATEGORY.get("Non-Codable"), dos_from=None, dos_to=None,
                      encounter_type=None, specialty=None)
        entry = {"method": "llm", "junk": pt["junk"], **{k: v for k, v in pt.items() if k not in ("detail", "junk")},
                 **(pt.get("detail") or {})}
        return values, entry
    # 2027-01-02 (user: "A Bill or anything ... shouldn't be undone"): an Invoice page, or a billing page (Administrative
    # > Billing & Invoices / Superbill), keeps Final's type -- the page type LLM does not re-type it or place it in its
    # encounter. The invoice check's own answer (invoice_check) still applies.
    if pt and not pt.get("invoice_check") and is_billing_page(row):
        return values, {"method": "rejected", "error": "an Invoice / billing page keeps its type",
                        "to": pt.get("page_type"), "to_subtype": pt.get("page_subtype")}
    seq = ((cont or {}).get(pid) or {}).get("document_seq")
    if additional((cont or {}).get(pid) or {}):
        seq = None  # an Additional page: the LLM's answer as given
    final_l1 = str(row.get("page_type") or "").strip()
    # 2026-12-13 (user: "a medication list or problem list under a progress note also becomes a
    # subtype"): an answer of another type is placed in its encounter as Final places pages
    # (final_placement: Medication Record -> Progress Note > Medication List, Problem List ->
    # Problem List, Lab Report -> Lab and Imaging Results).
    # The invoice check's answer is the page's own (2026-12-21, user): not placed in its encounter, not held to it.
    if pt and pt.get("invoice_check"):
        seq = None
    encounter_l1 = _encounter_type(doc_types_list.get(seq) or [])
    if pt and encounter_l1 and doc_size.get(seq, 0) > 1 and str(pt.get("page_type") or "").strip() != encounter_l1:
        from modules.page_classify.arbitration import _placement

        placed = _placement(encounter_l1, str(pt.get("page_type") or "").strip())
        # Only a real sub-type: an "Others" placement would drop Final's own (header) sub-type.
        if placed and placed != "Others":
            from modules.llm_assist.stage import _CATEGORY
            from modules.page_classify.arbitration import final_tag

            pt = {**pt, "page_type": encounter_l1, "page_subtype": placed, "placed_from": pt.get("page_type"),
                  "classification_category": _CATEGORY.get(final_tag(encounter_l1, placed) or "",
                                                           pt.get("classification_category"))}
    # 2026-12-31 (user, DOS overhaul doc section 5): a later page keeps its encounter's type unless the LLM gives another
    # at 0.90+ naming the page's own title (which: title).
    detail = (pt or {}).get("detail") or {}
    try:
        answer_conf = float(pt.get("confidence") if pt and pt.get("confidence") is not None else detail.get("confidence"))
    except (TypeError, ValueError):
        answer_conf = 0.0
    titled = answer_conf >= TITLE_CHANGE_MIN and str((pt or {}).get("which") or detail.get("which") or "") == "title"
    later = str(((cont or {}).get(pid) or {}).get("position") or "") in ("continue", "last")
    if (pt and flag not in SET_ASIDE and later and seq is not None and encounter_l1 and doc_size.get(seq, 0) > 1
            and str(pt.get("page_type") or "").strip() != encounter_l1 and not titled):
        entry = {"method": "rejected", "error": f"a later page keeps its encounter's type ({encounter_l1})",
                 **{k: v for k, v in pt.items() if k not in ("detail", "method")}}
        pt = None
    if (pt and flag not in SET_ASIDE and final_l1 and doc_size.get(seq, 0) > 1 and not titled
            and doc_types.get(seq) == {final_l1} and str(pt.get("page_type") or "").strip() != final_l1):
        entry = {"method": "rejected", "error": f"keeps its encounter's type ({final_l1})",
                               **{k: v for k, v in pt.items() if k not in ("detail", "method")}}
        pt = None
    # 2027-01-02 (user: "LLM is converting some genuine L2s into Others saying it is continue"): an answer of the
    # page's own L1 with no real L2 (Others / none) keeps Final's L2 -- it confirms the type, it does not clear it.
    if (pt and str(pt.get("page_type") or "").strip() == final_l1
            and str(pt.get("page_subtype") or "").strip() in ("", "Others")
            and str(row.get("page_subtype") or "").strip() not in ("", "Others")):
        pt = {**pt, "page_subtype": row.get("page_subtype"), "kept_subtype": "Final's L2 kept: the answer gave none"}
    if pt and flag not in SET_ASIDE:
        values.update(page_type=pt.get("page_type"), page_subtype=pt.get("page_subtype"))
        # 2026-12-21 (user: "encounter not changing"): a one-page encounter the LLM re-types follows the encounter rule
        # (continuity/encounter.py): only a Progress Note or Discharge Summary carries an encounter type.
        if ((cont or {}).get(pid) or {}).get("position") == "single" and str(pt.get("page_type") or "").strip() \
                not in _encounter_families() and str(pt.get("page_type") or "").strip() != final_l1:
            values["encounter_type"] = None
        if pt.get("classification_category"):
            values["classification_category"] = pt["classification_category"]
        entry = {"method": "llm", **{k: v for k, v in pt.items() if k != "detail"},
                               **(pt.get("detail") or {})}
    return values, entry


def settings() -> dict[str, Any]:
    from modules.llm_assist.stage import _canon_value

    found = _canon_value("final_check", {}) or {}
    return {**DEFAULTS, **{k: v for k, v in found.items() if k in DEFAULTS}}


def _conf(final_row: dict[str, Any], key: str) -> Optional[float]:
    found = final_row.get("confidences")
    if isinstance(found, str):
        import json

        try:
            found = json.loads(found)
        except ValueError:
            found = None
    return cases.number((found or {}).get(key)) if isinstance(found, dict) else None


def non_codable(final_row: dict[str, Any]) -> bool:
    return str(final_row.get("codability") or "").strip().casefold().startswith("non")


def questions(pid: int, final_row: dict[str, Any], cont: dict[int, dict[str, Any]], doc_pages: list[int],
              cart: dict[str, list[dict[str, Any]]], extracted_dos: Optional[dict[str, Any]]) -> dict[str, list[str]]:
    """{block: [flag, ...]} for one page: blocks ``signature``, ``dos``, ``member``."""
    out: dict[str, list[str]] = {}
    row = cont.get(pid) or {}
    signed = bool(final_row.get("signature_present"))
    sig: list[str] = []
    if signed and non_codable(final_row):
        sig.append("signature on a non-codable page")
    if signed and row.get("pn_section") == "note" and not row.get("is_note_end"):
        later = doc_pages[doc_pages.index(pid) + 1:] if pid in doc_pages else []
        if any((cont.get(q) or {}).get("pn_section") == "note" for q in later):
            sig.append("signature mid-note")
    if row.get("is_note_end") and not signed:
        sig.append("last page of the note unsigned")
    for f in cart.get("provider") or ():
        sig.append({"P1": "no signature found", "P4": "no signature found"}.get(str(f.get("code")), "low confidence"))
    if sig:
        out["signature"] = list(dict.fromkeys(sig))
    dos: list[str] = []
    for f in cart.get("dos") or ():
        dos.append({"D4": "a date-of-service label but no date read", "D6": "differs from previous pages",
                    "D7": "two strong dates", "D12": "a Progress Note with no date of service"}.get(str(f.get("code")), "low confidence"))
    own = (cases.iso((extracted_dos or {}).get("date_of_service_from")), cases.iso((extracted_dos or {}).get("date_of_service_to")))
    final = (cases.iso(final_row.get("dos_from")), cases.iso(final_row.get("dos_to")))
    if extracted_dos is not None and (final[0] or own[0]) and (final[0], final[1] or final[0]) != (own[0], own[1] or own[0]):
        dos.append("Final differs from Extracted")
    if cart.get("continuity"):
        dos.append("two encounters on the page")
    if dos:
        out["dos"] = list(dict.fromkeys(dos))
    if cart.get("member"):
        out["member"] = [str(f.get("code")) for f in cart["member"]]
    return out


# Member flags whose pages always go (2026-12-13, user): M2 two or more people, M4 two or more DOBs
# among the direct match and the key / value rows above 0.95.
# 2026-12-30 (user): M5 too -- the name found only by the member search is always checked.
ALWAYS_MEMBER = frozenset({"M2", "M4", "M5"})
MEMBER_FLAG_TEXT = {"M1": "low confidence", "M2": "two different people read as the patient with high scores",
                    "M3": "names that agree only through an initial",
                    "M4": "two different DOBs read as the patient's with high scores",
                    "M5": "the name was found only by the member search"}


def facts(pid: int, page: dict[str, Any], final_row: dict[str, Any], blocks: dict[str, list[str]], *,
          previous: Optional[tuple[dict[str, Any], Optional[str]]], position: str, encounter_first_dos: Optional[str],
          extracted: dict[str, Any], staged_rows: Any) -> dict[str, Any]:
    from modules.llm_assist.stage import candidates

    cfg = settings()
    prev_row, prev_text = previous or ({}, None)
    prev_lines = [ln.strip() for ln in (prev_text or "").splitlines() if ln.strip()][-int(cfg["prev_last_lines"]):]
    final_type = " > ".join(x for x in (final_row.get("page_type"), final_row.get("page_subtype")) if x) or "unknown"
    dos_row = extracted.get("dos") or {}
    sig_row = extracted.get("signature") or {}
    member_row = extracted.get("member") or {}
    out: dict[str, Any] = {
        "prev_type": " > ".join(x for x in (prev_row.get("page_type"), prev_row.get("page_subtype")) if x) or "none",
        "prev_dos": cases.iso(prev_row.get("dos_from")) or "none",
        "prev_signed": bool(prev_row.get("signature_present")) if prev_row else "none",
        "prev_last_lines": prev_lines or "none",
        "final_type": final_type,
        "final_dos": cases.iso(final_row.get("dos_from")) or "none",
        "extracted_dos": cases.iso(dos_row.get("date_of_service_from")) or "none",
        "position": position,
    }
    if "signature" in blocks:
        out.update({
            "extracted_signature": "yes" if sig_row.get("signature_present") else "no",
            "extracted_sig_conf": cases.number(sig_row.get("confidence")),
            "final_signature": "yes" if final_row.get("signature_present") else "no",
            "final_sig_conf": _conf(final_row, "provider"),
            "is_codable": not non_codable(final_row),
            "credentials": [c.get("value") for c in candidates(staged_rows("provider_credentials"), "value") if c.get("value")] or "none",
            "signature_flag": "; ".join(blocks["signature"]),
        })
    if "dos" in blocks:
        out.update({
            "extracted_dos_conf": cases.number(dos_row.get("confidence")),
            "final_dos_conf": _conf(final_row, "dos"),
            "encounter_first_dos": encounter_first_dos or "none",
            "dos_candidates": candidates(staged_rows("dos"), "key", "tier", "sentence", "value", "dos_from", "dos_to") or "none",
            "dos_flag": "; ".join(blocks["dos"]),
        })
    if "member" in blocks:
        out.update({
            # 2026-12-27 (user, member spec): the manifest member's name and DOB (MANIFEST), only to tell the member
            # from another person and pick the manifest form among labelled names; check_member still compares the
            # answer to the manifest (2026-12-15 to 12-27 no manifest was passed). Never logged or staged.
            "manifest_name": " ".join(str(member_row.get("provided_name") or "").split()) or "unknown",
            "manifest_dob": cases.iso(member_row.get("provided_dob")) or "unknown",
            "name_candidates": candidates(staged_rows("name"), "key", "value") or "none",
            # "accepted": the extractor approved it (2026-12-15, user: a DOB at the page's bottom counts then).
            "dob_candidates": candidates(staged_rows("dob"), "key", "value", "accepted") or "none",
            # Why the page was sent, in words (2026-12-13).
            "member_flag": "; ".join(dict.fromkeys(MEMBER_FLAG_TEXT.get(c, "low confidence") for c in blocks["member"])),
        })
    return out


# --- 2026-12-19 (user; LLM design stage 5): member, signature and DOS on the scenario registry ---------------------
# Each page's reasons (``questions`` + the stages' cart codes) become scenarios; one reason per page per metric, the
# metric's budget (``caps.choose``: member / signature 40%, DOS 60%, Always first); one batched call per group
# (member 5, signature 6, DOS 7). The answers keep the old blocks' shape, so ``_apply`` and its checks are unchanged.
METRIC_BLOCK = {"member": "member", "signature": "signature", "dos": "dos"}
GROUPS = {"member": 5, "signature": 6, "dos": 7}
SIG_REASON = {"signature mid-note": "sig.mid_note", "last page of the note unsigned": "sig.note_end_unsigned",
              "no signature found": "sig.credentials_no_sig", "low confidence": "sig.low_conf"}
DOS_REASON = {"two encounters on the page": "dos.split_page", "two strong dates": "dos.two_strong",
              "Final differs from Extracted": "dos.final_vs_extracted", "differs from previous pages": "dos.neighbours",
              "low confidence": "dos.low",
              # 2026-12-29 (user: a Spanish "Nota de Progreso" page with no DOS read): D4 / D12, no date read.
              "a date-of-service label but no date read": "dos.no_date",
              "a Progress Note with no date of service": "dos.no_date"}
MEMBER_CODE = {"M2": "mem.two_people", "M5": "mem.regex_only", "M3": "mem.partial_match", "M4": "mem.two_dobs",
               "M1": "mem.low_name"}
LIST_PAGE_TYPES = ("immunization", "demographic", "problem list", "medication record")
HANDWRITTEN_OVER = 25.0
REPORT_PAGE_TYPES = ("lab", "radiology", "imaging", "ekg", "ecg", "procedure", "triage")
# S5: credentials that are also address / state words (RD = Road, DR = Drive ...); a short token read weakly.
ADDRESS_CREDENTIALS = frozenset({"RD", "DR", "ST", "PA", "MA"})
WEAK_CREDENTIAL_SCORE = 0.50
WEAK_DOS_SCORE = 0.30  # D9: a picked date's score under this
MANY_DATES_SCORE = 0.50  # D8: two or more dates, each under this


def _picked(rows: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The extractor's chosen row: selected, else the first accepted."""
    rows = [r for r in rows or [] if isinstance(r, dict)]
    return next((r for r in rows if r.get("selected")), None) or next((r for r in rows if r.get("accepted")), None)


def _score(row: Optional[dict[str, Any]]) -> Optional[float]:
    return cases.number((row or {}).get("score"))


def weak_credential(final_row: dict[str, Any], credential_rows: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """S5: the signer's credential is an address / state word, or a short token read with low confidence."""
    if not final_row.get("signature_present"):
        return None
    tokens = [t for t in re.split(r"[\s,;/]+", str(final_row.get("provider_credentials") or "")) if t]
    for t in tokens:
        if t.upper().strip(".") in ADDRESS_CREDENTIALS:
            return {"token": t, "token_conf": "unknown"}
    for r in credential_rows or []:
        value = str((r or {}).get("value") or "").strip()
        score = _score(r)
        if (r.get("selected") or r.get("accepted")) and value and len(value.replace(".", "")) <= 2 \
                and score is not None and score < WEAK_CREDENTIAL_SCORE:
            return {"token": value, "token_conf": round(score, 2)}
    return None


def dos_source_reasons(final_row: dict[str, Any], dos_rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """D4 / D5 / D8 / D9 from the extraction stage's DOS rows: {scenario id: its extra FACTS}."""
    from modules.extraction.util.geometry import is_edge_region

    out: dict[str, dict[str, Any]] = {}
    if not final_row.get("dos_from"):
        return out
    rows = [r for r in dos_rows or [] if isinstance(r, dict) and (r.get("value") or r.get("dos_from"))]
    picked = _picked(rows)
    if picked is not None and is_edge_region(str(picked.get("region") or "")):
        # 2026-12-30 (user: "Why is LLM getting confused with DOS here?"): as YYYY-MM-DD like the other FACTS dates --
        # "11/6/2025" beside "2025-11-06" read as a mismatch.
        header = picked.get("value") or picked.get("dos_from")
        out["dos.sticky_header"] = {"header_date": cases.iso(header) or header}
    kind = " ".join(str(final_row.get(k) or "") for k in ("page_type", "page_subtype")).casefold()
    tiers = {str(r.get("tier") or "") for r in rows if r.get("selected") or r.get("accepted")}
    from_, to = cases.iso(final_row.get("dos_from")), cases.iso(final_row.get("dos_to"))
    # D5's "P4 has not already answered the page": pt.discharge_vs_note is not built yet (page type comes last);
    # once it is, a page it answered is left out here.
    if any(t in kind for t in REPORT_PAGE_TYPES) and to and from_ != to and {"admit", "discharge"} & tiers:
        out["dos.report_in_stay"] = {"admit": from_, "discharge": to}
    values = {}
    for r in rows:
        values.setdefault(str(r.get("value") or r.get("dos_from")), []).append(_score(r))
    if len(values) >= 2 and all(all(sc is not None and sc < MANY_DATES_SCORE for sc in v) for v in values.values()):
        out["dos.many_dates"] = {}
    if picked is not None:
        score = _score(picked)
        if str(picked.get("tier") or "") in ("weak", "keyless") or (score is not None and score < WEAK_DOS_SCORE):
            out["dos.weak_source"] = {"key": picked.get("key") or "none", "score": "unknown" if score is None else round(score, 2)}
    return out


READ_FROM_IMAGE_KINDS = ("handwritten", "visual", "uncertain")
DIAGNOSTIC_STUDY = "Lab Report > Diagnostic Study"


def dos_from_image(kind: str, final_row: dict[str, Any]) -> bool:
    """2026-12-20 (user: "For EKG and all - please ensure Date is fetched from the chart ... for visual charts
    shouldn't happen"): a visual / handwritten / uncertain page, or a Diagnostic Study (EKG, echo, ...), takes the
    LLM's DOS read off the page without a date-of-service key beside it (a tracing's date has none)."""
    page_type = str(final_row.get("page_type") or "")
    return kind.strip().lower() in READ_FROM_IMAGE_KINDS or page_type.startswith(DIAGNOSTIC_STUDY)


def _hw_share(final_row: dict[str, Any]) -> Optional[float]:
    return cases.number(final_row.get("handwritten_area_pct"))


ILLEGIBLE = "Illegible"
SURE_NO_HANDWRITTEN_METRICS = frozenset({"member", "dos", "signature"})


def sure_no_handwritten(final_row: dict[str, Any], page_kind: str = "") -> bool:
    """A Sure No page that is handwritten (over 25% handwriting, or kind Handwritten / Visual / Uncertain): it still
    goes to the member, DOS and signature LLM (2027-01-02, user)."""
    hw = _hw_share(final_row)
    return (hw is not None and hw > HANDWRITTEN_OVER) or page_kind.strip().lower() in READ_FROM_IMAGE_KINDS


def scenario_reasons(pid: int, final_row: dict[str, Any], blocks: dict[str, list[str]], *, encounter_first: bool,
                     closes_document: bool, dos_rows: Optional[list[dict[str, Any]]] = None,
                     credential_rows: Optional[list[dict[str, Any]]] = None, page_text: str = "",
                     page_kind: str = "", edge_line_cut: Optional[dict[str, Any]] = None,
                     dos_encounter: Optional[str] = None) -> dict[str, list[str]]:
    """{metric: [scenario id, ...]} for one page: the old reasons mapped, plus the design's new triggers (M4 a missed
    first page, M6 a handwritten page with no name / DOB, S2 a handwritten closing page, D3 a list page with a DOS).
    S7 (a signature on a Non-Codable page) is Skip: never sent."""
    from modules.llm_assist import scenarios as sc

    out: dict[str, list[str]] = {}
    sig = [SIG_REASON[r] for r in blocks.get("signature") or () if r in SIG_REASON]
    hw = _hw_share(final_row)
    # 2026-12-20 (user: "Handwritten page DOS not found -> LLM not sent? ... same with provider and member"): any
    # handwritten page with no provider signature (was only a closing page), no DOS, or no name or no DOB.
    # 2026-12-20 (user: "Handwriten % > 25 or Visual/Handwritten/Uncertain pages"): the page kind counts too.
    handwritten = (hw is not None and hw > HANDWRITTEN_OVER) or page_kind.strip().lower() in READ_FROM_IMAGE_KINDS
    # 2026-12-20 (user: "All handwritten pages goes for verification on member, provider and DOS for sure").
    if handwritten and not non_codable(final_row):
        sig.append("sig.handwritten")
    if closes_document and not non_codable(final_row) and weak_credential(final_row, credential_rows or []):
        sig.append("sig.weak_credential")
    # 2026-12-20 (user: "If you find the word Signature in the page but no electronic signature derived - another
    # case for Provider signature llm"): S8.
    if (not final_row.get("signature_present") and not non_codable(final_row)
            and re.search(r"\bsignature\b", page_text or "", re.IGNORECASE)):
        sig.append("sig.word_no_sig")
    dos = [DOS_REASON[r] for r in blocks.get("dos") or () if r in DOS_REASON]
    dos += list(dos_source_reasons(final_row, dos_rows or []))
    kind = " ".join(str(final_row.get(k) or "") for k in ("page_type", "page_subtype")).casefold()
    if final_row.get("dos_from") and any(t in kind for t in LIST_PAGE_TYPES):
        dos.append("dos.list_page")
    if handwritten:
        dos.append("dos.handwritten")
    # 2026-12-31 (user, DOS overhaul doc section 4): an encounter's first page with no date asks dos.missed_first; a later
    # page of a Notes / Discharge encounter is asked only dos.later_strong (a strong date of its own), never the others.
    if dos_encounter == "missed_first":
        dos.append("dos.missed_first")
    elif dos_encounter in ("later", "later_strong"):
        dos = ["dos.later_strong"] if dos_encounter == "later_strong" else []
    # 2027-01-01 (user: "Lab Report/Radiology Report -> No Date found - Send to LLM"): a lab / diagnostic / pathology
    # page with no Final DOS always asks for its collected / performed / reported date (E8 lets such a page keep its own).
    if not final_row.get("dos_from") and _report_group(final_row):
        dos.append("dos.report_no_date")
    mem = [MEMBER_CODE.get(str(c), "mem.low_name") for c in blocks.get("member") or ()]
    no_name, no_dob = not final_row.get("member_name"), not final_row.get("member_dob")
    if encounter_first and (no_name or no_dob):
        mem.append("mem.missed_first")
    # 2026-12-20 (user: "handwritten page - member should also be called"): every handwritten page, found or not.
    if handwritten:
        mem.append("mem.scan_name")
    # 2026-12-30 (user: "for this force member LLM"): a line cut by the top or bottom edge (edge_cut.line_cut_top_bottom),
    # where a header / footer name is often misread. Side cuts make the page Not readable instead (E1).
    if (edge_line_cut or {}).get("cut"):
        mem.append("mem.edge_cut")
    # 2026-12-31 (user: "for pages which have printed keywords at the bottom and only 1 member - send to llm without
    # budget cap and confirm"): a print stamp in the header / footer often names another patient, which the key /
    # value model may not score; with only one person among the contenders (no mem.two_people), the LLM confirms.
    if "mem.two_people" not in mem and print_stamp_at_edge(page_text):
        mem.append("mem.print_stamp")
    for metric, found in (("signature", sig), ("dos", dos), ("member", mem)):
        found = [f for f in dict.fromkeys(found) if sc.sendable(sc.scenario(f))]
        if found:
            out[metric] = found
    return out


REPORT_DOS_GROUPS = ("lab", "diagnostic", "pathology")


def _report_group(final_row: dict[str, Any]) -> bool:
    """The Final page type falls in a DOS report group (dos_canon page_kinds: lab / diagnostic / pathology)."""
    try:
        from modules.imaging_final.final_dos import group_of_row

        return group_of_row(final_row) in REPORT_DOS_GROUPS
    except Exception:  # noqa: BLE001 - no canon: not asked
        return False


PRINT_STAMP_EDGE_LINES = 5
# Member scenarios that read the page image, not its text.
IMAGE_MEMBER_SCENARIOS = ("mem.scan_name", "mem.edge_cut", "mem.print_stamp")
PRINT_STAMP = re.compile(r"(?i)\bp\s?r[il1]n?t(?:ed)?\s*(?:at|on|by|date|time|:)|\bprinted\b[^\n]{0,40}?\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}")


def print_stamp_at_edge(page_text: str) -> bool:
    """A print stamp ('Printed at 1/2/2025', 'Printed by', 'Print Date:') in the page's first or last
    ``PRINT_STAMP_EDGE_LINES`` non-empty lines (its header / footer)."""
    lines = [ln for ln in (page_text or "").splitlines() if ln.strip()]
    edge = lines[:PRINT_STAMP_EDGE_LINES] + lines[-PRINT_STAMP_EDGE_LINES:]
    return any(PRINT_STAMP.search(ln) for ln in edge)


LINES_AROUND = 15


def encounter_dos_flags(finals: dict[int, dict[str, Any]], cont: dict[int, dict[str, Any]], documents: list[list[int]],
                        staged: Any, by_id: dict[int, dict[str, Any]], texts: dict[int, str],
                        ) -> tuple[dict[int, str], dict[int, dict[str, Any]]]:
    """2026-12-31 (user, DOS overhaul doc section 4): per page of a Notes / Discharge encounter (E1-E8), "missed_first"
    (the first page has no date), "later_strong" (a later page with a strong body date of its own, E5) or "later" (any
    other later page: asked no DOS question); and the facts those two questions read (encounter first page's type / DOS /
    key / line, page n of m, the previous page's last 15 lines, the next page's first lines)."""
    from modules.imaging_final.final_dos import (DIAGNOSTIC_STUDY, RULE_ENCOUNTER_GROUPS, encounter_first_only,
                                                 group_of_row, later_strong_date)
    from modules.page_classify.arbitration import path_of as type_path

    def rows_of(pid: int) -> list[dict[str, Any]]:
        sp = staged.page(by_id[pid]["page_name"]) if staged is not None and pid in by_id else None
        return list(sp.rows("dos")) if sp is not None else []

    def lines(pid: Optional[int], last: bool) -> str:
        got = [ln for ln in (texts.get(pid) or "").splitlines() if ln.strip()] if pid is not None else []
        got = got[-LINES_AROUND:] if last else got[:LINES_AROUND]
        return "\n".join(got) or "none"

    flags: dict[int, str] = {}
    facts_of: dict[int, dict[str, Any]] = {}
    first_only = encounter_first_only()
    for doc in documents:
        pages = [pid for pid in doc if pid in finals and str(finals[pid].get("blank_junk_flag") or "") not in SET_ASIDE]
        if not pages or group_of_row(finals[pages[0]]) not in RULE_ENCOUNTER_GROUPS:
            continue
        first = finals[pages[0]]
        first_rows = [r for r in rows_of(pages[0]) if isinstance(r, dict) and r.get("accepted")]
        picked = next((r for r in first_rows if cases.iso(r.get("dos_from") or r.get("value")) == cases.iso(first.get("dos_from"))), None)
        common = {"first_type": " > ".join(x for x in (first.get("page_type"), first.get("page_subtype")) if x) or "none",
                  "first_dos": cases.iso(first.get("dos_from")) or "none",
                  "first_key": (picked or {}).get("key") or "none",
                  "first_line": str((picked or {}).get("sentence") or "none")[:160]}
        for i, pid in enumerate(pages):
            row = finals[pid]
            around = {"position": f"page {i + 1} of {len(pages)}",
                      "prev_lines": lines(pages[i - 1] if i else None, True),
                      "next_lines": lines(pages[i + 1] if i + 1 < len(pages) else None, False)}
            if i == 0:
                if not row.get("dos_from"):
                    flags[pid] = "missed_first"
                    facts_of[pid] = {**common, **around}
                continue
            # 2027-01-01 (user: "undo for now"): later pages are gated to dos.later_strong only with encounter_first_only.
            if not first_only:
                continue
            exempt = (str((cont.get(pid) or {}).get("pn_section") or "") == "additional"
                      or str(row.get("page_type") or "") == "Invoice"
                      or str(type_path(row.get("page_type"), row.get("page_subtype"))[1] or "").startswith(DIAGNOSTIC_STUDY))
            if exempt:
                continue
            strong = later_strong_date(rows_of(pid), first.get("dos_from"))
            flags[pid] = "later_strong" if strong else "later"
            if strong:
                facts_of[pid] = {**common, **around, "strong_date": strong["iso"], "strong_key": strong.get("key") or "none",
                                 "strong_line": strong.get("line") or "none"}
    return flags, facts_of


def scenario_facts(sid: str, base: dict[str, Any], final_row: dict[str, Any], *, next_row: Optional[dict[str, Any]],
                   missing: str, extra: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """The scenario template's FACTS from ``facts()`` (the old blocks' values), under the template's names. Values
    the stages do not measure read "unknown" (``caller.fill``). The manifest member only in the member prompts'
    MANIFEST (2026-12-27, user)."""
    first_key = next((c.get("key") for c in base.get("dos_candidates") or [] if isinstance(c, dict) and c.get("key")), None)
    out = {**base, "page_type": base.get("final_type"), "hw_share": _hw_share(final_row) if _hw_share(final_row) is not None else "unknown",
           "contenders": base.get("name_candidates", "none"), "names_read": base.get("name_candidates", "none"),
           "name_conf": _conf(final_row, "member_name") if _conf(final_row, "member_name") is not None else _conf(final_row, "member"), "missing": missing,
           "candidates": base.get("dos_candidates", "none"), "candidates_with_keys_and_y": base.get("dos_candidates", "none"),
           "key": first_key or "none", "next_type": " > ".join(x for x in ((next_row or {}).get("page_type"),
                                                                           (next_row or {}).get("page_subtype")) if x) or "none",
           "next_dos": cases.iso((next_row or {}).get("dos_from")) or "none",
           "extracted_conf": base.get("extracted_dos_conf")}
    out["final_conf"] = base.get("final_sig_conf") if sid.startswith("sig.") else base.get("final_dos_conf")
    out.update(extra or {})
    return out


def ask_scenarios(chart_id: int, chart_name: str, chosen: dict[str, list[Any]], items_of: Any) -> dict[int, dict[str, Any]]:
    """Each metric's chosen pages in their call group; {page_id: {"json": {block: answer}, "errors": {block: why},
    "model", "prompt_version": {block: version}, "scenarios": {block: sid}}} -- the old blocks' shape."""
    from modules.llm_assist import batch

    out: dict[int, dict[str, Any]] = {}
    for metric, picked in chosen.items():
        items = [it for it in (items_of(metric, c) for c in picked) if it is not None]
        if not items:
            continue
        found = batch.ask_items(GROUPS[metric], items, chart_id=chart_id, chart_name=chart_name)
        block = METRIC_BLOCK[metric]
        for item in items:
            got = (found.get(item.page_id) or {}).get(item.asked[0]) or {"error": "no answer"}
            page = out.setdefault(item.page_id, {"json": {}, "errors": {}, "prompt_version": {}, "scenarios": {}})
            page["scenarios"][block] = item.asked[0]
            page["prompt_version"][block] = got.get("version")
            page["model"] = got.get("model") or page.get("model")
            if got.get("tokens"):
                page.setdefault("tokens", {})[block] = got["tokens"]
            if "error" in got or not isinstance(got.get("json"), dict):
                page["errors"][block] = str(got.get("error") or "no answer")
            else:
                page["json"][block] = stamp_joined(got["json"], item.asked[1:], found.get(item.page_id) or {})
    return out


def stamp_joined(answer: dict[str, Any], others: Any, answers: dict[str, Any]) -> dict[str, Any]:
    """2027-01-02 (user: a footer patient "should come even from footer"): a page asked several member questions
    uses the first one's answer; the print-stamp question's stamp_name, asked in the same call, joins it (it was
    dropped, so a footer patient counted on some pages and not on others)."""
    if answer.get("stamp_name") or "mem.print_stamp" not in (others or []):
        return answer
    stamp = ((answers.get("mem.print_stamp") or {}).get("json") or {}).get("stamp_name")
    return {**answer, "stamp_name": stamp} if stamp else answer


def check_dos(found: Any, final_row: dict[str, Any], page_text: str, numbered: list[dict[str, Any]], *,
              read_from_image: bool = False) -> dict[str, Any]:
    """{method, from, to, confidence, reason}: method llm (a date), not_found, or rejected (Final stands)."""
    from modules import confidence as conf
    from modules.llm_assist.stage import dos_answer

    if not isinstance(found, dict):
        return {"method": "rejected", "reason": "no dos answer"}
    adapted = {**found, "dos_from": None if found.get("not_found") else found.get("dos_from")}
    own_from, own_to = cases.iso(final_row.get("dos_from")), cases.iso(final_row.get("dos_to"))
    got = dos_answer(adapted, own_from, own_to, _conf(final_row, "dos"), numbered, page_text,
                     read_from_image=read_from_image)
    reason = str(found.get("reason") or "")[:300]
    if got is None or "refused" in got or "no_proof" in got:
        return {"method": "rejected", "reason": (got or {}).get("refused") or (got or {}).get("no_proof") or "not a date on the page"}
    confidence = conf.after_llm(_conf(final_row, "dos"), found.get("confidence"))
    if got.get("not_found") and own_from is not None and str(final_row.get("page_type") or "").strip() == "Invoice":
        # 2026-12-23 (user: "Invoice page invoice date should be kept by llm"): an Invoice page's own date (the
        # invoice date) is its DOS; the LLM's Not Found does not take it away.
        return {"method": "rejected", "reason": "an Invoice page keeps its invoice date"}
    if got.get("not_found"):
        # 2026-12-20 (user: "member case not tagged no agree disagree"): Not Found agrees when Final has no date.
        return {"method": "not_found", "from": None, "to": None, "confidence": confidence,
                "wrong_because": got.get("wrong_because"), "agrees": own_from is None, "reason": reason}
    return {"method": "llm", "from": got["from"], "to": got["to"], "confidence": confidence,
            "agrees": got["agrees"], "reason": reason}


def check_signature(found: Any, final_row: dict[str, Any], page_text: str) -> dict[str, Any]:
    from modules import confidence as conf
    from modules.llm_assist.stage import provider_answer

    if not isinstance(found, dict) or str(found.get("signed") or "").lower() not in ("yes", "no"):
        return {"method": "rejected", "reason": "no signature answer"}
    adapted = {**found, "signed": str(found["signed"]).lower() == "yes", "position": "end"}
    got = provider_answer(adapted, page_text, bool(final_row.get("signature_present")), final_row.get("provider_name"),
                          _conf(final_row, "provider"))
    if got is None:
        return {"method": "rejected", "reason": "the signature is not on this page"}
    signed = bool(got["signed"]) and not non_codable(final_row)
    return {"method": "llm" if signed == bool(got["signed"]) else "non_codable", "signed": signed,
            "name": got.get("name") if signed else None, "credentials": got.get("credentials") if signed else None,
            "confidence": conf.after_llm(_conf(final_row, "provider"), found.get("confidence")),
            "agrees": signed == bool(final_row.get("signature_present")), "reason": str(found.get("reason") or "")[:300]}


def _name_words(name: str) -> int:
    """How many words a name has, initials ("A", "B.") not counted."""
    return sum(1 for w in cases.clean_name(name).replace(",", " ").split() if len(w.strip(".")) > 1)


def printed_dob_kept(llm_dob: Any, final_dob: Any, page_text: str, res: dict[str, Any]) -> Any:
    """The LLM's DOB; when it gave none, Final's DOB if the page prints it (2026-12-30, user)."""
    kept = cases.iso(final_dob)
    if not llm_dob and kept and cases.date_on_page(kept, page_text):
        res["dob_kept"] = "Final's DOB, printed on the page (the LLM gave none)"
        return kept
    return llm_dob


def check_member(found: Any, final_row: dict[str, Any], member_row: dict[str, Any], page_text: str, *,
                 read_from_image: bool = False, second_name: bool = False, regex_only: bool = False,
                 print_stamp: bool = False) -> dict[str, Any]:
    """The member match: Yes only when the LLM says so AND a patient name on the page is the member's,
    the page's DOB (when it shows one) is the member's, and no second patient name / DOB is given
    (two -> No). Names that sound the same are one
    person, kept as the spelling closest to the member's (2026-12-13, user)."""
    from modules import confidence as conf
    from modules.member.engine import distinct_people, names_conflict

    if not isinstance(found, dict):
        return {"method": "rejected", "reason": "no member answer"}
    # 2026-12-13 (user): the name's words only (no numbers / IDs), widened to the whole name printed
    # on its line ("King" -> "King Robert B").
    # 2026-12-15 (user: "remove the redundant info"): names / dobs are plain strings; the old {"value", "line"}
    # objects are still read.
    def _text(item: Any) -> str:
        return str((item.get("value") if isinstance(item, dict) else item) or "")

    raw = [_text(n) for n in found.get("names") or [] if isinstance(n, (dict, str))]
    # 2027-01-02 (user: "Sometimes inconsistent LLM"; pages with a 'Printed at' footer name answered with and without
    # it): on a print-stamp page the LLM always gives the stamp's name (stamp_name); it counts as a name on the page,
    # as the prompt's rule 4 says, whether or not the LLM also listed it.
    stamp = " ".join(str(found.get("stamp_name") or "").split()) if print_stamp else ""
    if stamp and not any(cases.clean_name(stamp).casefold() == cases.clean_name(r).casefold() for r in raw):
        raw.append(stamp)
    # 2026-12-30 (user: "If Member Name is found by Regex search but not by KV - Ask LLM if it is not guaranter or
    # random name. If yes - remove"): on an M5 page (mem.regex_only) a role other than patient drops the member's name
    # -- every form of it -- from the answer; another patient the LLM names stays.
    role = str(found.get("found_role") or "").strip().lower()
    not_patient = regex_only and role and role != "patient"
    if not_patient:
        manifest = str(member_row.get("provided_name") or "")
        raw = [n for n in raw if not manifest or names_conflict(cases.clean_name(n), manifest)]
    names = [cases.clean_name(n) for n in raw]
    # 2026-12-14 (user; 52750469_47615993 page 2: "Anderson Stephen" twice -> two people): a name that is already
    # the member's is kept as the LLM gave it; only another name is widened to its whole printed run.
    provided = str(member_row.get("provided_name") or "")
    # 2026-12-14: the member's name is widened too ("King" -> "King Robert B") unless the widened run is no
    # longer the member's ("Deceased Anderson Stephen Result type").
    def widened(n: str) -> str:
        wide = cases.full_name_on_page(n, page_text)
        return n if provided and not names_conflict(n, provided) and names_conflict(wide, provided) else wide

    # 2026-12-20 (user: "Member changes/suggestions not reflecting"; page 8, handwritten "Wilson Clark", DOB "Jul. 14 -
    # 47"): on a page the OCR cannot read (handwritten, mixed, scanned for a name) the LLM reads the image, so its
    # name and DOB are not required to be in the OCR text.
    # 2026-12-29 (user: "Carla D Morgan is removed ... shows not found"): the OCR may lose part of a printed name
    # ("Morgan, D"). A name whose surname-length word (3+ letters) is on the page, given with a DOB that is printed on
    # the page, is kept as the LLM read it.
    dob_printed = any(cases.date_on_page(cases.iso(_text(d)), page_text)
                      for d in found.get("dobs") or [] if isinstance(d, (dict, str)))

    def anchored(n: str) -> bool:
        page_words = set(re.findall(r"[a-z]+", (page_text or "").casefold()))
        return dob_printed and any(len(w) >= 3 and w in page_words for w in re.findall(r"[a-z]+", n.casefold()))

    names = [n if (read_from_image or anchored(n)) and not cases.name_on_page(n, page_text) else widened(n)
             for n in names if n and (read_from_image or cases.name_on_page(n, page_text) or anchored(n))]
    names = list(dict.fromkeys(names))
    dobs = {cases.iso(_text(d)) for d in found.get("dobs") or [] if isinstance(d, (dict, str))}
    dobs.discard(None)
    # 2026-12-15 (user; 65247466_55368226 page 7: "Picking up DOB not in text"): a DOB counts only when printed.
    dobs = {d for d in dobs if read_from_image or cases.date_on_page(d, page_text)}
    member_name, member_dob = member_row.get("provided_name") or "", cases.iso(member_row.get("provided_dob"))
    # 2026-12-14 (user; 52745170_48221115 page 9: "Legal name is not needed"): a name printed as the patient's
    # legal name / AKA / preferred / maiden / former name is the same patient, never another one.
    member_name = member_row.get("provided_name") or ""
    names = [n for n in names if not (cases.alias_name(n, page_text) and member_name and names_conflict(n, member_name))]
    # 2026-12-27 (user, member spec): labelled forms of one person are one patient, the manifest's form kept -- also
    # when the label carries the member's form ("Mary Roe (Legal name: Jane Smith)": Mary Roe is the same patient).
    member_forms = [n for n in names if member_name and not names_conflict(n, member_name)]
    names = [n for n in names if not (member_name and names_conflict(n, member_name)
                                      and any(cases.labels_as(n, m, page_text) for m in member_forms))]
    # A placeholder ("Another Patient", "Unknown") names nobody (2026-12-14, user: "always extract the name").
    from modules.member.stage import is_person_name

    names = [n for n in names if is_person_name(n)]
    # 2026-12-14 (user: "It should be taking only when full names are present"): "Tracy" alone names nobody.
    from modules.member.stage import is_full_name

    names = [n for n in names if is_full_name(n)]
    names = distinct_people(names, member_name)
    # 2026-12-13 (user: "I just need LLM to extract member.. doesn't matter DOB or ID"): the match is
    # the name's alone -- one patient, the member's name. The DOB is kept as a value (the member's when
    # the page prints it, else the first printed) but never decides the match.
    # 2027-01-02 (user: "This one not legible so making it No"; "atleast the algo can say whether it looks like the
    # name in manifest or not"): on a handwritten page (mem.scan_name) the LLM also says whether the patient's name looks
    # like the manifest's. yes: the member (a name it read only in part, "?" letters, is that same name); unreadable: a
    # name read only in part names nobody (Not Found, not No); no: No, even when it could not spell the other name.
    looks = str(found.get("looks_like_member") or "").strip().lower()
    looks_no = False
    if read_from_image and member_name and looks in ("yes", "unreadable", "no"):
        partial = {cases.clean_name(r).casefold() for r in raw if "?" in r}
        names = [n for n in names if n.casefold() not in partial]
        if looks == "yes" and not any(not names_conflict(n, member_name) for n in names):
            names = distinct_people([member_name, *names], member_name)
        looks_no = looks == "no" and not names  # no readable name left: Illegible (No)
    two_people = len(names) > 1
    # 2026-12-27 (user, member spec): an answer without a names list (an older mem.two_dobs answer) keeps Final's name.
    if "names" not in found and final_row.get("member_name"):
        names = [str(final_row["member_name"])]
        two_people = False
    name_ok = bool(member_name) and any(not names_conflict(n, member_name) for n in names)
    # 2026-12-14 (user: "If it gives another patient without name - dont accept"): No needs another named patient;
    # the LLM's bare matches_member false with the member's name alone is the member.
    # 2026-12-27 (user, member spec): two or more different DOBs left (one date written two ways is one) -> No.
    two_dobs = len(dobs) > 1
    match = name_ok and not two_people and not two_dobs and not looks_no
    name = next((n for n in names if member_name and not names_conflict(n, member_name)), names[0] if names else None)
    # 2026-12-14 (user: "if the member name given is similar to the manifest - convert to the manifest name and
    # show"): the member's own name is shown as the manifest has it (was Final's spelling, 2026-12-13).
    # 2026-12-20 (user: "If LLM gives Wilson Clark and manifest has Sandra Wilson Clark - Still show Wilson Clark ...
    # minor changes can be made to match names which are close. Dont add surnames"): the manifest's spelling only when
    # both names have as many words, initials aside (a spelling or order fix); a shorter or longer name stays as the LLM
    # read it.
    if (name and member_name and not names_conflict(name, member_name)
            and _name_words(name) == _name_words(member_name)):
        name = member_name
    # The other people, as the LLM read them (shown beside the member's name as No).
    others = [n for n in names if not member_name or names_conflict(n, member_name)]
    # 2026-12-14 (user; 52750469_47615993 page 7): first name first ("Hart, Stephen G" -> "Stephen G Hart").
    commas = {cases.clean_name(r): r for r in raw if "," in r}
    others = [cases.first_last(commas.get(n, n), page_text) for n in others]
    dob = member_dob if member_dob and member_dob in dobs else (sorted(dobs)[0] if dobs else None)
    # Every DOB, the manifest's first (2026-12-27): member_dob holds the first; dob_list all (shown when two or more).
    dob_list = ([dob] if dob else []) + sorted(d for d in dobs if d != dob)
    # 2027-01-02 (user: "for inelgile also if it looks like not the name basis what is visible should return like
    # Illegble (No) for both name and DOB"): a handwritten name the LLM could not read that is not the member's.
    illegible = looks_no
    if illegible:
        name = ILLEGIBLE
    return {"method": "llm", "match": match, "name": name, "dob": dob, "names": len(names) or int(looks_no),
            "looks_like_member": looks or None, "illegible_name": illegible or None,
            "illegible_dob": (illegible and not dob) or None, "dobs": len(dobs),
            "dob_list": dob_list, "two_dobs": two_dobs,
            # 2027-01-02 (user: "llm screweup"): an other name that is the same person as the one kept (another
            # spelling or order of it) is not listed as someone else.
            "two_people": two_people, "other_names": [n for n in others if n != name and (not name or names_conflict(n, name))],
            "confidence": _member_confidence(final_row, found.get("confidence"), second_name or two_people,
                                             print_stamp=print_stamp),
            "removed_role": role if not_patient else None,
            "reason": "two patient names" if two_people else "two patient DOBs" if two_dobs
            else (f"the member's name is printed as {role}, not the patient: removed" if not_patient else "")
            or str(found.get("reason") or "")[:300]}



NOT_SENT_FACTOR = 0.80
NOT_SENT_MAX = 0.80
_BLOCK_CONFIDENCE = {"member": ("member_name", "member"), "dos": ("dos",), "signature": ("provider",)}


def _not_sent_confidence(final_row: dict[str, Any], block: str) -> Optional[float]:
    """Final's confidence for the block x NOT_SENT_FACTOR, at most NOT_SENT_MAX (None when Final has none)."""
    for key in _BLOCK_CONFIDENCE.get(block, ()):
        base = _conf(final_row, key)
        if base is not None:
            return round(min(NOT_SENT_MAX, base * NOT_SENT_FACTOR), 4)
    return None


# 2027-01-02 (user: "can these pages be made a bit lower on confidence?"): a page whose header / footer print stamp
# names the patient differently from its patient label (mem.print_stamp) -- the LLM's member answer reads at most
# Medium, so the page stays in review.
PRINT_STAMP_MEMBER_CAP = 0.75
# 2027-01-02: the member / DOS / signature answer on a page read as not readable -- at most this (Low: stays in review).
UNREADABLE_LLM_CAP = 0.45


# 2027-01-02 (user: "LLM returned with 30% confidence. my final was not found and confidence stayed 90%"): the
# confidence of a member / DOS answer the LLM gave is Final (LLM)'s confidence for those fields (confidences), Not Found
# too -- member_llm marks the member's (a Not Found member field otherwise reads 90%).
_ANSWER_CONFIDENCE_KEYS = {"member": ("member_name", "member_dob", "member_llm"), "dos": ("dos",)}


# 2027-01-02 (user: "LLM confidence - have like guardrails"): the member answer's confidence, on top of the 0.90 ceiling
# (confidence.after_llm) -- only one of name / DOB given: at most MEMBER_PARTIAL_CAP (as review-ui caps Final's);
# an answer that differs from Final's (match, name or DOB): at most MEMBER_DISAGREE_CAP.
MEMBER_PARTIAL_CAP = 0.79
MEMBER_DISAGREE_CAP = 0.75


def answered_confidences(detail: dict[str, Any], values: Optional[dict[str, Any]] = None) -> dict[str, float]:
    out: dict[str, float] = {}
    for block, keys in _ANSWER_CONFIDENCE_KEYS.items():
        d = detail.get(block)
        if isinstance(d, dict) and d.get("method") == "llm" and isinstance(d.get("confidence"), (int, float)):
            value = float(d["confidence"])
            if block == "member":
                shown = values or {}
                if bool(shown.get("member_name")) != bool(shown.get("member_dob")):
                    value = min(value, MEMBER_PARTIAL_CAP)
                if d.get("agrees") is False:
                    value = min(value, MEMBER_DISAGREE_CAP)
            out.update({k: round(value, 4) for k in keys})
    return out


def _confidences_of(row: dict[str, Any]) -> dict[str, Any]:
    found = row.get("confidences")
    if isinstance(found, str):
        import json

        try:
            found = json.loads(found)
        except ValueError:
            found = {}
    return dict(found) if isinstance(found, dict) else {}


def _member_confidence(final_row: dict[str, Any], llm: Any, second_name: bool, *, print_stamp: bool = False) -> float:
    """The member name's confidence after the LLM: Final's name confidence + at most 0.25, the LLM's, 0.90 -- the
    lowest (``after_llm``). 2026-12-25 (user: "highest's minus 10 even if it is selected after LLM"): on a page with a
    second name it never rises over Final's (the highest of the names less 10 points). Final keeps it as
    confidences.member_name (the old "member" key was never written, so the LLM's member confidence was capped at 0.25)."""
    from modules import confidence as conf

    base = _conf(final_row, "member_name")
    base = _conf(final_row, "member") if base is None else base
    after = conf.after_llm(base, llm)
    out = min(after, base) if second_name and base is not None else after
    return min(out, PRINT_STAMP_MEMBER_CAP) if print_stamp else out


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    from modules.extraction import staging as extraction_staging
    from modules.llm_assist.page_type_stage import _image_instead, page_kind
    from modules.llm_assist.stage import _canon_value, status

    with stage_run(chart_id, STAGE, force=force) as ctx:
        with connect() as conn:
            replace_imaging_final_llm(conn, chart_id)
            finals = get_imaging_final_map(conn, chart_id)
            cont = get_continuity_map(conn, chart_id)
            dos = get_dos_map(conn, chart_id)
            members = get_member_extraction_map(conn, chart_id)
            signatures = get_provider_signature_map(conn, chart_id)
            quality = get_quality_map(conn, chart_id)
            kinds = get_page_classification_map(conn, chart_id)
            raws = {e: get_ocr_texts(conn, chart_id, e) for e in layout.ENGINES}
        # The stages' own LLM answers first: Final (LLM) starts from Final with them applied, and the
        # pages sent below are chosen on those values.
        order = [p["id"] for p in sorted(ctx.pages, key=lambda p: (int(p.get("page_number") or 0), p["id"]))]
        from_stages = stage_answers(ctx.chart_name, finals, quality, kinds, dos, cont, order)
        finals = {pid: {**row, **(from_stages.get(pid) or ({}, {}))[0]} for pid, row in finals.items()}
        staged = extraction_staging.read(ctx.chart_name)
        pages = sorted(ctx.pages, key=lambda p: (int(p.get("page_number") or 0), p["id"]))
        by_id = {p["id"]: p for p in pages}
        texts = {p["id"]: layout.layout_text({e: raws[e].get(p["id"]) for e in layout.ENGINES})[0] for p in pages}
        documents: dict[Any, list[int]] = {}
        for p in pages:
            seq = (cont.get(p["id"]) or {}).get("document_seq")
            if seq is not None and (cont.get(p["id"]) or {}).get("segment_kind", "main") == "main":
                documents.setdefault(seq, []).append(p["id"])
        doc_of = {pid: doc for doc in documents.values() for pid in doc}
        cart = llm_flags.read(ctx.chart_name)
        # 2027-01-02 (user: "let very bad handwritten pages still go to the member, DOS and signature LLM"): a Sure No
        # page the OCR cannot read because it is handwritten still goes, for those three only -- the LLM reads the
        # image, not the OCR, and handwriting is what drives the engines' match under 20%.
        sure_no = {pid for pid, row in finals.items()
                   if row.get("is_readable") is False and row.get("readability_rule") in SURE_NO}
        handwritten_sure_no = {pid for pid in sure_no if pid in by_id and sure_no_handwritten(
            finals[pid], page_kind(quality.get(pid) or {}))}
        sendable = {pid for pid, row in finals.items()
                    if pid in by_id and str(row.get("blank_junk_flag") or "") not in SET_ASIDE
                    and (pid not in sure_no or pid in handwritten_sure_no)}
        asked = {pid: q for pid in sendable
                 if (q := questions(pid, finals[pid], cont, doc_of.get(pid) or [pid], cart.get(pid) or {}, dos.get(pid)))
                 or True}
        # 2026-12-19 (user; LLM design stage 5): the reasons as scenarios, one per page per metric, each metric's
        # budget (caps), one batched call per group. ``asked`` keeps the old blocks for _apply / llm_detail.
        from modules.llm_assist import caps

        spanish = {p["id"]: float(p["spanish_share"]) for p in ctx.pages if p.get("spanish_share") is not None}

        # 2026-12-30: a line cut at the top / bottom edge of each page sent (numbers only, no text).
        from common.config import page_image_path as _image_of
        from modules.ocr.edge_cut import line_cut_top_bottom_page

        edge_cuts = {pid: line_cut_top_bottom_page(azure_raw=raws["azuredocintel"].get(pid),
                                                   docling_raw=raws["docling"].get(pid),
                                                   image_path=_image_of(ctx.chart_name, by_id[pid]["page_name"]))
                     for pid in sendable}
        dos_flags, dos_facts = encounter_dos_flags(finals, cont, list(documents.values()), staged, by_id, texts)
        reasons: dict[int, dict[str, list[str]]] = {}
        for pid in sendable:
            doc = doc_of.get(pid) or [pid]
            sp = staged.page(by_id[pid]["page_name"]) if staged is not None else None
            found = scenario_reasons(pid, finals[pid], asked.get(pid) or {}, encounter_first=doc[0] == pid,
                                     closes_document=doc[-1] == pid or bool((cont.get(pid) or {}).get("is_note_end")),
                                     dos_rows=list(sp.rows("dos")) if sp is not None else [],
                                     credential_rows=list(sp.rows("provider_credentials")) if sp is not None else [],
                                     page_text=texts.get(pid) or "",
                                     page_kind=page_kind(quality.get(pid) or {}),
                                     edge_line_cut=edge_cuts.get(pid), dos_encounter=dos_flags.get(pid))
            if pid in handwritten_sure_no:
                found = {m: r for m, r in found.items() if m in SURE_NO_HANDWRITTEN_METRICS}
            # 2026-12-23 (user: "Dont give permission to overturn later"): an Invoice page with its invoice date is not
            # asked for a DOS.
            if found and str(finals[pid].get("page_type") or "").strip() == "Invoice" and finals[pid].get("dos_from"):
                found = {m: r for m, r in found.items() if m != "dos"}
            if found:
                reasons[pid] = found
        chosen: dict[str, list[Any]] = {}
        over: list[int] = []
        held_why: dict[int, str] = {}
        key = {"signature": "provider", "dos": "dos", "member": "member"}
        for metric in GROUPS:
            cands = [caps.Candidate(pid, sid, _conf(finals[pid], key[metric]))
                     for pid, r in reasons.items() for sid in r.get(metric) or ()]
            if not cands:
                continue
            # 2026-12-19 (user; LLM design "Spanish pages: budget 100%"): page_list.spanish_share over 0.80 always goes.
            sent, held = caps.choose(metric, cands, eligible=len(sendable), spanish=spanish)
            chosen[metric] = sent
            for c, why in held:
                over.append(c.page_id)
                held_why[c.page_id] = why
        asked = {pid: {METRIC_BLOCK[m]: list(r[m]) for m in r} for pid, r in reasons.items()}
        on = bool(status("member")["ready"] or status("dos")["ready"] or status("provider")["ready"])
        switch = {"member": "member", "dos": "dos", "signature": "provider"}

        def staged_rows(page: dict[str, Any]):
            sp = staged.page(page["page_name"]) if staged is not None else None
            return lambda field: list(sp.rows(field)) if sp is not None else []

        def previous_of(pid: int) -> Optional[tuple[dict[str, Any], Optional[str]]]:
            i = next((k for k, p in enumerate(pages) if p["id"] == pid), 0)
            for p in reversed(pages[:i]):
                row = finals.get(p["id"]) or {}
                if str(row.get("blank_junk_flag") or "") not in SET_ASIDE:
                    return row, texts.get(p["id"])
            return None

        def next_of(pid: int) -> Optional[dict[str, Any]]:
            i = next((k for k, p in enumerate(pages) if p["id"] == pid), 0)
            return pages[i + 1] if i + 1 < len(pages) else None

        def position(pid: int) -> tuple[str, Optional[str]]:
            doc = doc_of.get(pid)
            if not doc:
                return "not in a document", None
            section = {"note": "Main", "additional": "Additional"}.get(str((cont.get(pid) or {}).get("pn_section") or ""), "Main")
            first = cases.iso((finals.get(doc[0]) or {}).get("dos_from"))
            return f"page {doc.index(pid) + 1} of {len(doc)}, {section}", first

        def item_of(metric: str, cand: Any) -> Any:
            from common.config import page_image_path
            from modules.llm_assist import batch

            pid, sid = cand.page_id, cand.scenario
            page, final_row = by_id[pid], finals[pid]
            where, first_dos = position(pid)
            extracted = {"dos": dos.get(pid), "signature": signatures.get(pid), "member": members.get(pid)}
            base = facts(pid, page, final_row, {"member": [], "signature": [], "dos": []}, previous=previous_of(pid),
                         position=where, encounter_first_dos=first_dos, extracted=extracted, staged_rows=staged_rows(page))
            missing = " and ".join(x for x, gone in (("name", not final_row.get("member_name")),
                                                     ("DOB", not final_row.get("member_dob"))) if gone) or "none"
            nxt = next_of(pid)
            rows_of = staged_rows(page)
            extra = (dos_source_reasons(final_row, rows_of("dos")).get(sid) if sid.startswith("dos.")
                     else {**(weak_credential(final_row, rows_of("provider_credentials")) or {}),
                           "signer": final_row.get("provider_name") or "none"} if sid == "sig.weak_credential"
                     else {"edge": (edge_cuts.get(pid) or {}).get("edge") or "top or bottom"} if sid == "mem.edge_cut" else None)
            if sid in ("dos.missed_first", "dos.later_strong"):
                extra = {**(extra or {}), **(dos_facts.get(pid) or {})}
            values = scenario_facts(sid, base, final_row, next_row=finals.get(nxt["id"]) if nxt else None,
                                    missing=missing, extra=extra)
            image = page_image_path(ctx.chart_name, page["page_name"])
            images = {"this": image} if image is not None and image.is_file() else {}
            if sid == "sig.mid_note" and nxt is not None:
                after = page_image_path(ctx.chart_name, nxt["page_name"])
                if after is not None and after.is_file():
                    images["next"] = after
            text = texts.get(pid)
            as_image = metric != "dos" or sid == "dos.handwritten" or _image_instead(quality.get(pid) or final_row, bool((text or "").strip()))
            if as_image and "this" not in images:
                return None
            return batch.Item(page_id=pid, asked=[sid], facts={sid: values}, text=None if as_image else text,
                              images=images if as_image or sid == "sig.mid_note" else {}, as_image=as_image,
                              page_name=page["page_name"])

        answers: dict[int, dict[str, Any]] = {}
        if on and chosen:
            live = {m: c for m, c in chosen.items() if status(switch[m])["ready"]}
            answers = ask_scenarios(chart_id, ctx.chart_name, live, item_of)
        sent_blocks = {pid: set((a.get("scenarios") or {}).keys()) for pid, a in answers.items()}

        check_rows: list[dict[str, Any]] = []
        changed = 0
        pending: dict[int, tuple[dict[str, Any], dict[str, Any]]] = {}
        for p in pages:
            pid = p["id"]
            if pid not in finals:
                continue
            blocks = asked.get(pid) or {}
            sent_b = {b: v for b, v in blocks.items() if b in sent_blocks.get(pid, set())}
            unsent = {b: v for b, v in blocks.items() if b not in sent_b}
            values, detail = _apply(pid, p, finals[pid], sent_b, answers.get(pid) if sent_b else None,
                                    texts.get(pid) or "", members.get(pid) or {}, staged_rows(p), check_rows, not_sent=None,
                                    image_page=dos_from_image(page_kind(quality.get(pid) or {}), finals[pid]))
            if unsent:
                _v, held_detail = _apply(pid, p, finals[pid], unsent, None, texts.get(pid) or "", members.get(pid) or {},
                                         staged_rows(p), check_rows,
                                         not_sent=held_why.get(pid) or ("not chosen" if on else "LLM off or not configured"))
                detail.update(held_detail)
            changed += int(any(d.get("method") in ("llm", "not_found", "non_codable") and d.get("agrees") is False
                               for d in detail.values() if isinstance(d, dict)))
            own_values, own_detail = from_stages.get(pid) or ({}, {})
            merged = {**own_values, **values}
            answered = answered_confidences(detail, {**finals[pid], **merged})
            # 2027-01-02 (user: handwritten pages "penalize by 10pp"): the LLM's answers too (Final's are already).
            from modules.confidence import handwritten_penalised, is_handwritten_page

            if is_handwritten_page(finals[pid]):
                answered = {k: handwritten_penalised(v) for k, v in answered.items()}
            if answered:
                base = merged.get("confidences") if isinstance(merged.get("confidences"), dict) else _confidences_of(finals[pid])
                merged["confidences"] = {**base, **answered}
            # 2026-12-13 (user: "Also on LLM winning"): a type the LLM gave with a fixed specialty takes it
            # (Optical Biometry -> Ophthalmology), so Final (LLM) never keeps a carried-over one.
            if "page_type" in merged or "page_subtype" in merged:
                fixed = fixed_specialty(merged.get("page_subtype"), merged.get("page_type"))
                if fixed:
                    merged["specialty"] = fixed
            # 2026-12-13 (user): a Progress Note page is Codable in Final (LLM) too (imaging_final
            # _progress_note_always_codable), also when the LLM gave the type or carried it onto an un-junked page.
            view = {**finals[pid], **merged}
            if (_progress_note_always_codable() and str(view.get("blank_junk_flag") or "") not in SET_ASIDE
                    and path_of(view.get("page_type"), view.get("page_subtype"))[0] == "Progress Note"
                    and view.get("codability") != "Codable"):
                merged.update(codability="Codable", classification_category=CATEGORY.get("Codable"))
            pending[pid] = (merged, {**own_detail, **detail})
        take_llm_original(pending, finals)
        with connect() as conn:
            for p in pages:
                pid = p["id"]
                if pid not in pending:
                    continue
                merged, full_detail = pending[pid]
                if merged or full_detail:
                    set_imaging_final_llm(conn, chart_id=chart_id, page_id=pid,
                                          values={**merged, "llm_detail": full_detail or None})
                if pid in ctx.todo:
                    mark_completed(conn, ctx, pid)
        llm_checks.record(ctx.chart_name, STAGE, check_rows)
        llm_usage.record(ctx.chart_name, MODULE, STAGE, llm_checks.usage_rows(check_rows, MODULE, STAGE))
        summary = {"pages_with_questions": len(asked), "sent": len(answers), "over_limit": len(set(over)),
                   "changed": changed, "llm_on": on,
                   "scenarios": {m: len(c) for m, c in chosen.items()}}
        logger.info("llm_final chart=%s %s", ctx.chart_name, summary)
        return summary


def take_llm_original(pending: dict[int, tuple[dict[str, Any], dict[str, Any]]],
                      finals: dict[int, dict[str, Any]]) -> None:
    """2026-12-23 (user: "a page that is a duplicate only in Final (LLM) joins its original's encounter and takes its
    values only in Final (LLM)"): each page the duplicate LLM made a duplicate takes its original's Final (LLM)
    content values (imaging_final.COPIED_FROM_REFERENCE), as Final's duplicates take Final's."""
    from modules.imaging_final.stage import COPIED_FROM_REFERENCE

    for pid, (merged, detail) in pending.items():
        dup = detail.get("duplicate") if isinstance(detail.get("duplicate"), dict) else {}
        if not (dup.get("method") == "llm" and dup.get("duplicate") and merged.get("blank_junk_flag") == "duplicate"):
            continue
        original = dup.get("original")
        if original not in finals:
            continue
        source = {**finals[original], **(pending.get(original) or ({}, {}))[0]}
        merged.update({key: source.get(key) for key in COPIED_FROM_REFERENCE if key in source})
        merged.update(page_type_source="duplicate" if source.get("page_type") else None,
                      dos_source="duplicate" if source.get("dos_from") else None,
                      duplicate_of_page_id=original, is_duplicate=True, blank_junk_flag="duplicate")
        confidences = source.get("confidences") if isinstance(source.get("confidences"), dict) else {}
        merged["confidences"] = {**confidences, "duplicate": dup.get("confidence")}


def _apply(pid: int, page: dict[str, Any], final_row: dict[str, Any], blocks: dict[str, list[str]],
           got: Optional[dict[str, Any]], page_text: str, member_row: dict[str, Any], staged_rows: Any,
           check_rows: list[dict[str, Any]], *, not_sent: Optional[str],
           image_page: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """The page's Final (LLM) values and detail; a row per question in ``check_rows`` with the LLM's whole answer for that question (2026-12-12, user: no
    output reduced -- names, DOBs and signers included, as the member and DOS rows carry them)."""
    from modules.llm_assist.stage import candidates

    values: dict[str, Any] = {}
    detail: dict[str, Any] = {}
    if not blocks:
        return values, detail
    case = " ".join(f"{b}: {', '.join(v)}" for b, v in blocks.items())
    if got is None:
        for b in blocks:
            detail[b] = {"method": "not_sent", "why": not_sent, "flags": blocks[b]}
            # 2026-12-31 (user: "mem edge cut not sent to llm neither confidence reduced"): a question flagged but not
            # sent (budget, LLM off) keeps Final's value at a lower confidence -- the doubt that raised it stands.
            held_conf = _not_sent_confidence(final_row, b)
            if held_conf is not None:
                detail[b]["confidence"] = held_conf
            check_rows.append(llm_checks.row(STAGE, page, b, case=case, sent=False, not_sent_why=not_sent or ""))
        # 2026-12-15 (user: "For failure it should be Final's"): a page not sent keeps Final's member values (the
        # contenders fallback of 2026-12-13 is gone).
        return values, detail
    whole = got.get("json") if isinstance(got.get("json"), dict) else {}
    errors = got.get("errors") if isinstance(got.get("errors"), dict) else {}
    versions = got.get("prompt_version") if isinstance(got.get("prompt_version"), dict) else None
    for b in blocks:
        stamp = {"model": got.get("model"),
                 "prompt_version": versions.get(b) if versions is not None else got.get("prompt_version"),
                 **({"scenario": got["scenarios"][b]} if b in (got.get("scenarios") or {}) else {})}
        if b in errors:
            got = {**got, "error": errors[b]}
        part = whole.get(b) if "error" not in got else None
        if b == "dos":
            numbered = candidates(staged_rows("dos"), "key", "tier", "sentence", "value", "dos_from", "dos_to")
            res = check_dos(part, final_row, page_text, numbered,
                            read_from_image=image_page or "dos.handwritten" in (blocks.get(b) or []))
            # 2026-12-31 (user, DOS overhaul doc section 5): a later page keeps a date only when the LLM says a new visit
            # starts on it (E3 rerun); else it stays Not Found.
            if (got.get("scenarios") or {}).get(b) == "dos.later_strong" and res["method"] == "llm" \
                    and not (isinstance(part, dict) and part.get("new_visit") is True):
                res = {"method": "not_found", "from": None, "to": None, "confidence": res.get("confidence"),
                       "agrees": final_row.get("dos_from") is None, "reason": "no new visit on a later page (E3)"}
            if isinstance(part, dict) and isinstance(part.get("new_visit"), bool):
                res["new_visit"] = part["new_visit"]
            if res["method"] in ("llm", "not_found"):
                values["dos_from"], values["dos_to"] = res.get("from"), res.get("to")
            kept = {"method": res["method"], "from": res.get("from"), "to": res.get("to")}
            extracted = {"final_from": cases.iso(final_row.get("dos_from")), "final_to": cases.iso(final_row.get("dos_to"))}
        elif b == "signature":
            res = check_signature(part, final_row, page_text)
            if isinstance(part, dict) and isinstance(part.get("note_ends_here"), bool):
                # S3 sig.mid_note (2026-12-19, user: "signature only"): stored and flagged, no regrouping.
                res["note_ends_here"] = part["note_ends_here"]
            if res["method"] in ("llm", "non_codable"):
                values.update(signature_present=res["signed"], provider_name=res.get("name"),
                              provider_credentials=res.get("credentials"))
            kept = {"method": res["method"], "signed": res.get("signed"), "name": res.get("name"),
                    "credentials": res.get("credentials")}
            extracted = {"final_signed": bool(final_row.get("signature_present")),
                         "final_provider": final_row.get("provider_name")}
        else:
            hw = _hw_share(final_row)
            res = check_member(part, final_row, member_row, page_text,
                               read_from_image=(hw is not None and hw > 10.0)
                               or any(s in (blocks.get(b) or []) for s in IMAGE_MEMBER_SCENARIOS)
                               or (got.get("scenarios") or {}).get(b) in IMAGE_MEMBER_SCENARIOS,
                               second_name=any(str(c) in ("M2", "mem.two_people") for c in blocks.get(b) or [])
                               or (got.get("scenarios") or {}).get(b) == "mem.two_people",
                               regex_only=any(str(c) in ("M5", "mem.regex_only") for c in blocks.get(b) or [])
                               or (got.get("scenarios") or {}).get(b) == "mem.regex_only",
                               print_stamp="mem.print_stamp" in (blocks.get(b) or [])
                               or (got.get("scenarios") or {}).get(b) == "mem.print_stamp")
            # 2026-12-15 (user: "For failure it should be Final's"): a failed or rejected answer keeps Final's values.
            if res["method"] == "llm":
                # 2026-12-15 (user: "If list is empty it is Not Found no?"): what the LLM gave stands -- no patient
                # name is a Not Found name and match, no DOB a Not Found DOB; Final's are never carried over.
                values["member_match"] = res["match"] if res.get("names") else None
                values["member_name"] = res.get("name") or None
                values["member_dob"] = res.get("dob") or None
                # 2026-12-30 (user: "It was extracted by algo but undone by llm"): no DOB from the LLM
                # does not erase Final's DOB when the page prints it -- a name question (M7) is often answered without
                # the DOB. A DOB the LLM gave still wins.
                if not res.get("removed_role"):  # a removed (non-patient) name takes its DOB with it
                    values["member_dob"] = printed_dob_kept(values["member_dob"], final_row.get("member_dob"), page_text, res)
                # 2026-12-20 (user: "member case not tagged no agree disagree"): agrees when the match, name and DOB
                # are Final's own.
                from modules.member.engine import names_conflict

                same_name = not names_conflict(str(values["member_name"] or ""), str(final_row.get("member_name") or "")) \
                    if values["member_name"] and final_row.get("member_name") else not values["member_name"] and not final_row.get("member_name")
                res["agrees"] = bool(values["member_match"] == final_row.get("member_match") and same_name
                                     and values["member_dob"] == cases.iso(final_row.get("member_dob")))
            kept = {"method": res["method"], "match": res.get("match"), "names": res.get("names"), "dobs": res.get("dobs")}
            # 2026-12-20 (user: "why is extracted for member showing manifest?"): what the page itself gave (was the
            # manifest's provided_name / provided_dob).
            extracted = {"member_name": member_row.get("extracted_name") or "Not Found",
                         "member_dob": cases.iso(member_row.get("extracted_dob")) or "Not Found"}
        # 2027-01-02 (user: "why should final confidence be 90 in this case"): on a page read as not readable (a
        # handwritten Sure No page still asked for member, DOS and signature) the LLM's answer reads at most Low.
        if final_row.get("is_readable") is False and res.get("confidence") is not None:
            res["confidence"] = min(float(res["confidence"]), UNREADABLE_LLM_CAP)
        detail[b] = {**res, **stamp, "flags": blocks[b]}
        answer = {**got, "json": part if isinstance(part, dict) else None,
                  "tokens": (got.get("tokens") or {}).get(b) if isinstance(got.get("tokens"), dict) else None}
        check_rows.append(llm_checks.row(STAGE, page, b, case=case, sent=True, answer=answer,
                                         extracted=extracted, kept=kept, method=res["method"],
                                         confidence=res.get("confidence"), agrees=res.get("agrees"),
                                         error=got.get("error") or (res.get("reason") if res["method"] == "rejected" else None)))
    return values, detail
