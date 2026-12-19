# Blank / Junk Logic

> **2026-12-06 (Overview step 9): one pass.** Pass 1 is removed from the chain. Its sure rules (R1c no text, R1e / R1f placeholder, R2a cover mark, R2b End of Report, R2v visual with no text) run inside the one pass on every page, before the route ladder (guarded only on visual / handwritten / provider pages). The verdict is stored as pass 2; the U1 signed undo, the signed guard and the R0 deferral are gone. Very unsure pages flag B1 / B2 for the LLM stage.

> **2026-11-29:** pass 2 now runs only the v2 route + four-tier ladder ([`BLANK_JUNK_V2_LOGIC.md`](BLANK_JUNK_V2_LOGIC.md)); the pass-2 chain below is the old order, kept for its check descriptions. Pass 1: R2c (tiny page) moved to the Short route as S16, R2a (cover mark) is pass 1 only, R2b counts under 25 words, and R1e / R1f / R2a / R2b are skipped on visual, 5%+ handwritten, provider / credential / signed pages.

As built on 2026-11-28. Code: `core-pipeline/modules/blank_junk/` (`method.py` the checks, `stage.py` the Short route, duplicates and the JSON file, `card_rules.py` cards). Thresholds: `resources/canon/blank_junk_context_canon.json`.

## 1. Overview

One verdict per page: **Main**, **Blank**, or **Junk / subtype** (Cover Page, Cards, Letter/Fax, Record Request, Instructions, Others). After the verdict, Main pages are checked for **duplicates**.

Every check has an ID. Checks run in the order listed, and **the first one that fires decides**.

```
PASS 1 (printed pages, Tesseract text)
  R1 Blank  ->  R2 Junk  ->  R0 (nothing fired: pass 2 decides)

PASS 2 (final OCR text + the model)
  Common:  R1a-c blanks -> R3 Signature Log -> R1e-f / R2 again (handwritten / Low only) -> R4 hard junk
     then ONE route:
       Short   (text only at the top / bottom)   S1 ... S15
       Visual  (visual page, under 20 words)     V1, V2
       General (everything else)                 G1 ... G8
     where the route did not decide:
       Others   O1 model classifier, O2 invoice, O3 keep-99% veto, O4 LLM judge (off)
```

## 2. Which pages each pass judges

| Page | Pass 1 | Pass 2 |
|---|---|---|
| Printed, quality not Low | Judged | Judged again only if pass 1 said Main (R0). A pass-1 **Blank or Junk is final** |
| Printed Low quality, handwritten, mixed, form, visual | Skipped | Judged. Handwritten / mixed / Low pages also get R1e-f / R2 once, on the final OCR |
| No final OCR text | — | Skipped until it has text |

## 3. Pass 1

**R1 Blank**

| ID | Check | Verdict |
|---|---|---|
| R1a | No ink (stage 1), and no provider or date on the page | Blank |
| R1b | Stage 1 says Blank and under 15 characters of text | Blank |
| R1c | No text at all (not a visual page) | Blank |
| R1d | Page image: **at most 1 text line in the top band (15%) and at most 1 in the bottom band (8%)**, at least one, **no ink between**; Tesseract text ≤ 4 lines, no credential. A date / name in the header does not stop it. Two lines at one edge ("DME Orders / None recorded.") is not R1d | **Blank (final)** |
| R1e | The word "blank" in under 30 characters | Blank |
| R1f | "Intentionally left blank" on a page of ≤ 25 words | Blank |

**R2 Junk**

| ID | Check | Verdict |
|---|---|---|
| R2a | Cover mark (Accept / Unaccept / Cover) on a page under 10 words | Junk / Cover Page |
| R2b | "End of Report" on a page under 10 words | Junk / Cover Page |
| **R2v** | **Visual page, no OCR text** (2026-12-01): stage 1 typed it Visual and the Tesseract text has no letter or digit. Pass 1 judges such a page (other Visual pages wait for pass 2) and its verdict is final: pass 2 and Final OCR 2 skip it | **Junk / Others (final)** |
| R2c | Under 15 characters (no date / provider) | Junk / Others |

**R0**: nothing fired. Main for now; pass 2 decides.

**Pass-1 guard (2026-11-29):** R1c, R1d, R1e / R1f, R2a and R2b never fire when stage 1 found any handwritten region on the page (`handwritten_area_pct` above canon `signed_undo.min_hw_area_pct`, 0) or the Tesseract text has a sign-off word (canon `signed_undo.phrases`: signed, electronically / digitally signed, e-signed, signed by, co-signed, signature, authenticated by, attested by). The page goes on to pass 2 (`votes.pass1_signed_guard` says why).

**U1 signed page (pass 2, 2026-11-29): the one exception to the pass-1 lock.** For every page pass 1 locked as Blank or Junk (never Duplicate), pass 2 reads its Final OCR 1 (Docling) text, Final OCR 2 if present, and stage 1's handwriting. It is undone when (a) a sign-off phrase is on a line of its own, i.e. a line not on the previous / next page (a running "Electronically signed by …" footer does not count), or (b) stage 1 found a handwritten region and a sign-off phrase is anywhere on the page in any engine's text. Or (c) (2026-12-02, user) pass 1 made it **Blank** and Key/Value Extract found a signature on it (`provider_signature` signature present): a signature stamp whose sign-off word no OCR read. Result: **Main**, reason `pass1_undone_signed: <pass-1 rule> undone, …`, review, confidence 0.80 (canon `signed_undo.confidence`); `staging/blank_junk.json` records it as rule U1 with `undid`. Later stages read the page like any other (continuity no longer reads it from Tesseract only); Final OCR 2 still skips it, so Azure is not paid. It has no section headers (stage 6 ran before pass 2).

