"""The duplicate check after continuity (2026-12-23, user: "Duplicates: logic and LLM calls";
modules/continuity/dup_check.py): Cases 1, 4, 2, 3 in that order, the hard blocks and their misread exceptions,
DU1-DU9, and the two layers -- Final (the code alone) and Final (LLM) (Final plus the duplicate LLM's answers)."""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "core-pipeline"))

from modules.continuity import dup_check  # noqa: E402
from modules.continuity.dup_check import UnitPage, decide, plan  # noqa: E402

ALPHABET = "abcdefghijklmnopqrstuvwxyz"


def _letters(i):
    out = ""
    for _ in range(3):
        i, r = divmod(i, len(ALPHABET))
        out += ALPHABET[r]
    return out


WORDS = [f"w{_letters(i)}" for i in range(6000)]  # no digits: a digit is a number (the dates / numbers block)


def body(start, n=300, extra=()):
    words = WORDS[start:start + n]
    # Lines of 40 words (over 150 characters): never read as a repeated header / footer line.
    text = "\n".join(" ".join(words[k:k + 40]) for k in range(0, len(words), 40))
    return text + ("\n" + " ".join(extra) if extra else "")


def page(pid, position, document, text, dos=("2024-03-01",), page_type="Lab Report", **kw):
    kw.setdefault("image", Path(f"/nowhere/{pid}.png"))
    return UnitPage(page_id=pid, position=position, document=document, texts={"docling": text},
                    dos=frozenset(dos), page_number=pid, page_type=page_type, **kw)


def note(pid, position, document, text, **kw):
    return page(pid, position, document, text, page_type="Progress Note", **kw)


def junk(pid, position, text, **kw):
    return page(pid, position, None, text, dos=(), page_type="", junk=True, junk_subtype="Cover Page", **kw)


def texts_of(pages):
    return {e: [p.texts.get(e, "") for p in pages] for e in dup_check.ENGINES}


def make(pages, ink=None):
    return plan(pages, texts_of(pages), cfg=dup_check.settings(), ink=ink or (lambda a, b: 1.0))


def layers(pages, answers=None, ink=None, llm_on=True):
    found = make(pages, ink)
    return found, decide(found), decide(found, answers or {}, llm=True, llm_on=llm_on)


def yes(confidence=0.95):
    return {"json": {"duplicate": "yes", "confidence": confidence, "reason": "same page"}}


def no(confidence=0.95):
    return {"json": {"duplicate": "no", "confidence": confidence, "reason": "other values"}}


def dups(outcomes):
    return {pid: o.original for pid, o in outcomes.items() if o.is_duplicate}


# --- Case 1: whole encounter copy ----------------------------------------------------------------------


def test_a_whole_encounter_copy_is_a_duplicate_in_code():
    pages = [note(1, 0, "A", body(0)), note(2, 1, "A", body(300)),
             note(3, 2, "B", body(0)), note(4, 3, "B", body(300))]
    found, final, with_llm = layers(pages)
    assert dups(final) == {3: 1, 4: 2} and not found.asks
    assert final[3].case == dup_check.CASE1 and final[3].decided_by == "code"
    assert dups(with_llm) == dups(final)


def test_one_pair_under_098_goes_to_case_4_near_copy_and_the_llm_decides_the_whole_encounter():
    pages = [note(1, 0, "A", body(0)), note(2, 1, "A", body(300)),
             note(3, 2, "B", body(0)), note(4, 3, "B", body(300, 290) + "\n" + body(2000, 10))]
    found, final, with_llm = layers(pages, {3: yes()})
    ask = found.asks[3]
    assert ask.case == dup_check.DU1 and ask.edge.case == dup_check.SHAPE_NEAR
    assert dups(final) == {}  # the code says No for every dicey pair
    assert dups(with_llm) == {3: 1, 4: 2} and with_llm[4].case == dup_check.DU1 and with_llm[4].decided_by == "llm"


def test_encounters_with_different_final_dos_are_never_duplicates():
    pages = [note(1, 0, "A", body(0)), note(2, 1, "A", body(300)),
             note(3, 2, "B", body(0), dos=("2024-05-05",)), note(4, 3, "B", body(300), dos=("2024-05-05",))]
    found, final, _ = layers(pages)
    assert dups(final) == {} and not found.asks


def test_a_missing_final_dos_goes_to_case_4_not_code():
    pages = [note(1, 0, "A", body(0)), note(2, 1, "A", body(300)),
             note(3, 2, "B", body(0), dos=()), note(4, 3, "B", body(300), dos=())]
    found, final, _ = layers(pages)
    assert dups(final) == {} and found.asks[3].case in (dup_check.DU1, dup_check.DU2)


