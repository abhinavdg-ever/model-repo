"""Stage ``llm_encounter`` (2026-12-12, user; overhaul doc stage 9, last): encounter consistency.

One small text-only call per chart, after llm_final: every page in order, grouped by encounter (its
number, Final type L1 > L2, all its recognised section headers in page order, DOS, Main or Additional,
whether llm_final changed it) -- no page text, no images, duplicates and Blank / Junk pages left out.
A chart over ``encounter_check.max_pages`` (300) pages is split into parts at encounter boundaries.

The LLM returns only the pages whose type breaks their encounter, each with its new type and a reason.
A change is kept only when the new type is a leaf of the taxonomy and stays in the page's own family
or its encounter's (never an unrelated family). Kept changes go to ``imaging_final_llm.page_type``
/ ``page_subtype`` (``llm_detail.encounter_page_type``); the confidence is unchanged. It reads Final (LLM)
as llm_final left it (2026-12-12, user).

2026-12-19 (user; LLM design stage 5): asked as scenario ``chart.type_consistency`` (call group 8; its prompt version
and strict answer from resources/canon/llm_scenarios.json); a kept change also sets the page's Final (LLM)
codability from the new type (the taxonomy's tag), Progress Note pages staying Codable.
"""
from __future__ import annotations

import logging
from collections import Counter
from typing import Any

from apps.worker.stages._support import mark_completed, stage_run
from common import llm_checks, llm_usage
from common.db import connect, get_continuity_map, get_imaging_final_llm_map, get_quality_map, set_imaging_final_llm
from modules.llm_assist import cases

logger = logging.getLogger(__name__)

STAGE = "llm_encounter"
MODULE = "encounter"
SCENARIO = "chart.type_consistency"
SET_ASIDE = ("blank", "junk", "duplicate")
DEFAULTS = {"max_pages": 300}


def settings() -> dict[str, Any]:
    from modules.llm_assist.stage import _canon_value

    found = _canon_value("encounter_check", {}) or {}
    return {**DEFAULTS, **{k: v for k, v in found.items() if k in DEFAULTS}}


def path_of(row: dict[str, Any]) -> str:
    """The Final type as the taxonomy path (L1 > L2)."""
    l1, l2 = str(row.get("page_type") or "").strip(), str(row.get("page_subtype") or "").strip()
    return f"{l1} > {l2}" if l1 and l2 and l2 != "Others" else l1 or "unknown"


def family(path: str) -> str:
    return path.split(" > ")[0].strip().split(" (")[0]


def changed_by_final(row: dict[str, Any]) -> bool:
    detail = row.get("llm_detail")
    if isinstance(detail, str):
        import json

        try:
            detail = json.loads(detail)
        except ValueError:
            detail = None
    return isinstance(detail, dict) and any(
        isinstance(d, dict) and d.get("method") in ("llm", "not_found", "non_codable") and d.get("agrees") is False
        for k, d in detail.items() if k not in ("page_type", "encounter_page_type"))


def parts(encounters: list[list[int]], max_pages: int) -> list[list[list[int]]]:
    """Encounters packed in order into parts of at most ``max_pages`` pages (an encounter is never split;
    a longer one is a part of its own)."""
    out: list[list[list[int]]] = []
    size = 0
    for enc in encounters:
        if out and size + len(enc) <= max_pages:
            out[-1].append(enc)
            size += len(enc)
        else:
            out.append([enc])
            size = len(enc)
    return out