## 4. Pass 2 — Common (every page, in order)

| ID | Check | Verdict |
|---|---|---|
| R1a / R1b / R1c | Measured blanks, as pass 1 | Blank |
| **R3** | **Signature Log**: "Signature Log" in the header (first 8 lines or a section heading) **and** handwritten area ≥ 20% (Medium / High). Any page type. Pass 2 only | Main → Page Type **Signature Page / Signature Log**, Non-Codable |
| R1e / R1f / R2a-c | Again, only on handwritten / mixed / Low pages pass 1 never judged | as pass 1 |
| R4a | A "Financials" / "Financial Summary" heading | Junk / Others |
| R4b | Retrieval cover sheet ("Retrieved by" / "Measure / Dates of service" + 2 label lines, ≤ 60 words) | Junk / Cover Page |
| R4c | Model p(blank) over 98% | Junk / Others |
| R4d | Contents page: "Index / Contents / Documents" heading in the top third, then 3+ entries with page numbers or dates (≥ 40% of the lines after it). The next page carrying the list on is junk too | Junk / Others |
| R4e | Fax cover sheet: "Fax" + 2 routing boxes (Urgent, For Review, Please Reply …), or a Fax title with From and To | Junk / Letter/Fax |

Then the page takes **one route**.

## 5. Pass 2 — Short route

**Short** means no text line in the middle of the page (25%–75% of the height) and no ink there: the text sits only at the top, the bottom, or both. A page over 30% handwritten, or a visual page, takes the Visual / General route instead.

**The page's own lines.** These are lines not on the previous / next page. A line is the neighbour's when it is part of a run of 2+ lines in the same order there, or part of the running header / footer matched from the page edge. Placeholders ("None recorded.", "N/A") are not content. Matching ignores case, spacing, page numbers and one differing number. Since 2026-11-29 matching is also fuzzy: two lines match when their keys, digits read as "#", are 85%+ alike (difflib ratio, canon `short.line_match_at`; lines of 8+ letters / digits), so an OCR-noisy copy of the running header, or the same line with another date, is the neighbour's.

| ID | Check | Verdict |
|---|---|---|
| S1 | Document cover sheet: own lines are only label / value fields (Date, Type, Subject, Approved By, and since 2026-11-29 Document Name, Provider, Upload(ed) Date, Size, File Name, Pages …), 3+, one naming the document (Type, Document Type, Subject, Category, Document Name). A "Provider:" field inside such a box does not count as a provider for S11 | Junk / Cover Page |
| S2 | "End of Report" is all it has of its own | Junk / Cover Page |
| S3 | Its only own content points to another page ("Continued on next page", "See next page") | Junk / Others |
| **S4** | **Header / footer only, 1–2 lines**: every line in the top 15% / bottom 8%, at most 2 at the top and 2 at the bottom, each a page number / running label (Patient, DOB, Page, Printed, Fax) or repeated on a neighbour; no signature, provider or credentials | **Blank** |
| S5 | Running header / footer only (more lines): every line at the edges, each a running line, at least one page number / label; no signature / provider / credentials | Junk / Others |
| **S6** | **Every line is on a neighbour** (the running header and footer, however many lines). A provider or date in it does not keep it; its own signature does | **Junk / Others** |
| **S17** (S-A9) | **Header plus a title** (2026-11-29): 3+ lines shared with the previous or next page, and of its own nothing or one title-like line (≤ 6 words, capitalised, no date, number, sign-off word or clinical term; canon `short.header_plus_title`). Not with its own Electronic Signature or a handwritten region; a date, name or provider in the shared header does not keep it. Runs right after S6 | **Junk / Others** |
| S7 | The previous page ends in a Progress Note header (in its bottom third) and this page has 2+ words of its own | Main |
| S8 | The previous page ends in a signature and this page's own lines carry a date (signer / date carried over), 2+ own words | Main |
| S9 | A Progress Note header on its own lines + 3 other words | Main |
| S10 | Fax routing block (fax number + To / Attn / From), no note content | Junk / Letter/Fax |
| S11 | Electronic Signature, or a provider, **not** in the same spot on the previous / next page | Main |
| S12 | Its own lines hold measurements, doses or ICD-10 codes | Main |
| S13 | 98%+ of its words, in the same order, are on a neighbour (same OCR engine) | Junk / Others |
| S14 | Unique words on its own lines (dates, numbers, headers out): 0–1 → Junk / Others; only header / title words → Junk / Others; 2–4 → Main | Main / Junk |
| S15 | 5+ own words, nothing above fired | → Others (O1 model) |

Any verdict on a short page reads **at most 90%** confidence.

## 6. Pass 2 — Visual route (visual page, under 20 words)

| ID | Check | Verdict |
|---|---|---|
| V1 | A card (ID, licence, insurance) | Junk / Cards (Main if model p(keep) ≥ 99%) |
| V2 | Not a card | Main |

## 7. Pass 2 — General route (every other page)

| ID | Check | Verdict |
|---|---|---|
| G1 | Card on a visual-typed page (20+ words) or strong card evidence (licence, 3+ insurance groups, card back, barcode) | Junk / Cards: on a visual-typed page always, the model cannot keep it (2026-12-10, user); on strong evidence alone Main if p(keep) ≥ 99% |
| G2 | Handwritten area over 30% | Main |
| G3 | Electronic Signature, not repeated in the same spot on the previous / next page, model p(junk) < 95% | Main |
| G4 | Lab result (Lab + Reference Range + a value) | Main |
| G5 | Medication list (3+ doses, or a medication word + 2) | Main |
| G6 | Clinical content: 2+ ICD-10 codes, a Social History header, or 2+ Progress Note sections | Main |
| G7 | Card on a printed / uncertain page | Junk / Cards (Main if p(keep) ≥ 99%) |
| G8 | "Fax" in a section header and no signature (not when a Progress Note page is on each side) | Junk / Letter/Fax |

