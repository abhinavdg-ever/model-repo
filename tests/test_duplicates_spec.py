"""Duplicates: logic and LLM calls (2026-12-19, user's spec): R1-R7, blocks 1-6, E1-E9, the LLM cases DU1-DU6,
the OCR fold, hash pairs and the distance factor. Made-up text only; no database, no images, no LLM call."""
from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "core-pipeline"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from modules.blank_junk import dup_rules  # noqa: E402
from modules.continuity import dup_check  # noqa: E402
from modules.continuity.dup_check import UnitPage, find_units, plan  # noqa: E402

ALPHABET = "abcdefghjkmnpqrtuvwxyz"  # no i / l / o / s: the OCR fold would merge words


def _letters(i):
    out = ""
    for _ in range(3):
        i, r = divmod(i, len(ALPHABET))
        out += ALPHABET[r]
    return out


WORDS = [f"w{_letters(i)}" for i in range(400)]  # no digits: a digit is a number (block 1)


def body(start, n=300, extra=(), swap=None):
    words = WORDS[start:start + n]
    if swap:
        words = [swap[1] if w == swap[0] else w for w in words]
    # Lines of 40 words (over 150 characters): never read as a repeated header / footer line.
    text = "\n".join(" ".join(words[k:k + 40]) for k in range(0, len(words), 40))
    return text + ("\n" + " ".join(extra) if extra else "")


def page(pid, position, document, text, dos=("2024-03-01",), **kw):
    kw.setdefault("image", Path(f"/nowhere/{pid}.png"))
    return UnitPage(page_id=pid, position=position, document=document, texts={"docling": text},
                    dos=frozenset(dos), page_number=pid, **kw)


def texts_of(pages):
    return {e: [p.texts.get(e, "") for p in pages] for e in dup_check.ENGINES}


def run(pages, answers=None, ink=None):
    return find_units(pages, texts_of(pages), answers=answers, ink=ink or (lambda a, b: 1.0))


def asks(pages, ink=None):
    return plan(pages, texts_of(pages), cfg=dup_check.settings(), ink=ink or (lambda a, b: 1.0)).asks


def yes(confidence=0.95):
    return {"json": {"duplicate": "yes", "confidence": confidence, "reason": "same page"}}


def no(confidence=0.95):
    return {"json": {"duplicate": "no", "confidence": confidence, "reason": "differs"}}


# --- text, score, fold ---------------------------------------------------------------------------


def test_the_ocr_fold_makes_misread_characters_the_same():
    a, b = dup_rules.folded("dated 2O24 room l0 S5 B8"), dup_rules.folded("dated 2024 room 10 55 88")
    assert a.tokens == b.tokens
    assert a.numeric("lo")  # "10" was read: still a number for block 1


def test_the_score_is_on_word_3_grams():
    a, b = dup_rules.folded("a b c d e f"), dup_rules.folded("a b c f e d")
    assert dup_rules.word_share(a, b) == 1.0 and dup_rules.gram_score(a, b) < 0.5  # order counts


def test_misread_only_and_edits():
    assert dup_rules.misread_only(["2024"], ["2025"], 2)
    assert not dup_rules.misread_only(["2024"], ["1987"], 2)
    assert dup_rules.edits("kitten", "sitting", 5) == 3


def test_the_distance_factor():
    cfg = dup_check.settings()
    assert dup_rules.distance_factor(5, cfg) == 1.0
    assert abs(dup_rules.distance_factor(25, cfg) - 0.90) < 1e-9
    assert dup_rules.distance_factor(400, cfg) == 0.80


# --- the code's rules ----------------------------------------------------------------------------


def test_r5_a_sure_pair_is_decided_in_code():
    """With no LLM answer the rules' yes stands."""
    out = run([page(1, 0, 1, body(0)), page(2, 1, 2, body(0))])[2]
    assert out.is_duplicate and out.rule == "R5" and out.decided_by == "code" and out.confidence == 1.0


def test_du7_every_sure_duplicate_is_verified_by_the_llm():
    """2026-12-21 (user: "Any identified duplicates go to LLM for verification")."""
    pages = [page(1, 0, 1, body(0)), page(2, 1, 2, body(0))]
    assert asks(pages)[2].case == dup_check.DU7
    said_no = run(pages, {2: no(0.95)})[2]
    assert not said_no.is_duplicate and said_no.decided_by == "llm"
    said_yes = run(pages, {2: yes(0.95)})[2]
    assert said_yes.is_duplicate and said_yes.decided_by == "llm"


