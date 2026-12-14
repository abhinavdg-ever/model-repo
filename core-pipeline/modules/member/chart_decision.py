"""Member verification and chart quality at the end of the chain (2026-12-06, user; Overview stage 13).

Final calls ``decide`` and ``chart_quality`` after it has built every page's values, so the chart's
member decision reads the Final member values (Extracted (LLM assist)) and only Main pages: blank,
junk and duplicate pages are set aside, duplicates included now that they are found after
continuity. The member stage (stage 9) still reads the member on each page, verifies it against the
manifest and writes a first summary from Extracted; Final replaces it.

Per page, from the member row:

* ``llm_method`` ``ambiguous`` (the LLM could not tell which person the page is about): not
  verified, and listed -- never wrong member. A chart rejected only because no page names the
  member, with an ambiguous page, is Needs Review instead (``ambiguous_member_pages``).
* ``llm`` with a changed name or DOB (M1-M3 answers): the LLM's name / DOB are verified against the
  manifest again. Verified -> verified. Otherwise a page that named the member stays not verified,
  and a wrong-member page stays wrong member unless the LLM said the page is about the requested
  member (``matches_requested`` yes) -> not verified. The LLM alone never makes a page wrong member:
  that still needs GLiNER's names (``member_ner.ready``).
* otherwise the member stage's status.

The chart: the client's rules in ``rules/what_if_rules.apply_what_if`` (Rejected when no page names
the member, or wrong-member pages over 5 at 50+ pages / 10% rounded up; Split when those are all in
the first / last 5 pages; else Accepted), stored as ``engine.summary_status`` names them. Confidence:
the agreement rate (pages agreeing with the decision / pages checked; 1.0 when no page names the
member; none when nothing was checked).

Chart quality: readable pages / pages with a readability answer (Not Applicable -- blank pages and
pages never measured -- left out); the LLM's Q1 answer is the page's readability (Final reads it).
Every No is listed with its rule and reason. Stored on ``chart_list.chart_quality`` /
``chart_quality_detail``.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable, Optional

from apps.worker.stages._support import BJ_EXCLUDE
from modules.member.engine import (
    PAGE_STATUS_DB,
    detect_name_mode,
    expected_from_manifest,
    summary_status,
    verify_page,
)
from modules.member.rules.what_if_rules import apply_what_if, reject_threshold

VERIFIED, WRONG, NOT_VERIFIED = "verified", "wrong_member", "not_verified"
_ENGINE_STATUS = {db: engine for engine, db in PAGE_STATUS_DB.items()}
AMBIGUOUS_REASON = "ambiguous_member_pages"


@dataclass
class PageCheck:
    page_id: int
    page_number: int
    status: str  # verified / wrong_member / not_verified
    source: str  # extracted / llm / ambiguous

    @property
    def db_page_status(self) -> str:
        return self.status


@dataclass
class Decision:
    """One member_verification_summary row, plus the pages behind it."""

    final_status: str
    decision_reason: str
    document_decision: Optional[str] = None
    name_mode: Optional[str] = None
    confidence: Optional[float] = None
    pages_checked: int = 0
    pages_verified: int = 0
    pages_wrong_member: int = 0
    reject_threshold: Optional[int] = None
    pages: list[PageCheck] = field(default_factory=list)

    def summary_fields(self) -> dict[str, Any]:
        return {"final_status": self.final_status, "document_decision": self.document_decision,
                "name_mode": self.name_mode, "confidence": self.confidence,
                "pages_checked": self.pages_checked, "pages_matched": self.pages_verified,
                "wrong_member_pages": self.pages_wrong_member, "reject_threshold": self.reject_threshold,
                "decision_reason": self.decision_reason[:50]}


def _iso(value: Any) -> str:
    if isinstance(value, date):
        return value.isoformat()
    return str(value or "")


def _detail(row: dict[str, Any]) -> dict[str, Any]:
    found = row.get("llm_detail")
    if isinstance(found, str):
        try:
            found = json.loads(found)
        except ValueError:
            found = None
    return found if isinstance(found, dict) else {}


def page_check(row: dict[str, Any], changed: Optional[set[str]], expected: dict[str, str], name_mode: str) -> tuple[str, str]:
    """(status, source) of one Main page from its member row as Final reads it (the LLM's name / DOB
    already in ``extracted_name`` / ``extracted_dob`` where it answered)."""
    base = str(row.get("page_status") or NOT_VERIFIED)
    method = row.get("llm_method")
    # 2026-12-14 (user; 65247852_55368231 stored Accept with 2 wrong-member pages, review-ui counts 26): a page
    # naming another patient is a wrong-member page, also when its chosen name is the member's -- another name
    # beside it, or Final's member match false.
    if row.get("second_patients"):
        return WRONG, "second_patient"
    if row.get("final_member_match") is False:
        return WRONG, "final_member_match"
    if method == "ambiguous":
        return NOT_VERIFIED, "ambiguous"
    if method == "llm" and changed:
        if name_mode and verify_page(expected, name_mode, str(row.get("extracted_name") or ""),
                                     _iso(row.get("extracted_dob")), str(row.get("extracted_member_id") or "")):
            return VERIFIED, "llm"
        about_member = str((_detail(row).get("answer") or {}).get("matches_requested") or "").lower() == "yes"
        if base == WRONG and not about_member:
            return WRONG, "llm"
        return NOT_VERIFIED, "llm"
    return base, "extracted"


def agreement_rate(d: Decision) -> Optional[float]:
    """Pages agreeing with the decision (wrong-member pages for failed / split, verified otherwise) /
    pages checked; 1.0 when no page names the member; None when nothing was checked (2026-11-14)."""
    if not d.pages_checked:
        return None
    if d.final_status == "failed" and not d.pages_verified:
        return 1.0
    agreeing = WRONG if d.final_status in ("failed", "split") else VERIFIED
    return round(sum(1 for p in d.pages if p.status == agreeing) / d.pages_checked, 4)


def decide(
    *,
    pages: Iterable[dict[str, Any]],
    members: dict[int, dict[str, Any]],
    blank_junk: dict[int, dict[str, Any]],
    manifest: Optional[dict[str, Any]],
    llm_changed: Optional[dict[int, set[str]]] = None,
    ner_ready: bool = True,
) -> Decision:
    """The chart's member decision from the Final member values of its Main pages."""
    pages = list(pages)
    total = len(pages)
    if manifest is None:
        return Decision("needs_review", "manifest_missing")
    expected = expected_from_manifest(manifest)
    name_mode = detect_name_mode(expected)
    llm_changed = llm_changed or {}
    checks: list[PageCheck] = []
    for page in pages:
        pid = page["id"]
        row = members.get(pid)
        flag = str((blank_junk.get(pid) or {}).get("blank_junk_flag") or "")
        if not row or flag in BJ_EXCLUDE or row.get("page_status") is None:
            continue
        status, source = page_check(row, llm_changed.get(pid), expected, name_mode)
        checks.append(PageCheck(pid, int(page.get("page_number") or 0), status, source))
    d = Decision("verified", "", name_mode=name_mode or None, pages=checks, pages_checked=len(checks),
                 pages_verified=sum(1 for c in checks if c.status == VERIFIED),
                 pages_wrong_member=sum(1 for c in checks if c.status == WRONG),
                 reject_threshold=reject_threshold(total))
    decision = apply_what_if([_ENGINE_STATUS.get(c.status, _ENGINE_STATUS[NOT_VERIFIED]) for c in checks], total,
                             [c.page_number for c in checks if c.status == WRONG])
    d.document_decision = {"Accept": "accept", "Split": "split"}.get(decision, "reject")
    d.final_status, d.decision_reason = summary_status(_SummaryInput(
        pages_checked=d.pages_checked, name_mode=name_mode, document_decision=decision,
        pages_verified=d.pages_verified))
    if d.decision_reason == "requested_member_not_found" and any(c.source == "ambiguous" for c in checks):
        d.final_status, d.decision_reason = "needs_review", AMBIGUOUS_REASON
    if d.final_status == "skipped":
        d.document_decision = d.reject_threshold = None
    d.confidence = agreement_rate(d)
    if not ner_ready and d.decision_reason not in ("manifest_name_incomplete",):
        d.decision_reason = f"{d.decision_reason}|ner_disabled"
    return d