## 8. Pass 2 — Others (where the route did not decide)

| ID | Check | Verdict |
|---|---|---|
| O1 | The model (DistilBERT service): JUNK with p(keep) < 99% → Junk / its subtype; BLANK → Junk / Others; else Main. A model "Invoice" on a terms page → Junk / Others; with no invoice wording but a care provider's name → Main | its verdict |
| O2 | Invoice kept: a dollar table or invoice wording | Main, Page Type **Invoice** |
| O3 | **Keep-99% veto**: on a page that is not short, a rule filing Junk / Letter/Fax or Junk / Cover Page (R4b, R4e, G8) stands only while the model's p(keep) is under 99%; otherwise Main | Main |
| O4 | Removed 2026-12-06: pass 2 flags B1 / B2 for the one LLM stage instead (below) | — |

A page over 20 words filed Junk / Cover Page becomes Junk / Others.

## 9. Duplicates (after the verdict, Main pages only)

**2026-12-19 (user: "Duplicates: logic and LLM calls"): the check is rewritten; [DUPLICATE_LOGIC.md](DUPLICATE_LOGIC.md)
is the one description** (R1-R7, blocks 1-6 incl. the header provider and Final DOS for every page type, passes A/B/C
at any distance, E1-E9, the dicey pairs to the LLM as DU1-DU6, no Partial). The text below is the earlier version.

**Since 2026-12-06 (user; Overview stage 10), with `DUPLICATE_CHECK_AT=continuity` (the default): encounter
against encounter, after continuity** (`modules/continuity/dup_check.py`, canon
`duplicate_after_continuity`). Main pages only, compared on one engine (Doc Intel, else Docling, else
Tesseract: the first engine both pages have), body text, the hard blocks below except the length block.
Limits first: more than 100 body words (a standalone page; an encounter in total) and the shorter at
least 90% of the longer. A standalone page (a one-Main-page document) vs the standalone pages within 5
Main pages: exact or 98%+ (the earlier is the original), or containment (98%+ of the shorter page's
words in the longer, in order, every date / number of the shorter on the longer: the longer is the
original). An encounter (2+ Main pages) vs every earlier encounter with the same Final DOS: page k
matches page k (the earlier is the original), or every page of the shorter matches or is contained in a
page of the longer, in order (the longer is the original); some pages only: review "partial copy of
document N". One-to-one only: a unit matching 2+, or a group of 3+, is no duplicate (review "repeated
content, N pages"). Confidence: max(0.30, 1 - 10 x (1 - match)); an encounter, its weakest page pair.
A single page is never compared with a page inside a multi-page encounter. Top-3-anywhere, Rule A,
Rule B and the partial-match conflict are gone in this mode; the steps below are the blank / junk mode
(`DUPLICATE_CHECK_AT=blank_junk`).

1. **Compared on body text**: header / footer lines (print stamps, "Page x of y", lines repeated on 3+ pages) are left out.
2. **Candidates**: each page against its 3 most similar earlier pages. The earlier one is the original.
3. **Hard blocks — never a duplicate when:**
   - the documents' DOS differ (Progress Notes);
   - the lengths differ by > 10% or > 20 words;
   - a differing word is a date, time or number;
   - the signature blocks differ;
   - a signed page has under 25 words;
   - a page under 25 words, a form or a handwritten page doesn't match the other page's image.
4. **Exact** at any distance; within 3 pages only exact counts. Runs further apart: **Rule A** (≥ 98% next to a duplicate), **Rule B** (3 in a row, average ≥ 95%, none < 90%).
5. **Conflicts**: two partial matches to one original → neither is a duplicate (Review: Conflict).
6. **Labels**: **Yes (to page N)** = duplicate (Blank/Junk "No", values copied from the original). **Partial (to page N)** = a 100% match that a block stopped (stays Main). Only Yes counts in accuracy.

## 10. After blank / junk

- A Blank / Junk / duplicate page is not classified; it is Non-Codable in Final.
- **R3 Signature Log** pages: Page Type **Signature Page**, Subtype **Signature Log**, Non-Codable, no specialty. Accuracy scores it as Progress Note > Signature, a full match for ground truth "Signature page".
- **O2 Invoice** pages: Page Type Invoice / Invoice Page.
- **Off since 2026-12-08 (user: "Remove the continuity junk logic for whatever is there for now"):** continuity turns no junk page back to Main -- the carried-on undo below (`UNJUNK_CARRIED_ON`) and the short-page rejoin (`continuity_canon.json` `short_page_rejoin.enabled`) are off, and a page either rejoined earlier is junk again on the next run. A fax cover sheet (R4e) is never undone even when they are back on. The rest of this paragraph is the rule as it was.
- **Carried-on page (continuity, 2026-11-29):** a junk page right after a content page (blank pages between at most) whose dates include that page's date of service (kv_extract's, or a date printed on it) and that shares its visit number or running header line is **Main** again (reason `unjunked_carried_on:`) and **always joins that page's document** (not after a signed page or across a Demographics boundary), so the document's Final Page Type is its own. **Untitled page, same DOS (continuity, 2026-11-29):** any content page with no title of its own and the previous page's date of service joins that page's document (the back pages of a consent / notice). Both joins hold over the continuity model (`engine._join_rules`, applied after it, as the running-header rules), never after a signed page, across a Demographics / summary / consent boundary, onto a visit heading or a printed "page 1 of N"; a running-header break still wins. Not for cards or the junk that never comes back (short pages, R1 / R2, contents, Financials, retrieval cover, model p(blank)).
- **Patient signature (pass 2, 2026-11-29):** a sign-off line ("Electronically signed … by", "Signature:" …, canon `signed_undo.phrases`) naming the manifest member, first and last name, on that line or the next, counts as a signature like kv_extract's Electronic Signature: G3 / R4 "signed by the patient", and S11 on a short page. Since 2026-12-01 (user) it keeps the page whatever the model says (no p(junk) > 0.95 overrule) and even when the page next to it is signed the same way (each page of a consent packet is signed); it is checked on pages kv_extract already found signed too.