def test_an_encounter_matching_two_others_is_not_decided_in_code():
    pages = [note(1, 0, "A", body(0)), note(2, 1, "A", body(300)),
             note(3, 2, "B", body(0)), note(4, 3, "B", body(300)),
             note(5, 4, "C", body(0)), note(6, 5, "C", body(300))]
    found, final, with_llm = layers(pages, {3: yes(), 5: yes()})
    assert dups(final) == {}
    assert found.asks[5].edge.candidates  # the item lists the other candidate
    # A chain of three copies points every copy to the first original.
    assert dups(with_llm) == {3: 1, 4: 2, 5: 1, 6: 2}


def test_a_progress_note_page_at_100_percent_stays_no():
    """A page inside a multi-page Progress Note is never matched on its own, even at 100%."""
    pages = [note(1, 0, "A", body(0)), note(2, 1, "A", body(300)),
             note(3, 2, "B", body(1000)), note(4, 3, "B", body(300))]
    found, final, _ = layers(pages)
    assert dups(final) == {} and not found.asks


# --- Case 4: contained -------------------------------------------------------------------------------


def test_a_reflowed_reprint_goes_to_the_llm_and_its_answer_applies_to_every_page():
    words = WORDS[0:900]
    a = [" ".join(words[0:300]), " ".join(words[300:600]), " ".join(words[600:900])]
    b = [" ".join(words[0:200]), " ".join(words[200:450]), " ".join(words[450:700]), " ".join(words[700:900])]
    pages = [note(i + 1, i, "A", t) for i, t in enumerate(a)] + [note(10 + i, 3 + i, "B", t) for i, t in enumerate(b)]
    found, final, with_llm = layers(pages, {10: yes(0.92)})
    ask = found.asks[10]
    assert ask.case == dup_check.DU2 and ask.edge.case == dup_check.SHAPE_REPRINT and ask.edge.match >= 0.90
    assert dups(final) == {}
    assert set(dups(with_llm)) == {10, 11, 12, 13} and with_llm[10].original == 1 and with_llm[13].original == 3
    assert with_llm[10].confidence == 0.92


def test_an_encounter_inside_a_longer_one_is_4a():
    pages = [note(1, 0, "A", body(0)), note(2, 1, "A", body(300)), note(3, 2, "A", body(600)),
             note(4, 3, "A", body(900)), note(5, 4, "B", body(0)), note(6, 5, "B", body(300))]
    found, _, _ = layers(pages)
    edge = found.asks[5].edge
    assert edge.case == dup_check.SHAPE_CONTAINED and edge.original == "A"


def test_a_partial_run_goes_to_the_llm_as_du3():
    pages = [note(1, 0, "A", body(0)), note(2, 1, "A", body(300)), note(3, 2, "A", body(600)),
             note(4, 3, "A", body(900)), note(5, 4, "A", body(1200)),
             note(6, 5, "B", body(3000)), note(7, 6, "B", body(300)), note(8, 7, "B", body(600)),
             note(9, 8, "B", body(3600)), note(10, 9, "B", body(3900))]
    found, final, with_llm = layers(pages, {7: yes()})
    ask = found.asks[7]
    assert ask.case == dup_check.DU3 and [t[1] for t in ask.targets] == [7, 8]
    assert dups(final) == {} and dups(with_llm) == {7: 2, 8: 3}


def test_a_group_score_under_090_is_no_and_not_paired_page_by_page():
    pages = [note(1, 0, "A", body(0)), note(2, 1, "A", body(300)), note(3, 2, "A", body(600)),
             note(4, 3, "B", body(3000)), note(5, 4, "B", body(300)), note(6, 5, "B", body(4000))]
    found, final, _ = layers(pages)
    assert dups(final) == {} and not found.asks


def test_a_loose_page_inside_an_encounter_page_goes_to_du6():
    pages = [note(1, 0, "A", body(0, 300)), note(2, 1, "A", body(300)),
             page(3, 2, "S", body(0, 290))]
    found, final, _ = layers(pages)
    assert found.asks[3].case == dup_check.DU6 and found.asks[3].targets[0][0] == 1 and dups(final) == {}


# --- Case 2: standalone pages ------------------------------------------------------------------------


def test_a_standalone_page_at_100_percent_is_a_duplicate_in_code():
    pages = [page(1, 0, "A", body(0)), page(2, 1, "B", body(2000)), page(3, 2, "C", body(0))]
    found, final, _ = layers(pages)
    assert dups(final) == {3: 1} and final[3].case == dup_check.CASE2 and not found.asks


