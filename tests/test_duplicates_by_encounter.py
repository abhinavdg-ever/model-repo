"""Duplicates after continuity, encounter against encounter (2026-12-06, user; Overview stage 10).
Made-up text only; no database, no images."""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "core-pipeline"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from modules.continuity import dup_check  # noqa: E402
from modules.continuity.dup_check import UnitPage, find_units  # noqa: E402

WORDS = [f"word{i}" for i in range(400)]


def body(start, n=120, extra=()):
    # Lines of 30 words (over 150 characters): never read as a header / footer line.
    return "\n".join(" ".join(WORDS[start + k: min(start + n, start + k + 30)]) for k in range(0, n, 30)) + (
        "\n" + " ".join(extra) if extra else "")


def page(pid, position, document, text, engine="docling", dos=("2024-03-01",), **kw):
    return UnitPage(page_id=pid, position=position, document=document, texts={engine: text},
                    dos=frozenset(dos), **kw)


def run(pages, extra=None):
    texts = {e: [p.texts.get(e, "") for p in pages] for e in dup_check.ENGINES}
    return find_units(pages, texts, image_match=lambda a, b: True, extra_block=extra)


def test_a_standalone_exact_copy_nearby_is_a_duplicate_of_the_earlier():
    out = run([page(1, 0, 1, body(0)), page(2, 1, 2, body(200)), page(3, 2, 3, body(0))])
    assert out[3].is_duplicate and out[3].original == 1 and out[3].rule == "R5"  # 2026-12-19: the deciding rule
    assert not out[1].is_duplicate and not out[2].is_duplicate


def test_a_standalone_page_is_compared_at_any_distance_its_confidence_lowered():
    # 2026-12-19 (user: "Duplicates: logic and LLM calls", pass B): no vicinity; the distance factor instead.
    pages = [page(1, 0, 1, body(0))] + [page(10 + k, 1 + k, 10 + k, body(130 + k * 2)) for k in range(5)]
    pages.append(page(2, 6, 2, body(0)))
    out = run(pages)[2]
    assert out.is_duplicate and out.confidence == 0.995  # 6 Main pages apart: 1 - 0.005 x (6 - 5)


def test_short_pages_and_unequal_lengths_are_never_compared():
    out = run([page(1, 0, 1, body(0, n=90)), page(2, 1, 2, body(0, n=90))])
    assert not out[2].is_duplicate  # 90 words: under the 100-word limit
    out = run([page(1, 0, 1, body(0, n=200)), page(2, 1, 2, body(100, n=120))])
    assert not out[2].is_duplicate  # 120 / 200 under 90%, and only partly inside the longer


def test_containment_makes_the_longer_page_the_original_whatever_the_order():
    out = run([page(1, 0, 1, body(0, n=120)), page(2, 1, 2, body(0, n=130))])
    assert out[1].is_duplicate and out[1].original == 2 and out[1].rule == dup_check.CONTAINMENT
    assert not out[2].is_duplicate


def test_a_differing_number_blocks_and_an_exact_blocked_copy_goes_to_the_llm():
    """2026-12-21 (user: no Partial any more): a blocked exact match is the LLM's question (DU7); no answer -> No."""
    blocked = run([page(1, 0, 1, body(0), signed=True, signature=("a", "")),
                   page(2, 1, 2, body(0), signed=True, signature=("b", ""))])
    assert not blocked[2].is_duplicate and blocked[2].label != "copy"
    pages = [page(1, 0, 1, body(0), signed=True, signature=("a", "")),
             page(2, 1, 2, body(0), signed=True, signature=("b", ""))]
    texts = {e: [p.texts.get(e, "") for p in pages] for e in dup_check.ENGINES}
    said_yes = find_units(pages, texts, image_match=lambda a, b: True,
                          answers={2: {"json": {"duplicate": "yes", "confidence": 0.95}}})
    assert said_yes[2].is_duplicate and said_yes[2].original == 1
    numbers = run([page(1, 0, 1, body(0, extra=["12"])), page(2, 1, 2, body(0, extra=["13"]))])
    assert not numbers[2].is_duplicate


def test_an_encounter_copied_page_for_page_is_a_duplicate_of_the_earlier():
    pages = [page(1, 0, 1, body(0)), page(2, 1, 1, body(150)), page(3, 2, 2, body(300 - 20)),
             page(4, 3, 3, body(0)), page(5, 4, 3, body(150))]
    out = run(pages)
    assert out[4].original == 1 and out[5].original == 2 and out[4].rule == dup_check.ENCOUNTER_MATCH
    assert not out[1].is_duplicate and not out[3].is_duplicate


def test_an_encounter_with_another_date_of_service_is_not_a_duplicate():
    pages = [page(1, 0, 1, body(0)), page(2, 1, 1, body(150)),
             page(4, 2, 3, body(0), dos=("2024-05-05",)), page(5, 3, 3, body(150), dos=("2024-05-05",))]
    assert not any(o.is_duplicate for o in run(pages).values())


def test_some_pages_matching_is_a_partial_copy_for_review():
    pages = [page(1, 0, 1, body(0)), page(2, 1, 1, body(150)),
             page(4, 2, 3, body(0)), page(5, 3, 3, body(270))]
    out = run(pages)
    assert not any(o.is_duplicate for o in out.values())
    assert out[4].review.startswith(dup_check.PARTIAL) and out[5].review.startswith(dup_check.PARTIAL)