def page_list(part: list[list[int]], finals: dict[int, dict[str, Any]], cont: dict[int, dict[str, Any]],
              headers: dict[int, list[str]], numbers: dict[int, Any], visual: frozenset = frozenset()) -> str:
    lines = []
    for k, enc in enumerate(part, start=1):
        first = finals.get(enc[0]) or {}
        lines.append(f"Encounter {cont.get(enc[0], {}).get('document_seq') or k} "
                     f"({first.get('encounter_type') or 'unknown'}, {path_of(first)}):")
        for pid in enc:
            row = finals.get(pid) or {}
            section = {"note": "Main", "additional": "Additional"}.get(str((cont.get(pid) or {}).get("pn_section") or ""), "Main")
            heads = ", ".join(headers.get(pid) or []) or "none"
            shown = f"{path_of(row)} (visual)" if pid in visual else path_of(row)
            # 2026-12-16 (user: "progress note extracted dont change - go to LLM"): Final kept the page's own Progress
            # Note against its encounter's type; the LLM decides.
            if str(row.get("continuation_rule") or "") == "progress_note_kept":
                shown += " (Progress Note kept by Final against its encounter: decide)"
            lines.append(f"{numbers.get(pid)} | {shown} | {heads} | {cases.iso(row.get('dos_from')) or 'none'} | "
                         f"{section} | {'yes' if changed_by_final(row) else 'no'}")
    return "\n".join(lines)


def check(changes: Any, part_pages: dict[Any, int], finals: dict[int, dict[str, Any]],
          encounter_family: dict[int, str], visual: frozenset = frozenset()) -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]]]:
    """({page_id: {to, from, reason}} kept, [refused {page, why}])."""
    from modules.llm_assist import prompts

    valid = {p.casefold(): p for p in prompts.page_type_paths()}
    kept: dict[int, dict[str, Any]] = {}
    refused: list[dict[str, Any]] = []
    for c in changes if isinstance(changes, list) else []:
        if not isinstance(c, dict):
            continue
        pid = part_pages.get(c.get("page")) or part_pages.get(str(c.get("page")))
        to = valid.get(" ".join(str(c.get("to") or "").split()).casefold())
        if pid is None:
            refused.append({"page": c.get("page"), "why": "not a page of the list"})
            continue
        if to is None:
            refused.append({"page": c.get("page"), "why": "not a leaf of the taxonomy"})
            continue
        from modules.llm_assist.stage import page_type_names

        own = path_of(finals[pid])
        # 2026-12-13 (user): a visual page inside a Progress Note encounter is never changed.
        if pid in visual and encounter_family.get(pid) == "Progress Note":
            refused.append({"page": c.get("page"), "why": "a visual page inside a Progress Note", "to": to,
                            "reason": str(c.get("reason") or "")[:300]})
            continue
        if pid in encounter_family and family(to) not in (family(own), encounter_family.get(pid)):
            refused.append({"page": c.get("page"), "why": "an unrelated family", "to": to,
                            "reason": str(c.get("reason") or "")[:300]})
            continue
        new_l1, new_l2 = page_type_names(to)
        # 2027-01-02 (user: "LLM is converting some genuine L2s into Others saying it is continue"): the page's own L1
        # with no L2 confirms the page; it never clears Final's L2.
        if (new_l1 == finals[pid].get("page_type") and (new_l2 or "Others") == "Others"
                and (finals[pid].get("page_subtype") or "Others") != "Others"):
            refused.append({"page": c.get("page"), "why": "same type with no L2: Final's L2 kept", "to": to,
                            "reason": str(c.get("reason") or "")[:300]})
            continue
        if (new_l1, new_l2) != (finals[pid].get("page_type"), finals[pid].get("page_subtype") or "Others"):
            kept[pid] = {"to": to, "from": own, "reason": str(c.get("reason") or "")[:300]}
    return kept, refused