def test_a_standalone_near_match_goes_to_du4_and_only_final_llm_takes_the_answer():
    pages = [page(1, 0, "A", body(0)), page(2, 1, "B", body(0, 296) + "\n" + body(2000, 4))]
    found, final, with_llm = layers(pages, {2: yes()})
    assert found.asks[2].case == dup_check.DU4
    assert dups(final) == {} and dups(with_llm) == {2: 1}
    _, _, said_no = layers(pages, {2: no()})
    assert not said_no[2].is_duplicate and said_no[2].decided_by == "llm" and said_no[2].case == dup_check.DU4


def test_an_answer_under_090_leaves_final_llm_as_final():
    pages = [page(1, 0, "A", body(0)), page(2, 1, "B", body(0, 296) + "\n" + body(2000, 4))]
    _, final, with_llm = layers(pages, {2: yes(0.85)})
    assert dups(final) == dups(with_llm) == {}


def test_a_short_page_at_100_percent_needs_a_duplicate_before_it():
    cover = body(5000, 40)
    alone = [page(1, 0, "A", cover), page(2, 1, "B", body(2000)), page(3, 2, "C", cover)]
    found, final, _ = layers(alone)
    assert dups(final) == {} and 3 not in found.asks
    after_dup = [page(1, 0, "A", cover), page(2, 1, "B", body(2000)), page(3, 2, "C", body(2000)), page(4, 3, "D", cover)]
    found, final, with_llm = layers(after_dup, {4: yes()})
    assert dups(final) == {3: 2}  # the short page is never a duplicate in code
    assert found.asks[4].case == dup_check.DU4 and dups(with_llm) == {3: 2, 4: 1}


def test_a_short_visual_page_matching_100_percent_in_text_and_ink_is_a_duplicate_in_code():
    """2026-12-23 (user): a Visual page at 100% text with its ink 0.90+ needs no previous duplicate or LLM."""
    chart = body(5000, 40)
    pages = [page(1, 0, "A", chart, visual=True, needs_image=True), page(2, 1, "B", body(2000)),
             page(3, 2, "C", chart, visual=True, needs_image=True)]
    found, final, _ = layers(pages, ink=lambda a, b: 0.95)
    assert dups(final) == {3: 1} and not found.asks
    found, final, _ = layers(pages, ink=lambda a, b: 0.5)  # the images differ: never
    assert dups(final) == {} and not found.asks
    junk_pages = [junk(1, 0, chart, visual=True), page(2, 1, "B", body(2000)), junk(3, 2, chart, visual=True)]
    _, final, _ = layers(junk_pages, ink=lambda a, b: 0.95)
    assert dups(final) == {3: 1} and final[3].case == dup_check.CASE3


def test_three_standalone_pages_matching_each_other_are_one_du8_item():
    near = body(0, 296) + "\n" + body(2000, 4)
    pages = [page(1, 0, "A", body(0)), page(2, 1, "B", near), page(3, 2, "C", near)]
    found, final, with_llm = layers(pages, {3: {"json": {"copies": [{"page": "B", "copy_of": "A"},
                                                                     {"page": "C", "copy_of": "A"}],
                                                          "confidence": 0.93}}})
    assert found.asks[3].case == dup_check.DU8 and found.asks[3].group == [1, 2, 3]
    assert dups(final) == {3: 2}  # B-C at 100% is sure in code
    assert dups(with_llm) == {2: 1, 3: 1}


def test_a_copy_matching_two_pages_picks_the_higher_score_then_the_earlier():
    pages = [page(1, 0, "A", body(0)), page(2, 1, "B", body(0)), page(3, 2, "C", body(0))]
    _, final, _ = layers(pages)
    assert dups(final) == {2: 1, 3: 1}


# --- Case 3: junk repeats ----------------------------------------------------------------------------


def test_a_junk_page_repeating_a_junk_page_is_a_duplicate_and_stays_junk():
    pages = [junk(1, 0, body(0, 200)), page(2, 1, "B", body(2000)), junk(3, 2, body(0, 200))]
    _, final, _ = layers(pages)
    assert dups(final) == {3: 1} and final[3].case == dup_check.CASE3 and not final[3].becomes_junk


def test_a_main_page_copying_a_junk_page_becomes_junk():
    pages = [junk(1, 0, body(0, 200)), page(2, 1, "B", body(0, 200))]
    _, final, _ = layers(pages)
    assert dups(final) == {2: 1} and final[2].becomes_junk and final[2].junk_subtype == "Cover Page"


