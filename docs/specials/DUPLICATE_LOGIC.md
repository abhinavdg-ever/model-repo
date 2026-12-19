# Duplicate pages: the logic, the LLM calls and how they are scored

As built on 2026-12-19, from the user's spec "Duplicates: logic and LLM calls". The code is the authority:

- `core-pipeline/modules/continuity/dup_check.py`: candidates (`plan`), the LLM items (`llm_items`, `ask_llm`),
  the decision (`decide`) and the writes (`run`)
- `core-pipeline/modules/blank_junk/dup_rules.py`: body text, the OCR fold, the 3-gram score, misreads, the distance factor
- `core-pipeline/modules/continuity/dup_stage.py`: the stage
- `core-pipeline/modules/confidence.py`: the confidence
- The LLM prompts: `resources/canon/llm_scenarios.json` (`dup.*`, call group 9) and `resources/canon/llm_packs/DUP.txt`

Every number is in `resources/canon/blank_junk_context_canon.json` → `duplicate_logic`.

## 1. Where it runs and what it decides

```
… page_sequencing ─ continuity ─ duplicates (code, then LLM call group 9) ─ imaging_final ─ llm_final …
```

The check needs continuity's documents and their Final DOS. The code decides every pair it can; only the pairs it
cannot settle go to the LLM. Every pair ends **Yes** or **No**: there is no Partial. "Copy of N" stays, as a UI
pointer only.