## 11. The debugging file: `staging/blank_junk.json`

One file per chart. Per page, in page order:

- **stats**:
  - page type, visual, handwritten %;
  - ink: no ink, ink in the body and its share, pass 1's top / bottom line counts;
  - text: characters, words, lines, text area %, where the text ends, first and last line, headings;
  - signed, provider, member name, OCR match rate.
- **pass_1 / pass_2**:
  - every check as `<ID> <name>`: `no`, `fired: <why>`, `not reached` (after the one that fired) or `not run` (other route / pass);
  - pass 2 adds **route** (short / visual / general, "-> others" when it went on to the model), the model's p(keep) / p(junk) / p(blank) and label, and **short_page** with S1–S15;
  - a pass not run reads `skipped: <why>`.
- **duplicate**: label, copy of, rule, score, blocked by, review, the closest page and its similarity.
- **final**: decision, rule (its ID), why, pass, confidence.

## 12. Old names → IDs

| Old | ID | Old | ID | Old | ID |
|---|---|---|---|---|---|
| R1 (no ink / stage-1 / no text) | R1a / R1b / R1c | SC | S1 | R3 card (visual) | V1 / G1 |
| EB | R1d | SE | S2 | R3V | V2 |
| R1 word "blank" | R1e | SN | S3 | HW | G2 |
| R2 placeholder | R1f | SB | S4 | R4 signature | G3 |
| R1 cover mark | R2a | SH | S5 | LAB | G4 |
| R1E | R2b | SR | S6 | MEDS | G5 |
| R1 tiny page | R2c | S1 | S7 | CLINICAL_CONTENT | G6 |
| P1 | R0 | S1S | S8 | R3 card | G7 |
| SIGLOG | R3 | S2 | S9 | FAX header | G8 |
| RF | R4a | SF | S10 | R5 | O1 |
| RC | R4b | S3 | S11 | INVOICE | O2 |
| RB | R4c | S4 | S12 | KEEP99 | O3 |
| INDEX | R4d | S5 | S13 | LLM | O4 |
| FAX cover sheet | R4e | S6 / S7 | S14 / S15 | | |


---

# Detail (rule history; the old names are mapped to IDs in section 12)


## Pass 1: on the Tesseract text, rules only

The first rule that matches decides.

| # | Check | Verdict | Confidence |
|---|---|---|---|
| 1 | No ink (stage 1); stage 1 says blank and the OCR has < 15 characters; no text | Blank | 100% |
| 1b | **EB, one line at the top and / or one at the bottom** (2026-11-28, user): the page image has at most 1 text line in the header band (top 15%) and at most 1 in the footer band (bottom 8%), at least one in all, no ink between them (< 0.5%); the Tesseract text is ≤ 4 lines with no credential. A date or name in the header does not keep it. Settled in pass 1: pass 2 does not judge it again. Two lines at an edge ("DME Orders / None recorded.") is not EB | Blank | 100% |
| 2 | The word "blank" in < 30 characters; "Intentionally left blank" on a page of ≤ 25 words | Blank | 95% |
| 3 | A cover mark (Accept, Unaccept, Cover) or "End of Report" on a page of < 10 words | Junk / Cover Page | 95% |
| 4 | < 15 characters | Junk / Others | 95% |
| — | Anything else | Main for now; pass 2 decides | 40% |

## Pass 2: on the best Final OCR text

**Carried forward.** A page pass 1 called Blank or Junk keeps it; pass 2 does **not** run pass 1's
text rules again (2026-11-19). Exception: a **handwritten (or mixed) page or a bad-quality (Low)
page** that pass 1 never judged gets pass 1's rules once here, on the Final OCR (Tesseract could not
read it). Form and visual pages do not. Measured blanks (no ink, no text) are always checked.

Then, the first rule that matches decides:

| # | Rule | Check | Verdict |
|---|---|---|---|
| 0 | Stage 1 Blank | Only when the page has **no text** (under 15 characters). **2026-11-20 (user): stage 1's Blank never blanks a page with text** (the header-only Blank and the fallback are removed); the rules below decide. review-ui shows such a page's Type as **Printed** | Blank |
| 0 | **Signature Log** (2026-11-28, user) | "Signature Log" in the page's header (a stage 6 section heading, or one of its first 8 lines) and Medium or High handwriting (handwritten area 20% or more, the review UI's Medium band). On every page type (visual, printed, handwritten, form ...), in **pass 2 only** (not checked in pass 1), right after the no-ink / no-text Blank checks and before every junk rule and the model (SIGLOG). Page Classification and Final then set Page Type **Signature Page**, Page Subtype **Signature Log**, Non-Codable, no specialty; Accuracy scores it as Progress Note > Signature, a full match for the ground truth's "Signature page". An empty log (Low / Negligible) is left to the other rules | Main |
| 0 | **Financials** (2026-11-23, user) | A "Financials" or "Financial Summary" heading: a line that is the heading alone, or a stage 6 section heading. First, before every keep and the short-page rules (RF) | Junk / Others |
| 0 | **Retrieval cover sheet** (2026-11-24, user) | A page of at most 60 words with a "Retrieved by" or "Measure/Dates of service" line and 2+ label lines (Patient name, Date of birth / DOB, Provider, Measure, Dates of service) (RC; never undone inside a note) | Junk / Cover Page (over 20 words: Junk / Others) |
| 0a | **Model sure of blank** (2026-11-23, user) | DistilBERT p(blank) **over 98%** (`low_content.model_blank_above`; 95% until 2026-11-24); no keep or short-page rule overturns it (RB) | Junk / Others |
| 1 | **Contents page** | "Index" / "Contents" / "Table of Contents" (2026-11-21: also "Documents" / "Document List", a list of the chart's documents by date) as a heading **in the top third of the page** (2026-11-20, user), **followed by** 3+ entries with page numbers or dates: a line ending in a page number (dot leaders, spaces, or a table cell such as Docling's "\| Progress Note \| 12 \|"), "Page 3" / "Pages 4-7", or a page number on a line of its own. The entries must be **at least 40% of the lines after the title** (a note that opens with a "Table of Contents" bar and then has its own content is not a contents page). Checked **before** the keeps, because its entries read like a medication list. The next page carrying the list on is Junk too | Junk / Others |
| 2 | Fax cover sheet | "Fax" plus 2+ routing boxes: Urgent, For Review, Please Comment, Please Reply, Please Recycle, As Requested (even when signed); or a short "Fax" title line with a From and a To label (2026-11-21: the two may share a line, "TO: … FROM: …") | Junk / Letter/Fax |
| 3 | **Short page** | see below: decided by S1–S6, else straight to the classifier (rule 8) | see below |
| 4 | Keeps | **A visual page with a card is decided as a card first** (rule 5, whatever its word count; 2026-11-21, user); then a visual page under 20 words that is not a card; > 30% handwritten (**not on a visual page**, 2026-11-21); Electronic Signature not repeated in the same spot on the previous / next page (and p(junk) < 0.95); lab result; medication list (3+ doses); **clinical content**: 2+ ICD-10 codes, a Social History header, or **2+ Progress Note sections** (2026-11-19) | Main |
| 5 | **Card** | on a printed, visual or uncertain page; see below | Junk / Cards |
| 6 | **Fax header** | "Fax" in a **section header** and **no Electronic Signature** (2026-11-20, user: the only fax letter rule; the "Fax + a letter's closing" rule and the note-content exception are removed). Exception: a page that is **not short** with a **Progress Note page on each side** (previous and next page each with 2+ Progress Note sections) is left to the classifier ("To: … Fax" inside a note) | Junk / Letter/Fax |
| 8 | **Classifier** | The DistilBERT service: JUNK with p(keep) < 0.99 → Junk / its subtype; BLANK → Junk / Others; else Main. A model Invoice is a card only on a card near miss that no form / letter / length guard stopped and no note content (2026-11-19: an anesthesia note read as an invoice was becoming Cards) | its verdict |
| ✓ | **p(keep) 99% check** (2026-11-19, user) | On a page that is **not short**, a rule that would file it **Junk / Letter/Fax or Junk / Cover Page** (rules 2 and 6) stands only while DistilBERT's p(keep) is **under 99%**. At 99% or more the page stays **Main** (rule `KEEP99`). Other junk rules (contents page, cards, the short-page rules, R1 / R2 no-text rules, the classifier) are not overruled. Canon `keep_veto_at` 0.99 | Main |
| 9 | Invoice post-processing | unchanged: a dollar table or invoice wording → Main (Invoice page); a terms page → Junk / Others; a care provider's page with no invoice wording → Main, not an invoice | |

### Rule 3: the short page (2026-11-19)

**Short** = no text line in the middle of the page (25%–75% of the height) and no ink there when
measured: the text sits at the top, at the bottom, or both (canon `contained_page.top_fraction`
0.25, `bottom_fraction` 0.75). A page with no line positions is short only when its content ends in
the top 25%. A page over 30% handwritten, or a visual page, is not judged here (its own keeps apply).

