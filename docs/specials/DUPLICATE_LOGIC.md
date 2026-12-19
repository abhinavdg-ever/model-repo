# Duplicate pages: the logic and how it is scored

As built on 2026-12-19. The code is the authority:

- `core-pipeline/modules/continuity/dup_check.py`: the check that runs
- `core-pipeline/modules/blank_junk/dup_rules.py`: text preparation, the score, the hard blocks
- `core-pipeline/modules/continuity/dup_stage.py`: the stage
- `core-pipeline/modules/confidence.py`: the confidence

The thresholds are in `resources/canon/blank_junk_context_canon.json`, in `duplicate_after_continuity` and `duplicate_logic`.

## 1. Where it runs

```
… llm_page_type ─ page_sequencing ─ continuity ─ duplicates ─ imaging_final ─ llm_final …
```

- **Stage:** `duplicates`, right after continuity. It needs the documents and their Final DOS, which only exist once continuity has run.
- **Switch:** `DUPLICATE_CHECK_AT=continuity` is the default. `blank_junk` keeps the old place, the 2026-11-11 page-by-page rules (Runs A / B) inside the blank / junk stage.
- **What it writes:** `blank_junk_classification` rows with `pass_no = 3`. Each run first deletes the chart's earlier pass-3 rows. Staging: `staging/continuity.json`.
- **Page order:** since 2026-12-19, pages are compared in the sequenced order (v9, else scan order). So "earlier page = original" means earlier in that order.

## 2. What is compared

- **Pages:** Main pages only. A blank or junk page is never a duplicate and never an original. Section 6 has the one exception.
- **Text:** body text only. These lines are left out:
  - print stamps, "Page x of y" lines and fax lines;
  - header and footer lines that repeat on 3 or more pages of the chart (the first 4 / last 3 lines of a page are checked).
- **OCR engine:** both pages are read with the same engine: Doc Intel, else Docling, else Tesseract (the first one both pages have). Pages with no engine in common are never compared.
- **Score:** shared distinct words ÷ all distinct words of the two bodies (0–1).
- **Exact:** the same text, ignoring stray single letters and punctuation.

## 3. Limits (checked first)

| Limit | Value | Meaning |
|---|---|---|
| `min_words` | 100 | Each side needs more than 100 body words (an encounter counts its total). Shorter pages are never duplicates. |
| `length_min` | 0.90 | The shorter side must be at least 90% of the longer. |

## 4. Hard blocks (nothing overrides one)

A pair that matches but hits any of these is **not** a duplicate:

1. **Dates and numbers:** any word that differs is a date, time or number (month names, AM / PM and any word with a digit count).
2. **Signature:** one page is signed and the other isn't, or the two signature blocks differ.
3. **Short signed page:** a signed page with under 25 body words.
4. **Image:** a page under 25 words, or a form or handwritten page, whose image does not match the other's. They match when at least 90% of the ink lies on the other page's ink, within one pixel.
5. **Date of service:** both pages are Progress Notes and their documents' Final DOS differ.

An **exact** match stopped by a block is labelled **"Copy of N"** and stays a Main page. Review-ui shows it as Partial.

## 5. Matching

Each document is either a standalone page (one Main page) or an encounter (2 or more Main pages).

**A standalone page** is compared with the standalone pages within **5 Main pages** either side.

| Outcome | Condition | Original |
|---|---|---|
| Match | exact, or score ≥ **0.98**, with no block | the earlier page |
| Containment | ≥ **0.98** of the shorter page's words appear in the longer page, in order; every date and number of the shorter page is on the longer; no block (the date / number block is not applied here) | the **longer** page, whichever comes first |

**An encounter** is compared with every earlier encounter that has the **same Final DOS**.

| Outcome | Condition | Original |
|---|---|---|
| Match | the same number of Main pages, and page k matches page k | the earlier encounter |
| Containment | every page of the shorter encounter matches, or is contained in, a page of the longer, in the same order | the longer encounter |
| Partial copy | only some pages map | none; the pages are flagged for review as "partial copy of document N" |

**One-to-one only.** The matches form a graph. These are not duplicates; they are flagged for review as "repeated content, N pages":
- a unit that matches 2 or more others;
- a group of 3 or more units that match each other.

## 6. Repeats of an earlier blank / junk page

(2026-12-08.) A Main page whose body text is an exact repeat of an earlier blank or junk page becomes junk as well, unless either page is a short page. A page under 25 words also needs its image to match.

## 7. What happens to a duplicate

- **Labels:**
  - "Duplicate of N" (N is the original).
  - The page's Blank / Junk is "No", and it takes its original's values.
- **Document:** the duplicate joins its original's document. The documents, Progress Note sections and encounters are written again, and the duplicate's own continuity row is dropped.
- **Signature:** a duplicate takes the signature of its anchor (2026-12-09).
- **LLM:** a duplicate (Duplicate or Copy) skips every later LLM call.
- **Page sequence** (2026-12-19): sequencing runs before this check, so a duplicate found here leaves the sequence
  afterwards. Its `page_sequencing_results` row gets no number (method `duplicate`), and the Main pages left are
  renumbered 1, 2, 3 …. Review-ui shows it in the J series.
- **Confidence** (`confidence.py`), with s = the match score:
  - Yes / Copy: `max(0.30, 1 − 10 × (1 − s))`. So 1.00 gives 1.0, 0.98 gives 0.80 and 0.95 gives 0.50. An encounter takes its weakest page pair.
  - No: s is the best score against any compared page.
    - s < 0.80 gives 1.0.
    - From 0.80 to 0.90: 1.0 − 2 × (s − 0.80).
    - Above 0.90: 0.80 − 5 × (s − 0.90), never below 0.30.
    - Nothing compared gives 1.0.
  - Stored in `blank_junk_classification.duplicate_confidence`.

## 8. How accuracy is measured (review-ui)

Scored in `review-ui/frontend/src/accuracy.ts` (Accuracy View) and `backend/app/services/excel_compare/` (Manual Review).

- **Ground truth:** the page's *Is Duplicate* field, read as Yes / Partial / No (1 / y / true count as Yes). A page with no value is not scored for duplicates.
- **Pipeline:**
  - Yes = a duplicate (`isDuplicate`).
  - Partial = "Copy of N" (`isDuplicateContent`, a 100% text match that a block stopped).
  - No = neither.
- **The call is Yes / No.** Only Yes counts as a duplicate on either side; **Partial counts as No** (2026-11-16).
  - TP: ground truth Yes, pipeline Yes.
  - FP: pipeline Yes only.
  - FN: ground truth Yes only.
  - TN: neither.
- **Duplicate Match** (Accuracy table column and slider) = TP ÷ (TP + FP + FN). True negatives are left out, so the many ordinary pages don't inflate it. Precision, recall, F1 and accuracy come from the same 2 × 2 table.
- **Duplicate Stats matrix:** ground truth Yes / Partial / No × pipeline Yes / Partial / No.
- **Both sides say Duplicate (Yes)** (2026-12-17): the page counts for the Duplicate metric only. Every other metric skips it, and it is left out of Overall. In Manual Review its row status is DUPLICATE.
- **One side only:** every metric is scored as usual. A pipeline duplicate is scored on the values it carries from its original (page type, DOS and so on).
- **Page sequence:** a page the ground truth calls a Duplicate (Yes) is in the J series, as the pipeline's
  duplicates are (2026-12-19). Its Main pages are renumbered without it.
- **Overall:** Duplicate is not one of the 7 Overall streams. Its effects are the exclusion above, and that a pipeline duplicate carries its original's values.