| | |
| --- | --- |
| Switch | `DUPLICATE_CHECK_AT=continuity` (default); the LLM: `LLM_DUPLICATES` (under `LLM_ENABLED`) |
| Writes | `blank_junk_classification` rows with `pass_no = 3` (a run deletes the chart's earlier pass-3 rows first); `staging/blank_junk.json`; the summary with every pair's band, rule and score in `staging/continuity.json` (`duplicate_check.pairs`, when documents are rewritten); the LLM's answers in `staging/llm_answers.json` (`duplicates`) |
| Page order | the sequenced order (v9, else scan order) |

## 2. The flow

1. **Inputs.** Main pages in sequenced order; continuity's documents (standalone pages and encounters) with their
   Final DOS; each page's OCR text, image, image hash (`page_list.image_sha256`), readability and OCR match rate.
2. **Prepare the text.** Body text only: stamps, "Page x of y", fax lines and repeated headers / footers come out.
   The score reads Docling (else the first engine both pages have; the engine is logged per pair). The OCR fold
   makes 0/O, 1/l/I, 5/S and 8/B the same inside tokens. The date / number test still reads the words as OCR read them.
3. **Junk repeats.** A Main page whose body exactly matches a blank or junk page, **earlier or later**, becomes junk.
   Not when either page is short; a page under 25 words also needs its image to match.
4. **Never a duplicate.** R1: a standalone Main page with 100 body words or fewer (pages of an encounter are exempt).
   R2: blank and junk pages.
5. **Same scan.** Two pages with the same image hash are a sure pair, unless their documents' Final DOS differ (E9).
6. **Candidates, three passes:**
   - **Pass A, whole chart:** an index of every Main page's body fingerprint and image hash (exact copies, any distance).
   - **Pass B, standalone pages:** every pair, at any distance; the distance lowers the confidence (section 6).
   - **Pass C, encounters:** each encounter against every earlier encounter with the same Final DOS (or by content
     when either has none), and each page against the other pages of its own encounter (E4, E5).
   - A pair found by more than one pass is scored once.
7. **Score each pair:** the distinct-word share (a cheap gate: under 0.90 the 3-gram score is skipped), then the
   share of word 3-grams the two bodies share (order counts), the length ratio, containment, the hard blocks.
8. **Band each pair** (first that applies):
   - documents with different Final DOS: **No** (R6, block 5);
   - length ratio under 0.90 or score under 0.95: **No** (R3, R6), unless containment decides it (section 4);
   - exact or 0.99+ with no block: **Yes** (R5);
   - an exact / 0.99+ match stopped only by the date / number or signature block, every differing word within 2
     characters of its pair: **LLM DU1**;
   - a form / handwritten / short page whose ink overlaps 75–90%, no other block: **LLM DU2**;
   - any other block: **No** (R4);
   - score 0.95–0.99, no block: **LLM DU3**; containment 0.95–0.99, or 0.99+ with one date / number of the shorter
     missing on the longer: **LLM DU4** (R7).
9. **Units and groups.** Encounter pairs (E1, E2, E3); page-level matches form a graph: two pages pair one-to-one;
   a group of 3 or more goes to **LLM DU5** (up to 4 pages, earliest first). An encounter in pairs with 2+ other
   encounters is left for review ("repeated content"), not sent.
10. **LLM (call group 9).** Its yes / no at 0.90 or more decides the pair; under 0.90 (or the LLM off) the pair is **No**.
11. **Decide encounters.** All or nothing for E1 / E2; E3 pair by pair (only the LLM's yes takes a page out);
    inside one encounter the duplicate page leaves.
12. **Apply.** "Duplicate of N", Blank / Junk No, the original's values, document and signature; no later LLM call.
    The original is the copy that reads better (readable over not, else an OCR match 0.10+ higher); when neither is
    clearly better, the earlier one. Containment: the longer page.
13. **Write and score** (section 7).

## 3. Rules and hard blocks

| # | Rule | Outcome |
| --- | --- | --- |
| R1 | A standalone Main page with 100 body words or fewer | never a duplicate |
| R2 | A blank or junk page | never a duplicate or an original (the junk-repeat exception) |
| R3 | The shorter side under 90% of the longer | not a duplicate (containment judged on its own) |
| R4 | A hard block | not a duplicate; a likely misread goes to DU1, partial ink to DU2 |
| R5 | Exact, or score 0.99+, no block | Duplicate, in code |
| R6 | Score under 0.95, or different Final DOS | not a duplicate |
| R7 | Dicey: 0.95–0.99, near containment, groups, partial encounter copies | the LLM |

**Hard blocks:** (1) a differing word is a date, time or number; (2) one page signed and the other not, or a
different signer or signature date (by signer and date); (3) a signed page under 25 body words; (4) a form,
handwritten or under-25-word page whose ink overlaps under 90%; (5) the documents' Final DOS differ, any page type;
(6) the header provider differs (the extraction stage's accepted provider name in a header band).

## 4. Matching and encounter scenarios

- **Standalone page:** match (R5): the copy that reads better is the original, else the earlier. Containment: 0.99+
  of the shorter page's words in the longer, in order, every date / number of the shorter on the longer, no block
  (the number block not applied): the longer is the original.
- **Encounters:** E1 same page count, page k matches page k (Yes or dicey): the encounter reading better, else the
  earlier, is the original. E2 every page of the shorter matches or sits inside a page of the longer, in order: the
  longer is the original. E3 some pages only: each mapped pair goes to DU6.

| # | Scenario | Outcome |
| --- | --- | --- |
| E1 | The same encounter printed twice | the later is the duplicate, page k of page k (all or nothing) |
| E2 | A shorter print inside a longer one | the shorter is the duplicate of the longer (all or nothing) |
| E3 | A partial copy | pair by pair (DU6); duplicates leave, the rest stays an encounter |
| E4 | A page repeated inside its own encounter | the second is a duplicate of the first |
| E5 | A page fully contained (0.99+) in its neighbour | a duplicate of it; a partial overlap is not |
| E6 | A list repeated inside one note | not a duplicate (only a whole-body match counts) |
| E7 | Same day, another note | not a duplicate (block 2) |
| E8 | Same template, another visit | not a duplicate (block 5) |
| E9 | Another visit's pages stacked for context | not a duplicate, not even on an image hash |

## 5. The LLM calls (call group 9, not capped)

Both page images at 1536 px, the original first (a known sure copy of the original as a third image on DU1–DU3).
FACTS carry scores, the block, the differing words as read, each page's Final DOS, signed or not, page numbers and
whether the pair is in one encounter. Never page text.

| Case | Scenario | Handed over when |
| --- | --- | --- |
| DU1 | `dup.block_misread` | exact / 0.99+ stopped only by the number or signature block, every differing word within 2 characters |
| DU2 | `dup.block_image` | a form / handwritten / short page whose ink overlaps 75–90% |
| DU3 | `dup.near` | score 0.95–0.99, no block, length ratio 0.90+ (standalone, encounter pair, or one encounter) |
| DU4 | `dup.contain_near` | containment 0.95–0.99, or 0.99+ with one date / number of the shorter missing on the longer |
| DU5 | `dup.repeated_group` | a page matching 2+ others, or 3+ pages matching each other (answer: `copies`) |
| DU6 | `dup.partial_encounter` | a partial encounter copy, pair by pair |

LLM off or not configured: no call, the dicey pairs end No, and the summary says so (`llm.not_asked`).

## 6. What happens to a duplicate

- **Label:** "Duplicate of N". "Copy of N" for a page that ends No whose body matches page N at 0.99+ (a block or
  the LLM turned it down): a pointer for reviewers; it scores as No.
- **Values, document, signature:** the original's; the documents, Progress Note sections and encounters are written
  again and the duplicate's continuity row is dropped. It leaves the page sequence (method `duplicate`).
- **LLM:** a duplicate skips every later LLM call.
- **Confidence** (`blank_junk_classification.duplicate_confidence`; since 2026-12-19 the verdict's confidence, not the
  match score), s = the match score:
  - Yes in code: `max(0.30, 1 − 10 × (1 − s))` × the distance factor; an encounter takes its weakest pair.
  - Decided by the LLM: its confidence (a Yes × the distance factor).
  - No in code: s under 0.80 → 1.0; 0.80–0.90 → 1.0 − 2 × (s − 0.80); above → 0.80 − 5 × (s − 0.90), floor 0.30.
  - **Distance factor:** d = Main pages apart; 1.0 up to 5, then 1 − 0.005 × (d − 5), never under 0.80 (25 apart: 0.90).
    An encounter counts d between the two encounters' first pages.

## 7. How accuracy is measured (review-ui)

`review-ui/frontend/src/accuracy.ts` (Accuracy View) and `backend/app/services/excel_compare/` (Manual Review).

- **The call is Yes / No.** Only Duplicate counts as Yes; "Copy of N" scores as No.
- **Ground-truth Partial is not scored** for duplicates (left out, not counted as No): 2026-12-19.
- **Duplicate Match** = TP ÷ (TP + FP + FN); precision, recall, F1 and accuracy from the same 2 × 2 table. The
  Duplicate Stats matrix is 2 × 2. Confidence Analysis → Duplicate shows it by `duplicate_confidence`.
- **Both sides Yes:** the page counts for the Duplicate metric only, and is left out of every other metric and of
  Overall (row status DUPLICATE in Manual Review).
- **One side only:** every metric is scored as usual; a pipeline duplicate is scored on the values it carries.
- **Page sequence:** a ground-truth Duplicate (Yes) is in the J series, as the pipeline's duplicates are.

## 8. Not built yet

- An encounter matching 2+ other encounters is left for review; it is not sent to DU5 (DU5 groups pages).
- "Undoing a duplicate" by a reviewer is not wired; the LLM's no is.
- Re-running only the `duplicates` stage does not give a seq back to a page that stopped being a duplicate; re-run
  sequencing.
