"""2026-12-19 (user; Desktop/f.md "LLM calls: critique and a decoupled design"): the scenario registry, rule packs,
batched calls, caps, cache and resolver. No network: the call is mocked."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist import batch as b  # noqa: E402
from modules.llm_assist import caps  # noqa: E402
from modules.llm_assist import resolver  # noqa: E402
from modules.llm_assist import scenarios as sc  # noqa: E402


def test_the_registry_is_whole():
    assert sc.problems() == []
    send = sc.scenarios()
    # 2026-12-19: P3, S3 Send; S7 Skip; DU1-DU6 added (user: "Duplicates: logic and LLM calls").
    assert len(send) == 68 and len(sc.scenarios(only_send=False)) == 70  # 2027-01-01: + dos.report_no_date (D16); 2026-12-31: + dos.missed_first (D14), dos.later_strong (D15), + mem.print_stamp (M9), bj.placeholder (B16) Skip; 2026-12-30: + mem.edge_cut (M8); 2026-12-29: + bj.short_kept (B13), + bj.unreadable_junked (B14), + bj.unsure (B15), + bj.placeholder (B16); + dos.no_date (D12); 2026-12-23: bj.invoice sends again; 2026-12-21: + bj.invoice (Skip), + dup.sure; 12-22: + dup.encounter_reprint, + dup.encounter_group, + bj.visual_unsure
    assert {s["metric"] for s in send} == {"rotation", "readability", "blank_junk", "page_type", "member",
                                           "signature", "dos", "chart", "duplicates"}
    orders = [s["order"] for s in sc.all_scenarios()]
    assert orders == sorted(orders) and len(set(orders)) == len(orders)
    assert sc.sendable(sc.scenario("pt.table_in_note")) and sc.sendable(sc.scenario("sig.mid_note"))
    assert not sc.sendable(sc.scenario("sig.non_codable"))


def test_packs_expand_and_the_version_follows_the_text(monkeypatch):
    text = sc.system_prompt("bj.short_junked")
    assert "<<" not in text and "You review one question" in text and "JUNK only when MAIN finds nothing" in text
    assert "FRAME, set aside" not in sc.system_prompt("dos.low")  # FRAME is for blank / junk only
    v = sc.version("bj.short_junked")
    assert len(v) == 12 and v == sc.version("bj.short_junked") and v != sc.version("bj.card")
    real = sc.pack
    monkeypatch.setattr(sc, "pack", lambda name: real(name) + (" changed" if name == "MAIN" else ""))
    assert sc.version("bj.short_junked") != v and sc.version("bj.card") == sc.version("bj.card")


def test_a_group_prompt_holds_core_and_each_pack_once():
    text = sc.group_system_prompt(3)
    assert text.count("You review one question") == 1 and text.count("JUNK only when MAIN finds nothing") == 1
    assert all(f"=== SCENARIO {s['id']} ===" in text for s in sc.group_scenarios(3))
    assert "<<" not in text


def test_answer_models_are_strict_and_check_one_item():
    from modules.llm_assist import schemas

    fmt = schemas.response_format(sc.batch_model(["dos.low", "dos.list_page"]))
    assert fmt["json_schema"]["strict"] is True
    good = {"dos_from": "2024-03-01", "dos_to": "2024-03-01", "not_found": False, "wrong_because": None,
            "proof": {"key": "DOS", "line": "DOS: 03/01/2024"}, "confidence": 0.9, "reason": "printed"}
    found, problem = sc.check_item("dos.low", good)
    assert problem is None and found["proof"]["key"] == "DOS"
    assert sc.check_item("dos.low", {**good, "wrong_because": "guess"})[1]
    assert sc.check_item("rot.turn", {"degrees": "45", "confidence": 0.9, "reason": "x"})[1]
    assert sc.check_item("pt.others", {"leaf": "Nope", "confidence": 0.9, "reason": "x"}, ("Lab Report > Lab",))[1]


def _item(pid, asked, **kw):
    return b.Item(page_id=pid, asked=asked, **kw)


def test_batches_follow_the_ceilings_and_never_wait():
    text = [_item(i, ["dos.low"], text="y=0.1 DOS 03/01/2024") for i in range(7)]
    assert [len(x) for x in b.batches(text)] == [5, 2]
    pairs = [_item(i, ["bj.short_junked"], images={"this": Path("a"), "prev": Path("b")}) for i in range(3)]
    assert [len(x) for x in b.batches(pairs)] == [2, 1]
    image_page = _item(9, ["dos.low"], text="t", as_image=True)
    assert b.kind_of(image_page) == "full_image"


def test_the_wrapper_names_each_item_and_takes_the_text_or_image_branch():
    items = [_item(1, ["dos.low"], facts={"dos.low": {"extracted_dos": "2024-03-01", "extracted_conf": 0.4,
                                                       "candidates": "[]"}}, text="y=0.10 [text] DOS 03/01/2024"),
             _item(2, ["dos.low"], text="ignored", as_image=True, images={"this": Path("p2.png")})]
    parts, order = b.user_message(items)
    text = parts[0]["text"]
    assert text.startswith("ITEMS: 2.") and "[item 1]" in text and "ASK: dos.low" in text
    assert "Extracted 2024-03-01 (0.40)" in text and "TEXT:\ny=0.10 [text] DOS 03/01/2024" in text
    assert "IMAGE: 1" in text and "ignored" not in text and [(i.page_id, r) for i, r, _ in order] == [(2, "this")]


def test_ask_items_checks_each_item_alone_and_caches(monkeypatch, tmp_path):
    import common.config as config
    from modules.blank_junk import llm_judge
    from modules.llm_assist import stage

    monkeypatch.setattr(config, "staging_dir", lambda name: tmp_path / name)
    calls = []
    good = {"dos_from": "2024-03-01", "dos_to": "2024-03-01", "not_found": False, "wrong_because": None,
            "proof": None, "confidence": 0.9, "reason": "printed"}

    def fake_call(messages, chart_id, answers, schema=None, effort=None):
        calls.append(messages)
        return {"raw_json": {"items": [{"id": "1", "dos.low": good}, {"id": "2", "dos.low": {"bad": 1}}]},
                "tokens": {"in": 10, "out": 5}, "model": "gpt-6-luna"}

    monkeypatch.setattr(stage, "call", fake_call)
    monkeypatch.setattr(llm_judge, "record_usage", lambda *a, **k: None)
    items = [_item(1, ["dos.low"], text="SECRET-PAGE-TEXT-1"), _item(2, ["dos.low"], text="SECRET-PAGE-TEXT-2")]
    got = b.ask_items(7, items, chart_id=1, chart_name="C")
    assert got[1]["dos.low"]["json"]["dos_from"] == "2024-03-01" and got[1]["dos.low"]["version"] == sc.version("dos.low")
    assert "error" in got[2]["dos.low"] and len(calls) == 1
    assert got[1]["dos.low"]["tokens"] == {"in": 5, "out": 2}  # 2026-12-20: the call's tokens shared by its 2 answers
    b.ask_items(7, items, chart_id=1, chart_name="C")
    assert len(calls) == 2  # 2026-12-20 (user): no answer cache -- every run asks again
    assert not (tmp_path / "C" / "llm_cache.json").exists()


def test_a_failed_call_fails_every_item_apart_from_agreement(monkeypatch):
    from modules.blank_junk import llm_judge
    from modules.llm_assist import stage

    monkeypatch.setattr(stage, "call", lambda *a, **k: {"error": "timeout", "failed": True})
    monkeypatch.setattr(llm_judge, "record_usage", lambda *a, **k: None)
    got = b.ask_items(7, [_item(1, ["dos.low"], text="a")], chart_id=1)
    assert got[1]["dos.low"]["failed"] and "json" not in got[1]["dos.low"]


def test_caps_one_reason_always_first_budget_least_sure_and_spanish_full():
    C = caps.Candidate
    cands = [C(1, "dos.low", 0.5), C(1, "dos.split_page", 0.5),  # page 1: split_page (D1) wins
             C(2, "dos.low", 0.2), C(3, "dos.low", 0.1), C(4, "dos.low", 0.3), C(5, "dos.final_vs_extracted", 0.9)]
    sent, held = caps.choose("dos", cands, eligible=5)  # DOS 100% (2026-12-20): every page
    assert {c.page_id for c in sent} == {1, 2, 3, 4, 5} and not held
    assert next(c for c in sent if c.page_id == 1).scenario == "dos.split_page"
    member = [C(1, "mem.low_name", 0.5), C(2, "mem.low_name", 0.2), C(3, "mem.low_name", 0.1), C(4, "mem.low_name", 0.3),
              C(5, "mem.low_name", 0.9)]
    sent, held = caps.choose("member", member, eligible=5)  # 60% of 5 = 3, least sure first
    assert {c.page_id for c in sent} == {2, 3, 4} and {c.page_id for c, _ in held} == {1, 5}
    sent, _ = caps.choose("member", member, eligible=5, spanish={5: 0.95})
    assert 5 in {c.page_id for c in sent}
    assert len(caps.choose("blank_junk", [C(i, "bj.card") for i in range(30)], eligible=30)[0]) == 30  # uncapped
    assert caps.limit(1, 40) == 1 and caps.limit(0, 40) == 0 and caps.limit(10, 40) == 4


def test_the_resolver_takes_the_first_scenario_and_flags_a_disagreement():
    ok = lambda d: {"json": {"dos_from": d, "confidence": 0.9, "reason": "r"}, "version": "v", "model": "m"}  # noqa: E731
    value = lambda sid, j: j.get("dos_from")  # noqa: E731
    r = resolver.resolve("2024-01-01", {"dos.low": ok("2024-02-02"), "dos.sticky_header": ok("2024-03-03")}, value)
    assert r.value == "2024-03-03" and r.scenario == "dos.sticky_header" and r.conflict
    r = resolver.resolve("2024-01-01", {"dos.low": {"error": "timeout", "failed": True}}, value)
    assert r.value == "2024-01-01" and not r.answered and r.failed == ("dos.low",)
    assert resolver.detail(r) == {"failed": ["dos.low"]}
    assert resolver.raised_confidence(0.5, 0.9) == 0.75 and resolver.raised_confidence(None, 0.8) == 0.8


@pytest.mark.parametrize("sid", [s["id"] for s in sc.scenarios() if s["input"] != "page_list"])
def test_every_scenario_renders_with_its_packs(sid):
    item = _item(1, [sid], text="y=0.1 [text] line", images={"this": Path("p.png"), "prev": Path("q.png"),
                                                             "next": Path("r.png"), "other": Path("s.png")})
    text = b.item_block(item, {(item.key, r): k for k, r in enumerate(b.ROLES, start=1)})
    assert f"-- {sid}" in text and "{" not in text.replace("{...", "")


def test_an_always_scenario_sends_the_page_whatever_reason_comes_first():
    """2026-12-31 (user: "mem edge cut should be above budget"): mem.low_name (budget) came first on the page, so
    mem.edge_cut (always) was held with it."""
    from modules.llm_assist import caps

    cands = [caps.Candidate(p, "mem.low_name", 0.5) for p in range(1, 6)] + [caps.Candidate(5, "mem.edge_cut", 0.5)]
    sent, held = caps.choose("member", cands, eligible=2)
    assert 5 in {c.page_id for c in sent}
    assert len(sent) == 2 and len(held) == 3


def test_a_question_not_sent_lowers_finals_confidence():
    """2026-12-31 (user): flagged but not sent keeps Final's value at Final's confidence x 0.80, at most 0.80."""
    from modules.llm_assist.final_stage import _not_sent_confidence

    assert _not_sent_confidence({"confidences": {"member_name": 0.95}}, "member") == 0.76
    assert _not_sent_confidence({"confidences": {"member": 0.5}}, "member") == 0.4
    assert _not_sent_confidence({"confidences": {"dos": 1.0}}, "dos") == 0.8
    assert _not_sent_confidence({"confidences": {}}, "signature") is None