def test_r1_a_short_standalone_page_never_but_pages_of_an_encounter_do():
    assert not run([page(1, 0, 1, body(0, n=90)), page(2, 1, 2, body(0, n=90))])[2].is_duplicate
    # E4: a page repeated inside its own encounter is no longer a duplicate (2026-12-21, user: "middle of encounter
    # dont start marking duplicates")
    out = run([page(1, 0, 1, body(0, n=60)), page(2, 1, 1, body(100, n=80)), page(3, 2, 1, body(100, n=80)),
               page(4, 3, 1, body(250, n=60))])
    assert not out[3].is_duplicate and not out[2].is_duplicate


def test_r3_r6_clear_non_pairs():
    out = run([page(1, 0, 1, body(0)), page(2, 1, 2, body(50))])
    assert not out[2].is_duplicate and out[2].closest["rule"] in ("R3", "R6")


def test_e6_a_list_repeated_inside_one_note_is_not_a_duplicate():
    pages = [page(1, 0, 1, body(0, n=200)), page(2, 1, 1, body(300, n=60, extra=WORDS[0:40]))]
    assert not any(o.is_duplicate for o in run(pages).values())


def test_containment_the_longer_is_the_original():
    out = run([page(1, 0, 1, body(0, n=280)), page(2, 1, 2, body(0, n=300))])  # 93% (90%+: 2026-12-20)
    assert out[1].is_duplicate and out[1].original == 2 and out[1].rule == dup_check.CONTAINMENT


# --- hard blocks ---------------------------------------------------------------------------------


def test_block_1_a_differing_number_and_block_2_a_signer():
    numbers = run([page(1, 0, 1, body(0, extra=["2024"])), page(2, 1, 2, body(0, extra=["1987"]))])
    assert not numbers[2].is_duplicate and "dates and numbers" in numbers[2].closest["blocked_by"]
    signer = run([page(1, 0, 1, body(0), signed=True, signature=("peterhale", "2024-03-01")),
                  page(2, 1, 2, body(0), signed=True, signature=("annasmithson", "2024-03-01"))])
    assert not signer[2].is_duplicate and signer[2].label != "copy"  # the LLM's question (DU7); no answer -> No


def test_block_4_ink_and_block_6_header_provider():
    form = [page(1, 0, 1, body(0), needs_image=True), page(2, 1, 2, body(0), needs_image=True)]
    assert not run(form, ink=lambda a, b: 0.5)[2].is_duplicate
    provider = run([page(1, 0, 1, body(0), provider="drlee"), page(2, 1, 2, body(0), provider="drkhan")])
    assert not provider[2].is_duplicate and provider[2].label != "copy" and "provider" in provider[2].closest["blocked_by"]


def test_block_5_e9_other_final_dos_never_pairs_not_even_on_the_image_hash():
    pages = [page(1, 0, 1, body(0), image_sha="abc"), page(2, 1, 2, body(0), image_sha="abc", dos=("2024-04-04",))]
    out = run(pages)
    assert not out[2].is_duplicate and out[2].label != "copy"


def test_the_same_scan_is_a_sure_pair():
    out = run([page(1, 0, 1, body(0), image_sha="abc"), page(2, 1, 2, body(200, n=150), image_sha="abc")])
    assert out[2].is_duplicate and out[2].rule == dup_check.SAME_SCAN


# --- the LLM cases -------------------------------------------------------------------------------


def test_du1_a_misread_number_goes_to_the_llm():
    pages = [page(1, 0, 1, body(0, extra=["2024"])), page(2, 1, 2, body(0, extra=["2025"]))]
    assert asks(pages)[2].case == dup_check.DU1
    assert not run(pages)[2].is_duplicate  # LLM off: No
    out = run(pages, {2: yes(0.93)})[2]
    assert out.is_duplicate and out.decided_by == "llm" and out.case == dup_check.DU1 and out.confidence == 0.93


def test_du2_partial_ink_overlap_goes_to_the_llm():
    pages = [page(1, 0, 1, body(0), needs_image=True), page(2, 1, 2, body(0), needs_image=True)]
    assert asks(pages, ink=lambda a, b: 0.8)[2].case == dup_check.DU2