def ask(chart_id: int, listing: str) -> dict[str, Any]:
    """One chart.type_consistency call on a part's page list: {"json", "model", "prompt_version"} or {"error"}."""
    from modules.llm_assist import scenarios as sc
    from modules.llm_assist.stage import call

    messages = [{"role": "system", "content": sc.system_prompt(SCENARIO)},
                {"role": "user", "content": "PAGES (page | Final type | headers | DOS | Main or Additional | changed):\n"
                                            + listing}]
    got = call(messages, chart_id, 1, schema=sc.answer_model(SCENARIO))
    version = sc.version(SCENARIO)
    try:
        from modules.blank_junk.llm_judge import record_usage

        record_usage(chart_id, str(got.get("model") or ""), {}, page_id=None, modules=("chart",), cases=(SCENARIO,),
                     tokens=got.get("tokens") or {}, outcome="failed" if got.get("failed") else "ok")
    except Exception:  # noqa: BLE001 - usage is monitoring; never lose the answer over it
        logger.warning("llm_encounter chart=%s: usage not recorded", chart_id)
    if got.get("failed") or "error" in got:
        return {"error": str(got.get("error") or "failed"), "model": got.get("model"), "prompt_version": version}
    raw = got.get("raw_json") if isinstance(got.get("raw_json"), dict) else got.get("json")
    found, problem = sc.check_item(SCENARIO, raw)
    if problem is not None:
        return {"error": problem, "model": got.get("model"), "prompt_version": version}
    return {"json": found, "model": got.get("model"), "prompt_version": version, "tokens": got.get("tokens")}


