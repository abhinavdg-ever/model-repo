"""Member verification and chart quality at the end of the chain (2026-12-06, user; Overview stage 13).
Made-up names and pages only; no database, no model."""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "core-pipeline"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from modules.member import chart_decision as cd  # noqa: E402

MANIFEST = {"id": 7, "first_name": "Jane", "middle_name": "", "last_name": "Testperson",
            "member_name": "Jane Testperson", "member_dob": "1950-01-02", "external_member_id": ""}


def pages(n):
    return [{"id": i, "page_number": i, "page_name": f"{i}.jpg"} for i in range(1, n + 1)]


def member(status, **kw):
    return {"page_status": status, "extracted_name": kw.pop("name", None), "extracted_dob": kw.pop("dob", None), **kw}


def decide(members, n=10, blank_junk=None, changed=None, manifest=MANIFEST, ner=True):
    return cd.decide(pages=pages(n), members=members, blank_junk=blank_junk or {}, manifest=manifest,
                     llm_changed=changed, ner_ready=ner)


def test_the_manifest_reads_as_a_two_word_name():
    from modules.member import detect_name_mode, expected_from_manifest

    assert detect_name_mode(expected_from_manifest(MANIFEST)) == "2"


def test_accepted_when_the_member_is_named_and_wrong_pages_within_the_limit():
    d = decide({1: member("verified"), 2: member("verified"), 3: member("wrong_member"), 4: member("not_verified")})
    assert (d.final_status, d.document_decision, d.decision_reason) == ("verified", "accept", "pages_verified")
    assert (d.pages_checked, d.pages_verified, d.pages_wrong_member, d.reject_threshold) == (4, 2, 1, 2)
    assert d.confidence == 0.5


def test_duplicates_and_blank_junk_pages_are_set_aside():
    members = {1: member("verified"), 2: member("wrong_member"), 3: member("wrong_member")}
    rejected = decide(members)
    assert rejected.document_decision in ("reject", "split")
    kept = decide(members, blank_junk={2: {"blank_junk_flag": "duplicate"}, 3: {"blank_junk_flag": "junk"}})
    assert (kept.final_status, kept.pages_checked, kept.pages_wrong_member) == ("verified", 1, 0)


def test_no_page_names_the_member_is_rejected_at_agreement_one():
    d = decide({1: member("not_verified"), 2: member("not_verified")})
    assert (d.final_status, d.decision_reason, d.confidence) == ("failed", "requested_member_not_found", 1.0)


def test_wrong_member_pages_over_the_limit_at_the_edges_split_else_reject():
    edges = decide({1: member("verified"), 2: member("wrong_member"), 3: member("wrong_member"), 19: member("wrong_member")}, n=20)
    assert (edges.final_status, edges.document_decision) == ("split", "split")
    middle = decide({1: member("verified"), 9: member("wrong_member"), 10: member("wrong_member"), 11: member("wrong_member")}, n=20)
    assert (middle.final_status, middle.decision_reason) == ("failed", "wrong_member_threshold")


def test_an_llm_answer_naming_the_member_verifies_the_page():
    members = {1: member("not_verified", name="Jane Testperson", dob="1950-01-02", llm_method="llm")}
    d = decide(members, changed={1: {"name"}})
    assert (d.final_status, d.pages[0].source) == ("verified", "llm")


def test_an_llm_answer_never_makes_a_wrong_member_page_alone():
    members = {1: member("verified"), 2: member("verified", name="Someone Else", llm_method="llm")}
    d = decide(members, changed={2: {"name"}})
    assert [c.status for c in d.pages] == ["verified", "not_verified"]
    about = {2: member("wrong_member", name="Jane Testp", llm_method="llm",
                       llm_detail={"answer": {"matches_requested": "yes"}}), 1: member("verified")}
    assert [c.status for c in decide(about, changed={2: {"name"}}).pages] == ["verified", "not_verified"]
    still = {2: member("wrong_member", name="Someone Else", llm_method="llm",
                       llm_detail={"answer": {"matches_requested": "no"}}), 1: member("verified")}
    assert [c.status for c in decide(still, changed={2: {"name"}}).pages] == ["verified", "wrong_member"]


def test_an_ambiguous_page_is_needs_review_never_wrong_member():
    d = decide({1: member("wrong_member", llm_method="ambiguous"), 2: member("not_verified")})
    assert d.pages_wrong_member == 0
    assert (d.final_status, d.decision_reason) == ("needs_review", cd.AMBIGUOUS_REASON)


def test_no_manifest_no_main_pages_and_no_ner():
    assert decide({1: member("verified")}, manifest=None).decision_reason == "manifest_missing"
    skipped = decide({1: member("verified")}, blank_junk={1: {"blank_junk_flag": "blank"}})
    assert (skipped.final_status, skipped.document_decision, skipped.confidence) == ("skipped", None, None)
    assert decide({1: member("verified")}, ner=False).decision_reason == "pages_verified|ner_disabled"


def test_chart_quality_is_the_readable_share_with_every_no_listed():
    rows = {1: {"is_readable": True}, 2: {"is_readable": False, "readability_rule": "R4"},
            3: {"is_readable": None}, 4: {"is_readable": True}}
    share, detail = cd.chart_quality(pages(4), rows, {2: "R4: blurred"})
    assert share == round(2 / 3, 4)
    assert (detail["readable"], detail["answered"], detail["not_applicable"]) == (2, 3, 1)
    assert detail["not_readable"] == [{"page_number": 2, "page_name": "2.jpg", "rule": "R4", "reason": "R4: blurred"}]
    assert cd.chart_quality(pages(1), {1: {"is_readable": None}}, {})[0] is None


def test_readability_reason_prefers_the_llm_answer():
    q = {"quality_detail": {"readability_llm": {"reason": "faded scan"}, "routing": {"readability_why": "R2: low text"}}}
    assert cd.readability_reason(q, {"is_readable": False}, "LLM") == "LLM: faded scan"
    assert cd.readability_reason(q, {}, "R2") == "R2: low text"
