# Duplicates: logic and LLM calls

As built on 2026-12-23 from the user's spec "Duplicates: logic and LLM calls". Code:
`core-pipeline/modules/continuity/dup_check.py` (the cases, the two layers, the LLM items),
`modules/blank_junk/dup_rules.py` (body text, OCR fold, page score, misread test, distance factor, ink),
`modules/continuity/dup_stage.py` (the stage), `modules/llm_assist/final_stage.py` (`take_llm_original`: Final
(LLM)'s duplicates). Thresholds: `resources/canon/blank_junk_context_canon.json` → `duplicate_logic`. Prompts:
`resources/canon/llm_scenarios.json` `dup.*` (call group 9).

A page is a duplicate in one of four cases: a whole encounter copied, a standalone page repeated, a junk page
repeated, or an encounter or run of pages contained in another. Code decides the sure cases and writes Final;
the duplicate LLM decides the rest and writes only Final (LLM).

## Where it runs

Its own stage, `duplicates`, after continuity and before `imaging_final`, so every page has its encounter and its
Final DOS. **One decider**: the blank / junk passes compare nothing (the old exact-within-3-pages checks, Rules A /
B and Review Conflict are removed; `DUPLICATE_CHECK_AT` is no longer read).

- **Text:** body only. Header and footer lines repeated on 3+ pages, print stamps and "Page x of y" are removed;
  OCR misreads are folded (0/O, 1/l/I, 5/S, 8/B). The score reads Docling, else the first engine both pages have.
- **Page score:** word 3-gram overlap counted over the longer page (0-1); 1.00 = the same body.
- **Group score:** for encounters, the share of the shorter encounter's stream 5-grams found in order in the longer.
- **Short page:** 100 body words or fewer.
- **Previous page:** the nearest earlier page that is not Blank.
- **Range (2026-12-23, user):** a copy and its original are never more than 50 pages or 10% of the chart apart,
  whichever is larger (chart page numbers; encounters first page to first page). Canon `range_pages`, `range_pct`.
- **Order:** Case 1, then Case 4, then Case 2, then Case 3. A page already paired by an earlier case is not tested
  again.
- **Candidates:** pages are paired from a 3-gram index (a 3-gram on more than 50 pages is boilerplate and finds no
  one), and encounters from a chart-wide 5-gram index -- never an all-pairs loop. *(The spec names MinHash
  buckets; the index does the same job with exact counts.)*

## The four cases

| Case | What repeats | Code says Yes (Final) | Sent to the LLM (Final (LLM)) | Never a duplicate |
|---|---|---|---|---|
| 1. Whole encounter copy | An encounter, page for page | Same Final DOS, same page count, every pair 0.98+, no hard block | Any pair under 0.98 or blocked, a missing DOS, 2+ matches: goes to Case 4 | Final DOS differ |
| 2. Standalone page | A page that is its own encounter | 100% match, not short, no hard block | 0.95 to under 1.00 (DU4); a short page at 100% after a duplicate (DU4); a handwritten / poorly read page with ink 0.90+ and text 0.80+ (DU4); 3+ pages matching each other (DU8) | A page of a multi-page encounter; under 0.95 |
| 3. Junk repeat | A Junk page, or a Main page copying one | Not short, 0.98+, no hard block | Not short 0.95-0.98; short (0.95+) when the previous page is a duplicate (DU5) | A short page after a page that is not a duplicate |
| 4. Contained | An encounter or run inside another, reflowed, near or partial; a loose page | Never in code | Group score 0.90+ (DU1, DU2, DU3), a loose page 0.95+ (DU6) | Group score under 0.90 (and its pages are not paired one by one either) |

**Case 1.** Encounters (every multi-page document, and a one-page Progress Note) with the same Final DOS (both
present) and the same page count, page k against page k. An encounter that matches 2 or more others goes to Case 4,
whose item lists the other candidates. The original is the more complete encounter (more signed pages), else the one
that reads clearly better (OCR match 0.10+ higher), else the earlier.

**Case 4.** Gate: the same Final DOS (or one has none) and the same header provider. Each encounter's Main pages are
joined into one stream; the first page's template block (provider, signed, encounter date lines in its first 12
lines) is left out. A run of 20+ shared 5-grams finds two copies at any distance. Shapes: **4d near copy** (the
Case 1 shape -- page counts equal or one apart -- every pair 0.90+; DU1); **4a encounter inside encounter** (the
shorter's pages all map, in order, into a longer encounter; DU2); **4b reflowed reprint** (page breaks moved; DU2);
**4c partial copy** (a run of 2+ pages of the later encounter, each 0.90+ of its words in the earlier; DU3);
**4e loose page** (a standalone page 0.95+ in order inside one page of a multi-page encounter; DU6). The longer
encounter is the original. *Page pointer:* each copy page points to the original page holding most (50%+) of its
words in the alignment. *Core check:* HPI, Exam and Assessment/Plan found by their header lines; the first that
differs in a date or value is named in the item's FACTS (flagged for the LLM, never a block).

**Case 3.** Junk pages against Junk pages, and a Main page against a Junk page (the Junk page is then the original).
A duplicate Junk page stays Junk (`blank_junk_flag` junk, `duplicate_of_page_id` N, the reason "duplicate_of_page_id:
N"). A Main page copying a Junk page becomes Junk with its original's subtype -- in the layer that made it a duplicate.

## Hard blocks

| Block | Rule | When it may be a misread |
|---|---|---|
| Final DOS | The two encounters' Final DOS differ: never a duplicate, not even the same scan | Never sent |
| Dates and numbers | A date or number differs | Every differing word 2 characters or fewer from one on the other page → DU7 |
| Signature | One page signed and the other not, or the signer differs. In Case 4 it only picks the original | Both signed, the signer 2 characters or fewer apart → DU7 |
| Provider | The header provider differs | Never sent |
| Length | The shorter page under 90% of the longer (Cases 1-3) | Never sent |
| Image | A short, form or handwritten page whose ink overlaps under 90% | Ink 75-90% → DU7 |

**Visual pages (2026-12-23, user):** a page stage 1 calls Visual whose text matches 100% and whose ink matches
0.90+ (no hard block) is a duplicate in code, short or not (Cases 2 and 3): no previous-page rule, no LLM.

Also DU7: the same image hash with other OCR text. DU9: a page repeated inside its own encounter at 0.98+.
"Copy of N": a 100% match a hard block stopped (not a misread) -- a UI pointer, scored No.

## LLM calls (call group 9)

Page images and the code's scores only, never page text; an answer counts at 0.90 confidence or more; always sent,
outside the budget (`cap` uncapped).

| Case | Scenario | From | The LLM sees | Answer applies to |
|---|---|---|---|---|
| DU1 near copy | `dup.near_copy` | 4d | Each encounter's first page + the least-matching pairs (up to 3) | Every page of the copy encounter |
| DU2 contained / reprint | `dup.contained` | 4a, 4b | Each first page + up to 3 mapped pairs, the Assessment/Plan page first | Every page of the copy encounter |
| DU3 partial copy | `dup.partial_copy` | 4c | The run's pairs (up to 4) | The pages in the run |
| DU4 standalone near | `dup.standalone_near` | 2 | The two pages | That page |
| DU5 junk repeat | `dup.junk_repeat` | 3 | The two pages + B's previous page | That page |
| DU6 loose page | `dup.loose_page` | 4e | The two pages | That page |
| DU7 blocked match | `dup.blocked` | Blocks | The two pages, the block named | That page |
| DU8 group | `dup.group` | 2 | Up to 4 pages (A-D) | The pages it names (`copies`) |
| DU9 within encounter | `dup.within_encounter` | Other | The two pages + the encounter's first page | That page |

## Final vs Final (LLM)

| Situation | Final | Final (LLM) |
|---|---|---|
| Code Yes | Duplicate of N | Same as Final |
| Code No, never sent | No | No |
| Sent, answer 0.90+ | The code's verdict | The LLM's Yes or No, with its original page |
| Sent, no answer or under 0.90 | The code's verdict | Same as Final (`not_used`) |
| LLM off or failed | The code's verdict | Same as Final, decided by "code (LLM off)" |

- **Final**: `blank_junk_classification` pass 3 (flag, `duplicate_of_page_id`, reason with the case and "decided
  by code", `duplicate_confidence`, `page_match_score`, `encounter_match_score`); its duplicates join their
  original's document (continuity's documents rewritten) and take its values in `imaging_final`.
- **Final (LLM)**: the duplicates stage keeps each page the LLM decided (or would have, when off) in
  `staging/llm_answers.json` (stage `duplicates`: duplicate, flag, original + its page name / number, case, decided
  by, confidence; ids and scores only). `llm_final` copies it onto `imaging_final_llm` (`blank_junk_flag`,
  `is_duplicate`, `duplicate_of_page_id`, `llm_detail.duplicate`) and gives the page its original's Final (LLM)
  values (`take_llm_original`); later LLM calls (llm_final, llm_encounter) skip it. No schema change: this is the
  pattern every other stage LLM answer follows.
- **review-ui:** the Is Duplicate row's Final (LLM) / Client cell shows Final (LLM)'s verdict, greyed where the LLM
  decided (`finalLlm.isDuplicate`, `duplicateOf`). Accuracy scores each layer on its own verdict (the frontend's
  `finalLlmView`; Manual Review's `excel_compare` reads `imaging_final_llm.blank_junk_flag` in Final (LLM) / Client).
  "Copy of N" scores No.
- **Not built:** after a partial copy (4c) leaves an encounter in Final (LLM) only, continuity is not re-run on the
  pages left (their start, end and Final DOS stay Final's).

## Original page and confidence

- **One original each:** a copy matching two pages takes the higher score, then the earlier. A page is never both:
  a chain points every copy to the first original; a cycle keeps its earliest page the original.
- **Base confidence:** Case 1 the lowest pair score; Cases 2 and 3 the page score; an LLM answer its confidence.
- **Distance factor:** 1 up to 5 pages apart, then −0.005 a page, never under 0.80; an earlier page made the copy of
  a later one ×0.80. **Confidence** = max(0.30, base × factor), on every Yes in both layers. No: from the best
  match (`confidence.duplicate_no`), or the LLM's no confidence.

## Records

`staging/blank_junk.json` (per page: label, case, decided by, confidence, page / encounter match, the 3 closest
pages, and `final_llm` when the LLM layer differs), `staging/continuity.json` `duplicate_check` (every pair's band,
case and score), `staging/llm_checks.csv` / `llm_usage.csv` (the asked items: case, pages, the answer, kept).