def codability_of(l1: str, l2: str) -> dict[str, Any]:
    """Final (LLM) codability for a changed type (the taxonomy's tag; a Progress Note page is always Codable)."""
    from modules.imaging_final.stage import _progress_note_always_codable
    from modules.page_classify.arbitration import CODABILITY_OF, _CATEGORY_OF_TAG, final_tag
    from modules.page_classify.taxonomy import CATEGORY

    if l1 == "Progress Note" and _progress_note_always_codable():
        label = "Codable"
    else:
        tag = final_tag(l1, l2)
        if tag is None or tag not in _CATEGORY_OF_TAG:
            return {}
        label = CODABILITY_OF[_CATEGORY_OF_TAG[tag]]
    return {"codability": label, "classification_category": CATEGORY.get(label)}


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    from modules.continuity.layout import load_pages, section_headers
    from modules.imaging_final.pn_subtype import recognised
    from modules.llm_assist.stage import page_type_names, status

    with stage_run(chart_id, STAGE, force=force) as ctx:
        with connect() as conn:
            finals = get_imaging_final_llm_map(conn, chart_id)
            cont = get_continuity_map(conn, chart_id)
            quality = get_quality_map(conn, chart_id)
        pages = sorted(ctx.pages, key=lambda p: (int(p.get("page_number") or 0), p["id"]))
        numbers = {p["id"]: p.get("page_number") for p in pages}
        final2, final1 = load_pages(ctx.chart_name, "final2"), load_pages(ctx.chart_name, "final1")
        headers = {p["id"]: [h["matched_canonical"] for h in recognised(section_headers(final2.get(p["page_name"]) or final1.get(p["page_name"])))]
                   for p in pages}
        encounters: dict[Any, list[int]] = {}
        for p in pages:
            row, c = finals.get(p["id"]) or {}, cont.get(p["id"]) or {}
            if str(row.get("blank_junk_flag") or "") in SET_ASIDE or c.get("document_seq") is None:
                continue
            if c.get("segment_kind", "main") != "main":
                continue
            # 2026-12-23 (user: "Dont give permission to overturn later"): an Invoice page is never re-typed here.
            # 2027-01-02 (user): nor a billing page (Administrative > Billing & Invoices / Superbill).
            from modules.llm_assist.final_stage import is_billing_page

            if is_billing_page(row):
                continue
            encounters.setdefault(c["document_seq"], []).append(p["id"])
        ordered = list(encounters.values())
        encounter_family = {}
        for enc in ordered:
            # 2026-12-13 (user): the encounter's type is its Main section's; an Additional page (after
            # the signature) may take any type.
            main = [pid for pid in enc if str((cont.get(pid) or {}).get("pn_section") or "") != "additional"] or enc
            top = Counter(family(path_of(finals[pid])) for pid in main).most_common(1)[0][0]
            encounter_family.update({pid: top for pid in main})
        from modules.llm_assist.page_type_stage import page_kind

        visual = frozenset(p["id"] for p in pages if page_kind(quality.get(p["id"]) or {}) == "visual")
        on = bool(status("page_type")["ready"])
        kept: dict[int, dict[str, Any]] = {}
        # 2026-12-29 (user: "encounter not called stored?"): every page the check looked at keeps its verdict in
        # llm_detail.encounter_page_type -- "checked" (its type fits its encounter) or "rejected" (a change refused) --
        # not only the pages it changed, so the Debug tab shows the call.
        looked: dict[int, dict[str, Any]] = {}
        check_rows: list[dict[str, Any]] = []
        calls = 0
        for part in parts(ordered, int(settings()["max_pages"])) if on and ordered else []:
            part_pages = {numbers[pid]: pid for enc in part for pid in enc}
            got = ask(chart_id, page_list(part, finals, cont, headers, numbers, visual))
            calls += 1
            found = (got.get("json") or {}).get("changes") if "error" not in got else None
            ok, refused = check(found, part_pages, finals, encounter_family, visual)
            stamp = {"model": got.get("model"), "prompt_version": got.get("prompt_version"),
                     "scenario": "chart.type_consistency"}
            for pid, change in ok.items():
                kept[pid] = {**change, "model": got.get("model"), "prompt_version": got.get("prompt_version")}
            if found is not None:
                for pid in part_pages.values():
                    looked[pid] = {"method": "checked", "agrees": True, "reason": "its type fits its encounter", **stamp}
                for r in refused:
                    pid = part_pages.get(r.get("page")) or part_pages.get(str(r.get("page")))
                    if pid is not None:
                        looked[pid] = {"method": "rejected", "to": r.get("to"), "error": r.get("why"),
                                       "reason": r.get("reason") or "", **stamp}
            first = {"id": part[0][0], "page_name": "", "page_number": numbers.get(part[0][0])}
            check_rows.append(llm_checks.row(STAGE, first, "encounter_consistency", case=f"{sum(map(len, part))} pages",
                                             sent=True, answer=got,
                                             kept={"changes": len(ok), "refused": len(refused),
                                                   "refused_why": [r.get("why") for r in refused]},
                                             method="llm" if found is not None else "rejected", error=got.get("error")))
        with connect() as conn:
            for p in pages:
                pid = p["id"]
                if pid not in finals:
                    continue
                change = kept.get(pid)
                if change or pid in looked:
                    detail = finals[pid].get("llm_detail")
                    if isinstance(detail, str):
                        import json

                        detail = json.loads(detail or "{}")
                    detail = dict(detail) if isinstance(detail, dict) else {}
                if not change and pid in looked:
                    detail["encounter_page_type"] = looked[pid]
                    set_imaging_final_llm(conn, chart_id=chart_id, page_id=pid, values={"llm_detail": detail})
                if change:
                    l1, l2 = page_type_names(change["to"])
                    detail["encounter_page_type"] = {"method": "llm", "agrees": False, "scenario": "chart.type_consistency", **change}
                    values = {"page_type": l1, "page_subtype": l2, "llm_detail": detail, **codability_of(l1, l2)}
                    # 2026-12-13 (user): the new type's fixed specialty, if it has one (type_specialty.py).
                    from modules.page_classify.type_specialty import fixed_specialty

                    if fixed_specialty(l2, l1):
                        values["specialty"] = fixed_specialty(l2, l1)
                    set_imaging_final_llm(conn, chart_id=chart_id, page_id=pid, values=values)
                if pid in ctx.todo:
                    mark_completed(conn, ctx, pid)
        llm_checks.record(ctx.chart_name, STAGE, check_rows)
        llm_usage.record(ctx.chart_name, MODULE, STAGE, llm_checks.usage_rows(check_rows, MODULE, STAGE))
        summary = {"encounters": len(ordered), "calls": calls, "changed": len(kept), "llm_on": on}
        logger.info("llm_encounter chart=%s %s", ctx.chart_name, summary)
        return summary