**The page's own lines** (2026-11-21, user). A line is the previous / next page's, not the page's own,
when it is part of a **run of 2+ lines in the same order** on that page (a block carried over,
anywhere), or it is part of the **running header or footer matched from the page edge**: the
page's lines from its top repeat the neighbour's from its top, one for one and in the same order,
and likewise from the bottom; the first line that differs ends the run. A diagnosis continued at
the top of a page is the page's own even when the same diagnosis sits right under the neighbour's
header ("Diagnosis" comes first here), or in the middle of its problem list.
Placeholder values ("None recorded.", "No information", "N/A", "Unknown") are no content either. A
line matches when it is the same (case, spacing, #, *, | and page numbers evened out), differs in one
number ("11:43" / "11:44"; a page count with the same total, "30/43" / "31/43"), or has the same text
with the line breaks different.

The first that matches decides:

| # | Check | Verdict |
|---|---|---|
| SC | (2026-11-21, user) A **document cover sheet**: its own lines are only label / value fields (Date, Type, Subject, Approved By, Comments, Category …; a title line such as "Document Details" aside), 3+ fields, one naming the document (Type / Document Type / Subject / Category), each value 6 words or fewer | Junk / Cover Page |
| SE | (2026-11-21, user) **"End of Report"** is all the page has of its own | Junk / Cover Page |
| SN | (2026-11-23, user) Its only content of its own is a **pointer to another page**: "Content on Next Page", "Continued on the following page", "See next page", "(Continued)", "Please turn over" (the running header / footer and headings aside) | Junk / Others |
| SB | (2026-11-28, user) **Only a header / footer, 1–2 lines**: every OCR line in the header band (top 15%) or footer band (bottom 8%), at most 2 lines at the top and 2 at the bottom, each a running line with a page number or running label (Patient / DOB / Page / Printed / Fax ...) or a line the previous / next page repeats; no signature, provider or credentials. Before SH | Blank |
| SH | (2026-11-23, user) **Only a running header / footer**: every OCR line in the header band (top 15%) or footer band (bottom 8%), each a running line (page number, fax / print stamp, Patient / DOB / MRN / Visit labels, dates, times, numbers; at most 2 other words, a stamp 6), at least one page number or label, and no signature, provider or credentials. Decided before S1–S6, so the dates in the stamp and footer no longer keep it (S1S / S6) | Junk / Others |
| SR | (2026-11-28, user) **Every line on a neighbour**: every text line of the page is a line of the previous or next page (repeated_lines: its running header and footer, however many lines). A provider or a date in that header / footer does not keep it; its own (not repeated) Electronic Signature does. After SB / SH, before S1 | Junk / Others |
| S1 | The **previous page ends in a Progress Note header**: one of its last 3 headers sits in its bottom third. This page carries that section on, **if it has 2+ words on lines of its own** (lines not the previous page's, Docling vs Docling; dates, numbers, headings and running header / footer lines -- a page number or a Patient / DOB / Visit / Printed label -- left out; 2026-11-23, user) | Main |
| S1S | (2026-11-21, user) The **previous page ends in a signature** ("Signed By …", "Signed", "Electronically signed" in its last 4 lines) and this page's own text has a date (its signer and date carried over: "Rajinder Grover on 7/30/2025 at 1:12 PM"); since 2026-11-23 the page must have 2+ words of its own (as S1) and the date must be on a line of content, not a running header / footer line ("Patient: … DOB: … Visit: … Page: 3") | Main |
| S2 | The page has a **Progress Note header and 3+ other words** on **its own lines** (2026-11-20: lines not repeated on the previous / next page; a running "Labs (continued)" header does not count) | Main |
| SF | A **fax routing block**: a fax number ("Fax: (330) 555-0142") and a To / Attn / From line, and no note content (Progress Note header, ICD-10 codes, doses). Checked **before S3**, so a provider named on it ("To: Dr Roe") does not keep it (2026-11-19, user) | Junk / Letter/Fax |
| S3 | An **Electronic Signature**, or a **provider name** (kv_extract), **not in the same spot** (same region and the same name or signature sentence) on the previous / next page: a provider line printed on every page does not count. No provider position known: a provider the previous / next page does not have | Main |
| S4 | Its **own lines** (not repeated on a neighbour) hold **measurements**: glucose / vitamin / lab values with units, doses, ICD-10 codes | Main |
| S5 | **98%+ of its words, in the same order**, are on the previous or next page (each pair compared on the **same OCR engine**: Docling vs Docling, else Doc Intel vs Doc Intel; 2026-11-23, user: Docling first, and the page's own lines too are found on the same engine as the neighbour's) | Junk / Others |
| S6 | (2026-11-20 / 21, user) Its **own lines** (above; each pair on the same OCR engine) and not its own stage 6 section headers; the unique words left, **dates and numbers left out**: **1 or none** → Junk / Others; only section headers, all header words, or **only a title** (1–5 capitalised words, no digits, e.g. "EKG/Stress Test") → Junk / Others; 2–4 → Main | Main / Junk |
| — | 5 or more words left and nothing above | the classifier (rule 8) decides |

**Short page confidence** (2026-11-23, user): any verdict on a short page reads **at most 90%** (`short_page.confidence_cap`).

**LLM flags** (2026-12-06, user; Overview stage 9; replaces the 2026-11-23 short-page LLM judge): pass 2 no
longer calls an LLM. It flags its very unsure pages for the one LLM stage (`llm_assist`, after DOS):
**B1** (2026-12-10, user: only short pages that need debate) a short page that is not Blank where DistilBERT
disagrees with the verdict (p(junk) on the other side of 0.50), or is unsure (p(junk) 0.35-0.65), or the verdict is
under 70% confidence; the flag's `debate` names which. **B3** (2026-12-10, user) a card the card rule found but is not sure of (DistilBERT disagrees with Junk / Cards, the verdict is under 70%, or the p(keep) >= 99% veto kept it Main), short or not: sent with its image, and the LLM's main is used (the card guard skips it). **B2** (a verdict under 90%) is off (`enabled: false`)
(thresholds: `resources/canon/llm_canon.json`). The LLM cannot make a page main when the stage said Blank / Junk and the page has under 8 words that are not on the previous or next page (a repeated letterhead / patient block / footer; `blank_junk_main_min_new_words`), nor a card (Junk / Cards) (2026-12-08, user). **Copies of Blank / Junk pages** (2026-12-08, user): the duplicate check (after continuity) also gives a Main page whose body text is a 100% match of an earlier Blank / Junk page that page's verdict and subtype (`duplicate_of_page_id` the original), unless either is a short page (a page under 25 body words also needs its image to match); and when the LLM stage makes an original Blank / Junk, its duplicates follow (their `llm_*` columns; listed in `llm_assist.csv` as DUP). The flag (code, confidence, rule, p(junk),
short) goes in the verdict's votes and `staging/llm_flags.csv`. With `BLANK_JUNK_LLM=true` the LLM stage asks the
page Main / Junk / Blank with the previous, current and next pages' full layout text on one OCR engine; its answer
replaces the final `blank_junk_classification` row's verdict (reason `llm: ...`), and a page it makes Blank / Junk
drops its DOS / member / provider answers. Off, the flag is listed for review in `staging/llm_assist.csv`. The
GPT-5 request settings are unchanged (`AZURE_OPENAI_REASONING_EFFORT`, API version `2025-04-01-preview`).

### Rule 5: cards (`card_rules.py`)

**Card words are canon** (2026-12-01): `resources/canon/card_words_canon.json` holds every insurance card
group's words, English and Spanish in the same groups (grupo, grupo rx, núm. / número de contrato,
número de miembro, miembro, asegurado, beneficiario, efectividad, copago, deducible, especialista,
emergencia, laboratorio, radiología, farmacia, médico primario; tarjeta as the word "card"), matched
without accents or case. Generic words (plan, hospital) never count on their own.