def test_three_copies_of_one_page_go_to_the_llm_and_stay_for_review_without_it():
    out = run([page(1, 0, 1, body(0)), page(2, 1, 2, body(0)), page(3, 2, 3, body(0))])
    assert not any(o.is_duplicate for o in out.values())
    assert all(o.review == f"{dup_check.REPEATED}, 3 pages" for o in out.values())


def test_pages_are_compared_on_one_engine():
    a = UnitPage(page_id=1, position=0, document=1, texts={"azuredocintel": body(0), "docling": body(0)})
    b = UnitPage(page_id=2, position=1, document=2, texts={"docling": body(0)})
    assert dup_check.shared_engine(a, b) == "docling"
    assert dup_check.shared_engine(a, a) == "azuredocintel"


def test_in_order_share():
    assert dup_check.in_order_share(["a", "b", "c"], ["a", "x", "b", "c"]) == 1.0
    assert dup_check.in_order_share(["c", "b", "a"], ["a", "b", "c"]) < 0.5


def _reprint():
    # Visit A: words 0-359 on pages of 120; visit B: the same words broken at 100 / 230, plus a signature line.
    first = [page(1, 0, 1, body(0)), page(2, 1, 1, body(120)), page(3, 2, 1, body(240))]
    filler = [page(10 + k, 3 + k, 10 + k, body(360 - k * 2, n=40)) for k in range(2)]
    again = [page(21, 5, 2, body(0, n=100)), page(22, 6, 2, body(100, n=130)),
             page(23, 7, 2, body(230, n=130, extra=("electronically", "signed", "by", "the", "provider")))]
    return first + filler + again


def test_a_visit_printed_again_with_other_page_breaks_is_found_and_asked_as_one_visit():
    # 2026-12-22 (user: "Duplicate encounters but page match not there"): no page matches its twin, the visit does;
    # 3+ page pairs are one LLM item (DU9) whose answer applies to every page.
    pages = _reprint()
    found = dup_check.plan(pages, {e: [p.texts.get(e, "") for p in pages] for e in dup_check.ENGINES},
                           cfg=dup_check.settings(), image_match=lambda a, b: True)
    edge = next(e for e in found.edges if e.rule == dup_check.ENCOUNTER_TEXT)
    assert [(v.original, v.copy) for v in edge.pairs] == [(1, 21), (2, 22), (3, 23)]
    assert found.asks[21].case == dup_check.DU9 and 22 not in found.asks and 23 not in found.asks
    assert found.encounter_match[21] == found.encounter_match[1] and found.encounter_match[1] > 0.9
    out = run_with(pages, {21: {"json": {"duplicate": "yes", "confidence": 0.95}}})
    assert all(out[pid].is_duplicate and out[pid].rule == dup_check.ENCOUNTER_TEXT for pid in (21, 22, 23))
    assert [out[pid].original for pid in (21, 22, 23)] == [1, 2, 3]
    assert out[21].encounter_match is not None and out[21].page_match is not None
    assert not any(run_with(pages, None)[pid].is_duplicate for pid in (21, 22, 23))  # no LLM answer: no
    no = run_with(pages, {21: {"json": {"duplicate": "no", "confidence": 0.95}}})
    assert not any(no[pid].is_duplicate for pid in (21, 22, 23)) and no[23].decided_by == "llm"


def test_a_progress_note_visit_matching_fully_needs_no_llm_and_under_90_is_none():
    # 2026-12-22 (user: "if the encounter is matching 100% no need of LLM validation. if <90% then [no] match").
    first = [page(1, 0, 1, body(0), page_type="Progress Note"), page(2, 1, 1, body(120), page_type="Progress Note")]
    again = [page(21, 4, 2, body(0), page_type="Progress Note"), page(22, 5, 2, body(120), page_type="Progress Note")]
    out = run_with(first + again, None)
    assert out[21].is_duplicate and out[22].is_duplicate and out[21].decided_by == "code"


def test_a_five_page_visit_is_matched_like_for_like_inside_a_seven_page_one():
    # 2026-12-22 (user: "if one has 7 pages and other 5.. then compare only 5 with 5"): two extra pages do not lower it.
    first = [page(1 + k, k, 1, body(k * 60, n=60)) for k in range(5)]
    cuts = [(0, 50), (50, 70), (120, 60), (180, 60), (240, 60), (300, 50), (350, 50)]
    again = [page(21 + k, 8 + k, 2, body(start, n=n)) for k, (start, n) in enumerate(cuts)]
    filler = [page(10 + k, 5 + k, 10 + k, body(390 - k, n=8)) for k in range(3)]
    pages = first + filler + again
    found = dup_check.plan(pages, {e: [p.texts.get(e, "") for p in pages] for e in dup_check.ENGINES},
                           cfg=dup_check.settings(), image_match=lambda a, b: True)
    edge = next(e for e in found.edges if e.rule == dup_check.ENCOUNTER_TEXT)
    assert edge.match > 0.95 and [v.copy for v in edge.pairs] == [21, 22, 23, 24, 25]
    out = run_with(pages, {21: {"json": {"duplicate": "yes", "confidence": 0.95}}})
    assert all(out[pid].is_duplicate for pid in range(21, 26)) and not out[26].is_duplicate and not out[27].is_duplicate


def run_with(pages, answers):
    texts = {e: [p.texts.get(e, "") for p in pages] for e in dup_check.ENGINES}
    return find_units(pages, texts, image_match=lambda a, b: True, answers=answers)