def test_a_near_junk_repeat_goes_to_du5_with_the_previous_page():
    pages = [junk(1, 0, body(0, 200)), page(2, 1, "B", body(2000)),
             junk(3, 2, body(0, 195) + "\n" + body(4000, 5))]
    found, final, _ = layers(pages)
    assert found.asks[3].case == dup_check.DU5 and found.asks[3].prev == 2 and dups(final) == {}


def test_a_short_cover_page_after_a_page_that_is_not_a_duplicate_is_no():
    cover = body(5000, 30)
    pages = [junk(1, 0, cover), page(2, 1, "B", body(2000)), junk(3, 2, cover)]
    found, final, _ = layers(pages)
    assert dups(final) == {} and 3 not in found.asks


def test_a_short_cover_page_after_a_duplicate_goes_to_du5():
    cover = body(5000, 30)
    pages = [junk(1, 0, cover), page(2, 1, "B", body(2000)), page(3, 2, "C", body(2000)), junk(4, 3, cover)]
    found, final, _ = layers(pages)
    assert found.asks[4].case == dup_check.DU5 and dups(final) == {3: 2}


# --- DU9 and the hard blocks ---------------------------------------------------------------------------


def test_a_page_repeated_inside_its_own_encounter_goes_to_du9():
    pages = [note(1, 0, "A", body(0)), note(2, 1, "A", body(300)), note(3, 2, "A", body(300))]
    found, final, with_llm = layers(pages, {3: yes()})
    ask = found.asks[3]
    assert ask.case == dup_check.DU9 and ask.first == 1 and dups(final) == {} and dups(with_llm) == {3: 2}


def _pair(extra_a=(), extra_b=(), **kw):
    a_kw = {k[:-2]: v for k, v in kw.items() if k.endswith("_a")}
    b_kw = {k[:-2]: v for k, v in kw.items() if k.endswith("_b")}
    return [page(1, 0, "A", body(0, extra=extra_a), **a_kw), page(2, 1, "B", body(0, extra=extra_b), **b_kw)]


def test_a_differing_number_blocks_and_a_misread_one_goes_to_du7():
    found, final, _ = layers(_pair(("12345",), ("99999",)))
    assert dups(final) == {} and not found.asks
    found, final, _ = layers(_pair(("12345",), ("12346",)))
    assert found.asks[2].case == dup_check.DU7 and dups(final) == {}


def test_signature_block_and_a_signer_misread():
    found, final, _ = layers(_pair(signed_a=True, signed_b=False))
    assert dups(final) == {} and not found.asks and final[2].label == "copy"  # "Copy of N" pointer, scored No
    found, _, _ = layers(_pair(signed_a=True, signed_b=True, signature_a=("drsmith", "jan"),
                               signature_b=("drsmitj", "jan")))
    assert found.asks[2].case == dup_check.DU7


def test_a_differing_provider_is_never_sent():
    found, final, _ = layers(_pair(provider_a="drone", provider_b="drtwo"))
    assert dups(final) == {} and not found.asks


def test_the_length_block():
    pages = [page(1, 0, "A", body(0, 300)), page(2, 1, "B", body(0, 300) + "\n" + body(3000, 40))]
    found, final, _ = layers(pages)
    assert dups(final) == {} and not found.asks


def test_the_image_block_and_its_misread_band():
    short = [page(1, 0, "A", body(5000, 120), needs_image=True), page(2, 1, "B", body(5000, 120), needs_image=True)]
    found, final, _ = layers(short, ink=lambda a, b: 0.5)
    assert dups(final) == {} and not found.asks
    found, final, _ = layers(short, ink=lambda a, b: 0.8)
    assert found.asks[2].case == dup_check.DU7 and dups(final) == {}


def test_the_same_image_hash_with_other_text_goes_to_du7():
    pages = [page(1, 0, "A", body(0), image_sha="abc"),
             page(2, 1, "B", body(0, 296) + "\n" + body(2000, 4), image_sha="abc")]
    found, _, _ = layers(pages)
    assert found.asks[2].case == dup_check.DU7


def test_the_same_scan_with_different_final_dos_is_never_a_duplicate():
    pages = [page(1, 0, "A", body(0), image_sha="abc"), page(2, 1, "B", body(0), image_sha="abc", dos=("2024-09-09",))]
    found, final, _ = layers(pages)
    assert dups(final) == {} and not found.asks