**Card profile** (2026-12-01, card step 1): every pass-2 page with any card word gets
`card_profile` in `staging/blank_junk.json` (`pass_2.notes`): the groups found, their count, the card
kind, strong yes / no, the gates that stopped it (`under_2_groups`, `no_card_word`, `no_name`,
`too_long`, `text_area`, `form_words`, `letter_words`), card word / name / barcode / stamp yes / no, words,
text-area %, the page type and whether the card rule runs on it at all (`rule_runs`: Printed / Visual /
Uncertain and not a short page). Names and numbers only, never page text; `votes.card` and the R3 reason
now name the groups instead of quoting the matched words. Measured only. `utilities/card_report.py`
counts it against ground truth on the VM.

**Card-specific patterns** (2026-12-01, card step 2, canon `card_specific`; one card rule, no versions):
a copay table (3+ service lines with a $ amount, English or Spanish), a Medicare number (MBI format), an
RxBIN (6 digits after BIN), RxPCN / RxGrp with a value, a member ID with a letter prefix and 6+ digits
next to an ID / Member label, a plan type (HMO, PPO, EPO, Medicare Advantage, Advantage), a Puerto Rico
payer (Triple-S, MMM, MCS, First Medical, Menonita). Each kind found counts as a card group: one that
belongs to a group (`counts_as`: Rx -> pharmacy codes, member ID format -> member id, plan type -> plan
words, PR payer -> payer name) fills that group only when it is missing, never a second count; the copay
table and the Medicare number are groups of their own. Groups with only patterns, no terms: payer id,
payer name, card back.

**Card shape** (2026-12-01, card step 3, `card_shape.py`, canon `card_shape`): on every pass-2 page with a
card profile, numbers only, deciding nothing yet. `shape_image` (OpenCV): 4-sided regions, aspect 1.45-1.75
either way, 5-60% of the page, standing out (fill against the ring round them, or most of the border an
edge), at most 3 long straight lines inside (a table has more); front + back = 2. `shape_text`: the OCR word
boxes grouped into blocks; `card_like` = 1-2 blocks, all card-shaped.

**Strong evidence** (a licence or state ID, 3+ insurance groups, 3+ card-back lines, a Medicare /
other ID card, a barcode with card words; 2026-11-21, user) is decided **before the keeps** on any
page and **waives the text-area guard**: a card scanned into an EHR print has the print's header
and footer around it (the word box 85%+ of the page) and may carry a margin signature stamp.