def test_du3_a_near_match_and_the_llm_threshold():
    pages = [page(1, 0, 1, body(0)), page(2, 1, 2, body(0, swap=(WORDS[150], "wzzzz")))]
    assert asks(pages)[2].case == dup_check.DU3
    assert not run(pages, {2: yes(0.80)})[2].is_duplicate  # under 0.90: No
    assert run(pages, {2: yes(0.95)})[2].is_duplicate
    said_no = run(pages, {2: no(0.97)})[2]
    assert not said_no.is_duplicate and said_no.decided_by == "llm" and said_no.confidence == 0.97


def test_du4_containment_with_one_number_missing():
    pages = [page(1, 0, 1, body(0, n=290, extra=["77"])), page(2, 1, 2, body(0, n=300))]
    found = asks(pages)
    assert found[1].case == dup_check.DU4 and found[1].verdict.original == 2


def test_du5_a_group_the_llm_sorts_out():
    pages = [page(1, 0, 1, body(0)), page(2, 1, 2, body(0)), page(3, 2, 3, body(0))]
    assert asks(pages)[3].case == dup_check.DU5
    answer = {3: {"json": {"copies": [{"page": "B", "copy_of": "A"}, {"page": "C", "copy_of": "A"}],
                           "own_pages": [], "confidence": 0.95, "reason": "x"}}}
    out = run(pages, answer)
    assert out[2].original == 1 and out[3].original == 1 and not out[1].is_duplicate


def test_e3_du6_pages_leave_only_on_the_llm_yes():
    pages = [page(1, 0, 1, body(0)), page(2, 1, 1, body(150, n=200)),
             page(4, 2, 3, body(0)), page(5, 3, 3, body(270, n=120))]
    assert asks(pages)[4].case == dup_check.DU6
    assert not run(pages)[4].is_duplicate
    out = run(pages, {4: yes()})
    assert out[4].is_duplicate and out[4].original == 1 and not out[5].is_duplicate


# --- encounters ----------------------------------------------------------------------------------


def test_e1_all_or_nothing():
    a, b = body(0), body(100, swap=(WORDS[250], "wzzzz"))
    pages = [page(1, 0, 1, a), page(2, 1, 1, body(100)), page(3, 2, 2, a), page(4, 3, 2, b)]
    assert not any(o.is_duplicate for o in run(pages, {4: no()}).values())  # one pair No: the encounter stays
    out = run(pages, {4: yes()})
    assert out[3].original == 1 and out[4].original == 2 and out[3].rule == dup_check.ENCOUNTER_MATCH


def test_e2_a_shorter_print_inside_a_longer_one():
    pages = [page(1, 0, 1, body(0, n=200)), page(2, 1, 1, body(200, n=150)),
             page(3, 2, 2, body(0, n=200)), page(4, 3, 2, body(200, n=150)), page(5, 4, 2, body(350, n=50))]
    out = run(pages)
    assert out[1].original == 3 and out[2].original == 4 and out[1].rule == dup_check.ENCOUNTER_CONTAINMENT


def test_e8_same_template_another_visit():
    pages = [page(1, 0, 1, body(0)), page(2, 1, 1, body(100)),
             page(3, 2, 2, body(0), dos=("2024-06-01",)), page(4, 3, 2, body(100), dos=("2024-06-01",))]
    assert not any(o.is_duplicate for o in run(pages).values())


def test_the_copy_that_reads_better_is_the_original():
    out = run([page(1, 0, 1, body(0), readable=False), page(2, 1, 2, body(0), readable=True)])
    assert out[1].is_duplicate and out[1].original == 2 and not out[2].is_duplicate


# --- the call ------------------------------------------------------------------------------------


def test_llm_items_send_both_images_and_facts_without_text():
    pages = [page(1, 0, 1, body(0, extra=["2024"])), page(2, 1, 2, body(0, extra=["2025"]))]
    found = plan(pages, texts_of(pages), cfg=dup_check.settings(), ink=lambda a, b: 1.0)
    items = dup_check.llm_items(found, page_number=lambda pid: pid, dos_text=lambda pid: "2024-03-01")
    assert len(items) == 1 and set(items[0].images) == {"a", "b"} and items[0].text is None
    facts = items[0].facts["dup.block_misread"]
    assert facts["block"] == "dates and numbers" and facts["diffs"] == "2024, 2025" and WORDS[1] not in str(facts)

    from modules.llm_assist import batch

    block = batch.item_block(items[0], {(items[0].key, "a"): 1, (items[0].key, "b"): 2})
    assert re.search(r"IMAGE: 1, 2\s*$", block)