# --- the two layers and the confidence ----------------------------------------------------------------


def test_the_llm_never_changes_final_and_with_the_llm_off_final_llm_equals_final():
    pages = [page(1, 0, "A", body(0)), page(2, 1, "B", body(0, 296) + "\n" + body(2000, 4)),
             page(3, 2, "C", body(1000)), page(4, 3, "D", body(1000))]
    found, final, with_llm = layers(pages, {2: yes()})
    assert dups(final) == {4: 3} and dups(with_llm) == {2: 1, 4: 3}
    _, final_off, off = layers(pages, {2: yes()}, llm_on=False)
    assert dups(off) == dups(final_off) == dups(final)
    assert off[2].decided_by == dup_check.LLM_OFF
    layer = dup_check.llm_layer(final_off, off, found, False)
    assert layer[2]["decided_by"] == dup_check.LLM_OFF
    layer = dup_check.llm_layer(final, with_llm, found, True, {1: {"page_name": "1.png", "page_number": 1}})
    assert layer[2]["duplicate"] and layer[2]["original"] == 1 and layer[2]["original_page_name"] == "1.png"
    assert 4 not in layer  # a code Yes the LLM never saw is Final's


def test_confidence_distance_reverse_and_floor():
    cfg = dup_check.settings()
    filler = [page(10 + i, 1 + i, f"F{i}", body(100 * (i + 10), 120)) for i in range(20)]
    pages = [page(1, 0, "A", body(0))] + filler + [page(2, 21, "B", body(0))]
    _, final, _ = layers(pages)
    # 21 pages apart: 1 - 0.005 x 16 = 0.92
    assert final[2].original == 1 and final[2].confidence == round(1.0 * (1 - cfg["per_page"] * 16), 4)


def test_an_earlier_page_made_the_copy_of_a_later_one_is_scaled_by_reverse():
    pages = [note(1, 0, "A", body(0)), note(2, 1, "A", body(300)),
             note(3, 2, "B", body(0)), note(4, 3, "B", body(300))]
    for p in pages:  # B reads clearly better (OCR match 0.10+ higher): the original
        p.match_rate = 0.95 if p.document == "B" else 0.70
    _, final, _ = layers(pages)
    assert dups(final) == {1: 3, 2: 4} and final[1].confidence == dup_check.settings()["reverse"]


def test_llm_items_carry_scores_and_images_never_text():
    pages = [junk(1, 0, body(0, 200)), page(2, 1, "B", body(2000)),
             junk(3, 2, body(0, 195) + "\n" + body(4000, 5))]
    found = make(pages)
    items = dup_check.llm_items(found, page_number=lambda pid: pid, dos_text=lambda pid: "2024-03-01")
    item = next(i for i in items if i.page_id == 3)
    assert set(item.images) == {"a", "b", "prev"}
    facts = item.facts[dup_check.SCENARIOS[dup_check.DU5]]
    assert facts["prev_page"] == 2 and facts["short"] == "no"
    assert not any(WORDS[0] in str(v) for v in facts.values())


def test_every_du_case_has_its_scenario():
    from modules.llm_assist import scenarios as sc

    for case, sid in dup_check.SCENARIOS.items():
        assert sc.scenario(sid)["case"] == case and sc.scenario(sid)["call_group"] == dup_check.GROUP


def test_a_copy_further_than_the_duplicate_range_is_never_paired():
    """2026-12-23 (user): never more than max(50 pages, 10% of the chart) apart."""
    def chart_of(n, gap):
        filler = [page(10 + i, 1 + i, f"F{i}", body(100 * (i + 10), 120)) for i in range(n - 2)]
        a = page(1, 0, "A", body(0))
        b = page(2, gap, "B", body(0))
        b.page_number, a.page_number = gap + 1, 1
        for i, f in enumerate(filler):
            f.page_number = i + 2 if i + 2 < gap + 1 else i + 3
        return [a] + filler + [b]

    # 100 pages: range 50.  51 pages apart: never; 50 apart: a duplicate.
    _, final, _ = layers(chart_of(100, 51))
    assert dups(final) == {}
    _, final, _ = layers(chart_of(100, 50))
    assert dups(final) == {2: 1}
    # 800 pages: range 80 (10%).  70 apart: a duplicate.
    found = make(chart_of(100, 70))
    assert dups(decide(found)) == {}
    found = plan(chart_of(100, 70), texts_of(chart_of(100, 70)), cfg=dup_check.settings(),
                 ink=lambda a, b: 1.0, chart_pages=800)
    assert dups(decide(found)) == {2: 1}