Unchanged guards: words from two card groups; no form or letter words; ≤ 150 words **per card** (2026-11-21: a page of two licences and an insurance card's front and back gets 150 per card, each licence / ID title and each insurance side counting one, up to 4); text over ≤ 75%
of the page (**not on a visual page**, 2026-11-21: a card photographed to fill the page); the word "card" and a name, **unless the evidence is strong**. Changes on 2026-11-19:

- **Strong evidence needs neither the word "card" nor a name**: 3+ insurance groups (Member ID,
  Group Number, Payer ID, RxBIN / RxPCN / RxGRP, payer name, plan words such as PPO, PCP $0),
  3+ back-of-card lines, a Medicare / SSN / passport / green card / military ID, any licence or
  state ID, or a barcode. (A "UCard" front was missed: "card" inside "UCard" is not the word.)
- **Licence back**: 3 of Class, Restrictions, Endorsements, Corrective Lenses, Donor, DLN, with no
  title, is a licence's back.
- **Back of a card**: "If found, please return", "Please return to", "Customer Service:",
  "Pharmacist help desk / use", plus the earlier lines (For Members, Submit claims to, TTY 711 …).
- **Barcode**: the page image is read with `zxing-cpp` (PDF417 on licences, QR and 1-D codes on
  cards; ~1 MB, no model) on printed / visual / uncertain pages of ≤ 150 words. A barcode with any
  card word or licence field makes it a card.

### Confidence (2026-11-19)

The model's raw probability for the verdict's class (Main p(keep), Blank p(blank), Junk p(junk)),
**whichever rule decided** (no fixed 0.30 any more); without the model 40%. Measured blanks 100%;
pass 1 text rules 95%.

## Confidence and codability (2026-11-19)

- **Confidence** = DistilBERT's probability for the class the page was filed under: Main →
  p(keep), Blank → p(blank), Junk → p(junk). Except:
  - a **rule that flips the model** (the model's top class is Keep and a rule files it Junk /
    Blank, or the model says Junk / Blank and a rule keeps it Main): **40%**;
  - a **short page decided by the short rules** (S1–S6, SF): **60%**;
  - no model (pass 1): the rule's own value (pass-1 rule 95%, measured blank 100%, else 40%).
- **Floor**: no confidence, on any field, is shown below **20%** (a rule that overrides a sure
  model used to read 0.7%).
- **Codability**: a Blank or Junk page is **Non-Codable** in Final, with the Blank / Junk
  confidence.

## Duplicates (after the verdict)

Built 2026-11-11 from the user's `Duplicate_Logic.md`. Code: `dup_rules.py` (the rules),
`stage.py` (rows), `continuity/duplicates.py` (the date-of-service block). Settings: canon
`duplicate_logic` (defaults in `dup_rules.DEFAULTS`). One chart at a time; Main pages only.

1. **Prepare.** Header and footer lines are left out: print stamps, "Page x of y", fax lines,
   and header / footer lines (first 4, last 3) found on 3 or more pages. Only the body is
   compared. The score of a pair is the overlap of their distinct words.
2. **Matches.** Each page against its 3 most similar earlier pages. The earlier page is the
   original.
3. **Hard blocks.** Nothing overrides them:

| # | Block | Never a duplicate when |
|---|---|---|
| 1 | Date of service | both are Progress Note pages and their documents' Final DOS differ (applied in continuity) |
| 2 | Length | word counts differ by more than 10% or more than 20 words |
| 3 | Dates and numbers | any differing word is a date, time or number |
| 4 | Signature | the signature blocks differ (signed vs not, or another signer / date) |
| 5 | Short signed page | either page is signed with under 25 words (even if the images match) |
| 6 | Image | either page has under 25 words, or is a form or handwritten, and the page images do not match |

4. **Exact.** The same text (stray single letters and punctuation aside), at any distance.
5. **Within 3 pages** only an exact match counts.
6. **Runs, more than 3 pages apart, in the same order.** Rule A: a page next to a duplicate of
   the run that matches ≥ 98% is a duplicate too, until the run stops growing. Rule B: three
   pages in a row averaging ≥ 95%, none below 90%, are all duplicates.
7. **Conflicts.** Two partial (not exact) matches to one original: neither is a duplicate,
   both are flagged `Review: Conflict` (reason `duplicate_review: Conflict`). Several exact
   copies are all duplicates.
8. **Labels.** **Yes (to page N)** (flag duplicate); **Partial (to page N)** (stored as Copy of N,
   reason `duplicate_content_of_page_id:N`, a normal Main page): **any 100% match that is not a
   duplicate** -- word for word but stopped by a hard block, or the same distinct words not word
   for word (2026-11-15). N is always the earliest copy and links to that page in review-ui.
   "Page 8 out of 11" is pagination, stripped like "Page 8 of 11" (2026-11-15).

Per page, `blank_junk.json` records label, duplicate, copy_of, rule (Exact / Rule A / Rule B),
score, blocked_by and review.

Pass 1 marks exact copies within 3 pages only (pages under 25 words wait for pass 2).
Continuity applies block 1: a blocked exact duplicate becomes Copy of N, a blocked Rule A / B
duplicate a plain Main page; a later continuity run restores it when the dates agree.

Page images match when 90% of their ink (cropped to where the ink is, 96 x 96) lies on the
other's, one pixel of give (`image_min_match`). Not yet calibrated on real charts.

## Continuity

Off for now: continuity no longer turns a junk page inside a Progress Note back into Main.

## Duplicate detail in blank_junk.json (2026-12-05)

The page x page CSV (`staging/duplicate_similarity_pass<N>.csv`, 2026-11-15 to 2026-12-04) is gone;
an old copy is removed on the next run. Instead each page's `duplicate` record in `blank_junk.json`
has `decision` (Duplicate of page N, Copy of page N, a review conflict, Not a duplicate, Not
compared) and `top_matches`: the 3 most similar earlier pages, each with its similarity, whether it
was an exact match and what the comparison decided (duplicate, blocked by a hard block, below the
thresholds). The summary row shows them as `copy_check` and `compared_with`.


## The service's protocol keep (2026-11-21, user)

The page classifier service forces KEEP on a page its protocol patterns call clinical
(`protocol_retain_clinical_image`: a signature line, record-type words) or demographic
(`protocol_retain_demographic`), whatever the model says. When none of our own keeps fired (rule
4) and the raw model's p(junk) is **95% or more** (`signature_overruled_above`, the bar a
signature already yields to), the protocol keep does not keep it: Junk / the model's subtype.
Below 95% (an Atlas transmittal letter at 72%) the keep stands: such pages are for model training.


## `staging/blank_junk.json` (2026-11-28, user: one debugging file)

`blank_junk_detail.json` is gone (removed on the next run). Per page, in page order:

- `stats` -- page type, visual, handwritten %, ink (no ink, ink in the body and its share, pass 1's
  edge lines: text lines in the top / bottom bands), text (characters, words, lines, text area %,
  where the text ends %, first and last line, headings), signed, provider, member name found, OCR match rate.
- `pass_1` / `pass_2` -- every check of the pass in order (`check_order` at the top): `no`,
  `fired: <why>`, `not reached` (after the one that fired) or `not run` (not for this page / pass);
  pass 2 also the model (`p_keep` / `p_junk` / `p_blank`, top junk label, the service's flag) and
  `short_page` with its own checks (SC ... S6). A pass not run on the page reads `skipped: <why>`
  (handwritten / low quality -> pass 2; settled in pass 1; final keep; no final OCR text).
  `notes`: card, index, fax, keep veto, flipped model, LLM and other side findings.
- `duplicate` -- label, copy_of, rule, score, blocked_by, review, decision, top_matches (the 3 most
  similar earlier pages), the closest page, similarity / overlap.
- `final` -- decision, rule, why, pass, confidence, decision_confidence (continuity's weight), and
  `review`: `review_llm_bj` (with `review_reasons`) or `ok` -- see BLANK_JUNK_V2_LOGIC.md "LLM review".