def test_an_encounter_matching_two_others_is_not_a_duplicate_and_not_flagged():
    pages = []
    for k in range(3):
        pages += [page(10 * k + 1, 2 * k, k, body(0)), page(10 * k + 2, 2 * k + 1, k, body(100))]
    out = run(pages)
    assert not any(o.is_duplicate or o.review for o in out.values())


def test_a_far_shorter_contained_page_is_no_duplicate():
    """2026-12-20 (user: "short page should be minimum 90% of long page"; "below it is not a duplicate"): no LLM."""
    pages = [page(1, 0, 1, body(0, n=200)), page(2, 1, 2, body(0, n=300))]
    assert not run(pages)[1].is_duplicate
    assert 1 not in asks(pages)


def test_a_short_page_with_a_100_percent_match_follows_the_page_before_else_the_llm():
    """2026-12-21 (user: "Short page with 100% match - check if previous page is duplicate if it is mark it as duplicate
    also. else no and send to LLM")."""
    short = " ".join(WORDS[:40])
    pages = [page(1, 0, 1, short), page(2, 1, 2, body(0)), page(3, 2, 3, short)]
    assert asks(pages)[3].case == dup_check.DU7
    assert not run(pages)[3].is_duplicate  # page 2 is no duplicate, no LLM answer: No
    out = run(pages, {3: yes(0.95)})[3]
    assert out.is_duplicate and out.decided_by == "llm" and out.original == 1
    # the page before is a duplicate: the short page is one too, in code
    pages = [page(1, 0, 1, short), page(2, 1, 2, body(0)), page(4, 2, 4, body(0)), page(3, 3, 3, short)]
    out = run(pages)
    assert out[4].is_duplicate and out[3].is_duplicate and out[3].decided_by == "code"


def test_copy_of_n_is_on_one_page_of_a_pair_only():
    """2026-12-21 (user: "For partial both were shown"): a containment pair whose shorter page comes first."""
    long = body(0, n=200)
    short = " ".join(long.split()[:185])
    pages = [page(1, 0, 1, short), page(2, 1, 2, long)]
    out = run(pages, {1: no(0.97), 2: no(0.97)})
    assert not (out[1].label == "copy" and out[2].label == "copy")


def test_an_earlier_page_duplicate_of_a_later_one_has_lower_confidence():
    """2026-12-21 (user: "if an earlier page duplicate of latter then reduce confidence"): the later page reads
    better, so the earlier is the duplicate, at 0.80 of the confidence."""
    out = run([page(1, 0, 1, body(0), readable=False, match_rate=0.5), page(2, 1, 2, body(0), readable=True, match_rate=0.99)])
    assert out[1].is_duplicate and out[1].original == 2 and out[1].confidence == dup_check.BACKWARD_FACTOR
    assert not out[2].is_duplicate


def test_a_page_in_the_middle_of_a_progress_note_is_never_a_page_level_duplicate():
    """2026-12-21 (user: "Middle of progress note never marked duplicate")."""
    pn = dict(page_type="Progress Note")
    pages = [page(1, 0, 1, body(0), **pn), page(2, 1, 1, body(150), **pn), page(3, 2, 1, body(150), **pn),
             page(4, 3, 1, body(300), **pn)]
    out = run(pages)
    assert not out[2].is_duplicate and not out[3].is_duplicate


def test_a_duplicate_run_inside_an_encounter_starts_at_its_first_page():
    """2026-12-21 (user: "middle of encounter dont start marking duplicates"): a partial-encounter match from the
    middle, even with the LLM's yes, is undone."""
    pages = [page(1, 0, 1, body(0)), page(2, 1, 1, body(150)), page(3, 2, 1, body(300 - 20)),
             page(4, 3, 2, body(600)), page(5, 4, 2, body(150)), page(6, 5, 2, body(300 - 20))]
    out = run(pages, {5: yes(0.97), 6: yes(0.97)})
    assert not out[5].is_duplicate and not out[6].is_duplicate


def test_every_main_page_is_compared_with_every_other():
    """2026-12-21 (user: "first page and 15 page of a chart not compared"): an encounter's first page and a standalone
    page far apart, a near match -> the LLM."""
    pages = [page(1, 0, 1, body(0)), page(2, 1, 1, body(150))] + \
        [page(10 + k, 2 + k, 10 + k, body(400 + 150 * k)) for k in range(12)] + \
        [page(30, 14, 30, body(0, swap=(WORDS[150], "wzzzz")))]
    found = asks(pages)
    assert 30 in found and found[30].verdict.original == 1