@dataclass
class _SummaryInput:
    """The RecordResult fields ``engine.summary_status`` reads."""

    pages_checked: int
    name_mode: str
    document_decision: str
    pages_verified: int


# --- chart quality -------------------------------------------------------------------------------


def readability_reason(quality_row: dict[str, Any], llm: dict[str, Any], rule: Optional[str]) -> str:
    """Why a page reads No: the LLM's reason (Q1), else the readability rule's."""
    detail = (quality_row or {}).get("quality_detail")
    if isinstance(detail, str):
        try:
            detail = json.loads(detail)
        except ValueError:
            detail = None
    detail = detail if isinstance(detail, dict) else {}
    if llm:
        found = detail.get("readability_llm") or {}
        why = found.get("reason") or found.get("cause") or "the LLM read the page as not readable"
        return f"LLM: {why}"
    why = (detail.get("routing") or {}).get("readability_why")
    return str(why or rule or "not readable")


def chart_quality(pages: Iterable[dict[str, Any]], rows: dict[int, dict[str, Any]],
                  reasons: dict[int, str]) -> tuple[Optional[float], dict[str, Any]]:
    """(readable / answered, detail). ``rows``: each page's Final row (is_readable, readability_rule);
    a page with no answer (Not Applicable) is left out. None when no page has an answer."""
    answered = readable = not_applicable = 0
    no: list[dict[str, Any]] = []
    for page in pages:
        row = rows.get(page["id"]) or {}
        value = row.get("is_readable")
        if value is None:
            not_applicable += 1
            continue
        answered += 1
        if value:
            readable += 1
        else:
            no.append({"page_number": page.get("page_number"), "page_name": page.get("page_name"),
                       "rule": row.get("readability_rule"), "reason": reasons.get(page["id"]) or ""})
    share = round(readable / answered, 4) if answered else None
    return share, {"readable": readable, "answered": answered, "not_applicable": not_applicable,
                   "not_readable": no}
