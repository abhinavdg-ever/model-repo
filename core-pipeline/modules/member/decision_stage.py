"""Stage ``member_decision`` (2026-12-12, user: "Chart member decision and Page sequence should run on
final_llm values"): the chart's member decision, last in the chain, from the Final (LLM) values.

* Pages: Main pages by Final (LLM)'s blank / junk flag (blank, junk and duplicate pages set aside).
* Per page: the member stage's status; where llm_final answered the member question
  (``imaging_final_llm.llm_detail.member`` method llm), the LLM's name / DOB are verified against the
  manifest again and its member match counts as "about the requested member"
  (``modules/member/chart_decision.page_check``).
* The chart: the client's rules (``chart_decision.decide``) -> ``member_verification_summary`` and
  ``imaging/<chart>_member_verification.csv``. One decision, shared by Final and Final (LLM).
* Last, the deliverable ``imaging/<chart>_final.csv`` is rewritten from Final (LLM)
  (``imaging_final.stage.write_final_csv``).
"""
from __future__ import annotations

import json
import logging
from typing import Any, Optional

from apps.worker.stages._support import mark_completed, stage_run
from common.db import connect, get_imaging_final_llm_map, get_imaging_final_map, get_member_extraction_map
from common.db.paths import imaging_csv, write_csv

logger = logging.getLogger(__name__)

STAGE = "member_decision"


def _detail(row: dict[str, Any]) -> dict[str, Any]:
    found = (row or {}).get("llm_detail")
    if isinstance(found, str):
        try:
            found = json.loads(found)
        except ValueError:
            found = None
    return found if isinstance(found, dict) else {}


def member_rows(members: dict[int, dict[str, Any]],
                final_llm: dict[int, dict[str, Any]]) -> tuple[dict[int, dict[str, Any]], dict[int, set[str]]]:
    """The member rows as the decision reads them: where llm_final answered the member question, its
    name / DOB in place of Extracted and its match as the answer (the shape chart_decision reads)."""
    out: dict[int, dict[str, Any]] = {}
    changed: dict[int, set[str]] = {}
    for pid, row in members.items():
        llm_row = final_llm.get(pid) or {}
        answer = _detail(llm_row).get("member") or {}
        # 2026-12-14 (user; 65247852_55368231): the page's other patients and Final's member match, so a page
        # naming the member and another patient counts as a wrong-member page (chart_decision.page_check).
        from modules.member.stage import is_person_name

        others = [str(n).strip() for n in (answer.get("other_names") or row.get("other_names") or [])
                  if str(n or "").strip() and is_person_name(n)]
        row = {**row, "second_patients": others, "final_member_match": llm_row.get("member_match")}
        if answer.get("method") != "llm":
            out[pid] = row
            continue
        out[pid] = {
            **row,
            "llm_method": "llm",
            "extracted_name": llm_row.get("member_name") or row.get("extracted_name"),
            "extracted_dob": llm_row.get("member_dob") or row.get("extracted_dob"),
            "llm_detail": {"answer": {"matches_requested": "yes" if llm_row.get("member_match") else "no"}},
        }
        changed[pid] = {"name", "dob"}
    return out, changed


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    from common.db import list_manifest_members, upsert_member_summary
    from modules.imaging_final.stage import write_final_csv
    from modules.member import chart_decision, ner_status
    from modules.member.stage import MEMBER_SUMMARY_COLS, _pick_manifest_row

    with stage_run(chart_id, STAGE, force=force) as ctx:
        with connect() as conn:
            final_llm = get_imaging_final_llm_map(conn, chart_id) or get_imaging_final_map(conn, chart_id)
            members = get_member_extraction_map(conn, chart_id)
            manifest = _pick_manifest_row(list_manifest_members(conn, chart_id=chart_id))
        rows, changed = member_rows(members, final_llm)
        blank_junk = {pid: {"blank_junk_flag": r.get("blank_junk_flag")} for pid, r in final_llm.items()}
        ner_ready = bool(ner_status()["ready"])
        decision = chart_decision.decide(pages=ctx.pages, members=rows, blank_junk=blank_junk, manifest=manifest,
                                         llm_changed=changed, ner_ready=ner_ready)
        with connect() as conn:
            upsert_member_summary(
                conn, chart_id=chart_id,
                matched_member_list_id=(manifest or {}).get("id"), matched_name=(manifest or {}).get("member_name"),
                **decision.summary_fields(),
            )
            for pid in list(ctx.todo):
                mark_completed(conn, ctx, pid)
        write_csv(imaging_csv(ctx.chart_name, "member_verification"), MEMBER_SUMMARY_COLS, [{
            "chart_name": ctx.chart_name, **decision.summary_fields(),
            "confidence": "" if decision.confidence is None else decision.confidence,
            "decision_reason": decision.decision_reason,
            "matched_name": (manifest or {}).get("member_name") or "", "ner_enabled": ner_ready,
        }])
        final_csv: Optional[Any] = write_final_csv(chart_id, ctx.chart_name, ctx.pages)
        logger.info("member_decision chart=%s member=%s (%s) pages_checked=%d verified=%d wrong_member=%d "
                    "llm_answered=%d", ctx.chart_name, decision.final_status, decision.decision_reason,
                    decision.pages_checked, decision.pages_verified, decision.pages_wrong_member, len(changed))
        return {"chart_id": chart_id, "member_status": decision.final_status,
                "decision_reason": decision.decision_reason, "llm_answered_pages": len(changed),
                "final_csv": str(final_csv) if final_csv else None, "pages_done": ctx.done}
