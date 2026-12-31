# Blank / Junk: the full logic and every LLM check

Dated 2026-12-30. Written from the code and canon as they stand today, not from the older docs. Where the
code is unclear or contradicts itself, this page says so (marked **Note**).

Code: `core-pipeline/modules/blank_junk/` (`method.py` the ladder, `stage.py` the short route and the files,
`card_rules.py` cards, `llm_cases.py` the LLM checks, `model_bridge.py` the model). Duplicates:
`core-pipeline/modules/continuity/dup_check.py`. Thresholds: `core-pipeline/resources/canon/blank_junk_context_canon.json`.
Prompts: `core-pipeline/resources/canon/llm_scenarios.json` (`bj.*`, `dup.*`) and `llm_packs/*.txt`.

---

## 1. Overview

### Every page gets one of four verdicts

| Verdict | Meaning | What happens downstream |
|---|---|---|
| **Main** | A page of the record, kept for coding | Read by every later stage |
| **Blank** | Nothing on it (or only a header / footer) | **The only verdict that skips extraction** (member, DOS). Non-Codable, page type Others |
| **Junk / subtype** | Not part of the record (cover, fax, request, card ...) | Still extracted (member, DOS, page type are read, since 2026-12-19), but left out of documents (continuity, sequencing) and Non-Codable in Final |
| **Duplicate of N** | The same page printed / scanned again | Decided later, by the duplicates stage. Takes its original's values; skips every later LLM call. Shown as Blank / Junk "No", Duplicate "Yes" |

### Where it runs

| Order | Stage | What it does for blank / junk |
|---|---|---|
| 7 | `kv_extract` | Finds signatures and providers, which the rules read |
| **8** | **`blank_junk`** | The rules + the model decide every page (one pass, stored as **pass 2**). Then the blank / junk LLM checks run (their answers go to Final (LLM) only). Then the Progress Note signature unjunk (below) |
| 13 | `continuity` | Builds the documents; Junk and Blank pages are set aside |
| **13b** | **`duplicates`** | Marks duplicates (stored as **pass 3**). Duplicate LLM checks (DU1-DU9) go to Final (LLM) only |
| 15-16 | `imaging_final`, `llm_final` | Final takes the database verdict; Final (LLM) applies the LLM answers on top |

### Outputs

| Where | What |
|---|---|
| `blank_junk_classification` | One row per page per pass: pass 2 = the blank / junk stage, pass 3 = the duplicates stage. `is_final` marks the highest pass per page (`mark_blank_junk_final`). Columns used: flag (`not_blank_junk` / `blank` / `junk` / `duplicate`), `junk_subtype`, `confidence`, `reason`, `duplicate_of_page_id`, `duplicate_confidence` |
| `reason` | The rule ID and why, ending with the model's chances: `" \| model: keep 85% / junk 12% / blank 2% (JUNK_OTHERS)"` |
| `staging/blank_junk.json` | The debugging file: every check per page (section 7) |
| `staging/llm_answers.json` | The LLM answers kept for Final (LLM) (stage `blank_junk`, stage `duplicates`) |
| `staging/llm_checks.csv`, `llm_usage.csv` | Every LLM question asked, its answer, kept or not, cost |
| `<chart>` junk CSV (`_rewrite_csv`) | Rebuilt from the database after each change |

### Three layers (how review-ui shows it)

- **Extracted / Final**: the rules' verdict (the database row). The LLM never changes these.
- **Final (LLM)** (= the client's Final): Final, plus the blank / junk LLM answers and duplicate LLM answers that passed their guards.

### Post-stage step that does change the database: Progress Note signature unjunk

At the end of the blank / junk stage (`page_classify.stage.unjunk_pn_signature_pages`): a Junk page that the page-type
model reads as **Progress Note / Signature** and that carries a provider's signature (kv_extract's Electronic Signature,
an "electronically signed" line, or "Signature: <name>") becomes **Main**, reason `unjunked_pn_signature:<old subtype>`.
Never a Cards page, and never a page whose reason contains "placeholder for a note", "records vendor",
"records-retrieval", "retrieval cover", "fax cover" or "FAX:".

---

## 2. The rules, in the order they run

**The first rule that fires decides.** Every rule has an ID. The page's text is the best final OCR (Azure Doc Intel,
else Docling). The order is: **Common checks** → one **route** (Visual, Short or General) → **Others** (the model).
After the ladder, two post-steps apply to every route (consent keep, section 2.6; contents continuation, 2.7).

### 2.0 The blank / junk model (DistilBERT)

| Item | Value |
|---|---|
| Model | DistilBERT page classifier `bjc-ocr-v0.3.1+bert`, folder `BLANK_JUNK_MODEL_DIR/bert`; wrapped by the vendored `PageClassifierService` (`modules/blank_junk/model/`) |
| Labels | KEEP, BLANK, JUNK_INVOICE, JUNK_COVER_PAGE, JUNK_RECORD_REQUEST, JUNK_INSTRUCTIONS, JUNK_LETTER_FAX, JUNK_OTHERS |
| Outputs | **p_keep** (KEEP), **p_blank** (BLANK), **p_junk** (all JUNK_* labels summed); **label** = the service's junk subtype (e.g. `JUNK_OTHERS`), empty on a kept page; the service's own **flag** (KEEP / JUNK / BLANK) |
| Input | The Docling page (structure + text) when Docling is the page's text, else cleaned OCR text |
| Without the model | No probabilities; O1 says "page classifier unavailable -> Main (review)", confidence 0.40 |

**The service's own flag** (vendored decision config `model/configs/default.json`): it only says JUNK or BLANK when
p_keep is **at most 0.10** (`keep_veto_prob`), the single top junk / blank label is **at least 0.85**
(`junk_blank_min_confidence`), and its confidence is **at least 0.70** (`min_flag_confidence`); otherwise KEEP with review.
It also has its own "protocol keep" (clinical image / demographic words force KEEP), pre-model routing for empty or
unreadable text (with its own invoice / shell / end-of-record rules), and "admin rules" (contents page, header only)
that can turn KEEP into JUNK. Our wrapper turns an admin-rule JUNK back into KEEP when the page has lab results or a
clinical list (problem / medication list, ICD-10 code, dose).

**Where the model decides or matters:**

| Place | Use |
|---|---|
| R4c, S-route RB | p_blank cut-offs |
| R4g | p_junk over 0.50 needed |
| G3 | a signature does not keep the page when p_junk ≥ 0.95 |
| O1 | the service's flag decides |
| O3 veto | p_keep ≥ 0.99 turns a junk rule (tier 1 / tier 3, General and Visual routes) into Main |
| Confidence | almost every confidence is the model's p for the chosen class (section 6) |
| In the reason | `reason_with_model` appends `" \| model: keep X% / junk Y% / blank Z% (label)"`; the label part only when there is one |

### 2.1 Common checks (every page)

Two guards: a page with a **provider** (kv_extract's provider, or "Name Credential" in the text) or **any date** on it
is never blanked by R1a-R1c / R2v. The text rules R1e-R2b are skipped on a visual page, a page with handwriting
**≥ 5%**, a provider, an Electronic Signature, or a credential (MD, NP, PA-C ...).

| ID | Condition | Verdict | Confidence |
|---|---|---|---|
| R1a | Stage 1 found no ink (and no provider / date) | Blank | 1.00 (measured) |
| R1b | Stage 1 typed the page Blank and the text has under 15 characters | Blank | 1.00 |
| R1c | Not visual, no text at all | Blank | 1.00 |
| R2v | Stage 1 typed it Visual and the text has no letter or digit | Junk / Others, final: never sent to the LLM (2026-12-30) | 1.00 |
| R1d | Page image: at most 1 text line in the top band (15%) and at most 1 in the bottom band (8%), at least one in all, no ink between; text ≤ 4 lines; no credential, not signed, no provider, no "signed by / electronically signed / signature:" line | Blank | 1.00 |
| R1e | The word "blank" on a page under 30 characters | Blank | 0.95 |
| R1f | "Intentionally left blank" / "this page left blank" / "blank page" / "no content on this page" / "page not used", page ≤ 25 words | Blank | 0.95 |
| R2a | A cover mark (accept, accepted, unaccept, unaccepted, cover, copia) on a page under 10 words | Junk / Cover Page | 0.95 |
| R2b | "End of Report" on a page under 25 words | Junk / Cover Page | 0.95 |

Then the route: **Visual** if stage 1 typed it visual **and** it has under 20 words; else **Short** if the short-page
test says so; else **General**.

### 2.2 Visual route (visual page, under 20 words; the model is not asked)

| ID | Condition | Verdict | Confidence |
|---|---|---|---|
| R3 | Filled Signature Log: "Signature Log" in a section header or the first 8 lines, and handwriting ≥ 20% | Main (Page Type Signature Page / Signature Log) | rule strength via the model's p |
| V1 | The card rule finds a card (section 3.1) | Junk / Cards (O3 veto applies: p_keep ≥ 0.99 → Main, review) | evidence formula |
| V3 | Picture content (2026-12-31): a tracing (ECG / EKG, QRS, aVR, mm/s, Hz), a test / imaging report title (ultrasound, x-ray, echocardiogram, impression, findings ...) or 2+ measurements with units -- `blank_junk_context_canon.json` `visual.picture_content` | Main, not asked | model p(keep) |
| V2 | Under 20 words, every line fax routing ("To:", "Faxed on"), a stamp or a barcode (VFAX, 2026-12-30) | Junk / Others | 0.95 |
| V6 | Anything else (2026-12-31) | Main; any text: asked `bj.visual_unsure` (B12: main / junk / blank, covers cards, photos and tracings) | model p(keep) |

### 2.3 Short route

**Short page** = no text line in the middle of the page (25%-75% of the height) and no ink there, i.e. text only at the
top and / or bottom. **Also short** (2026-12-27): a page whose every line repeats the previous or next page,
at most 100 words, not signed (`header_only`). **Never short**: handwriting over 30%, a visual page, or a page with a
"Financials" heading (goes General). No line positions known: short only if the content ends in the top 25%.

**The page's own lines**: lines not on the previous / next page (the running header / footer matched from the page
edges, compared on the same OCR engine: Doc Intel, then Docling, then Tesseract; lines match at 85%+ similarity, digits
evened out), and not placeholder values ("None recorded.", "N/A"). Previous / next = the nearest page that is not empty.

The short route runs these, first that fires wins:

| ID (stored) | Condition | Verdict |
|---|---|---|
| S20a | "Retrieved by" / "records retrieval" / "retrieval request / cover / vendor" anywhere | Junk / Cover Page |
| S20b | A line saying the note is not in the chart ("note ... not downloaded / retrieved / received / available / imported / scanned / attached", "unable to download ... note", "Not Downloaded", "click here to view (original file)") -- even when signed | Junk / Others |
| S20c | The word "Advantmed" on a line that is not a fax header line; or a records vendor's release page ("download your records", "record locator", "secure release", "rq.link"; canon `records_vendor_release`) | Junk / Record Request/Transmittal |
| S22 | Covering / transmittal letter (2026-12-30): "please see attached", "mutual patient", "were included in the letter", "this document contains the following records", or From + To + a fax confidentiality notice; no ICD-10 code, dose, Progress Note section or result (canon `covering_letter`) | Junk / Letter/Fax |
| S23 | Only a print stamp, "Printed by <provider>, MD <date>" (2026-12-30) | Junk / Others |
| S21 | Unsigned page whose last line above the footer is a note / report title, singular or plural ("Operative Note", "Office Note(s)", "Reports", ≤ 5 words; not a billing / invoice / statement title); or (2026-12-30) a filled section bar: at most 2 own lines, each ≤ 6 words, no date / stamp / next-page pointer, under a header that repeats on the next page | Junk / Cover Page (then the LLM checks it, B3) |
| S19 | A care-timeline event line of its own ("06/10 Discharged") under a "Care Timeline" title here or in the previous page's last 8 lines | Main |
| S7 | The previous page ends in a section (its last Progress Note header in its bottom third, a Care Timeline title in its last 8 lines, or a boxed section name in its last 4 lines) and this page has any line of its own (3+ letters) | Main |
| RB | Model p_blank **over 99.5%** (`model_blank_is_blank_above`), page not signed | Blank |
| S4 | Every line in the top 15% / bottom 8%, at most 2 at the top and 2 at the bottom (any number when every line repeats on a neighbour: stacked fax + EHR headers, 2026-12-30), each a running line (page number, Patient / DOB / Page / Printed / Fax label) or repeated on a neighbour; no signature, provider or credential | Blank |
| S5 | Every line in the edge bands, each a running line (labels, dates, times, numbers, at most 2 other words; a fax / print stamp 6), at least one page number or label; unsigned | Junk / Cover Page (Others if over 20 words) |
| S6 | Every line is on the previous / next page's edge run (running header / footer). A provider, date or signature inside it does not keep it | Junk / Others |
| S17 | 3+ lines shared with a neighbour, and of its own nothing or one title-like line (≤ 6 words, capitalised, no date / number / sign-off / clinical term). Not with its own unrepeated signature or any handwriting | Junk / Others |
| S1 | Document cover sheet: own lines only label / value fields (Date, Type, Subject, Approved By, Document Name, Provider ...), 3+, one naming the document | Junk / Cover Page |
| S2 | "End of Report" is all of its own | Junk / Cover Page |
| S3 | Its only own content is a pointer ("Continued on next page", "See next page", "(Continued)", "Please turn over") | Junk / Others |
| S11 | Electronic Signature (or "Legal Authenticator", 2026-12-30) not repeated in the same spot on a neighbour; or a provider not in the same spot on a neighbour (not a "Provider:" field inside a cover box, not a "Dear <name>" addressee, not the name in a "Printed by" stamp) | Main |
| S12 | Own lines hold doses (3+, or 2 + a medication word), a lab result, an ICD-10 code, or 2+ measurements with units | Main |
| S7 | The previous page ends in a Progress Note header (one of its last 3 in its bottom third) and this page adds 2+ words of its own | Main |
| S8 | The previous page ends in a signature (its last 4 lines) and this page's own lines carry a date (not a running line), 2+ own words | Main |
| S9 | A Progress Note header on its own lines + 3 other words | Main |
| S10 | Fax routing: a fax number + a To / Attn / From line, and no note content (PN header, ICD-10 code, doses) | Junk / Letter/Fax |
| S13 | 98%+ of its words, in order, are on the previous or next page (same engine) | Junk / Others |
| S18 | Every own line is a block repeated in the middle of a neighbour (a visit's diagnoses reprinted) | Junk / Others |
| S16 | Under 15 characters, no provider, no date | Junk / Others |
| S14 | Words left on its own lines (dates and numbers out): 0-1 → Junk / Others; only its section headers → Junk / Others; all header words → Junk / Others; only a title → Junk / Others; 2-4 → to the model; 5+ → to the model | Junk / Others or → O1 |
| S15 | Nothing fired | → O1 (the model) |

- Short pages have **no O3 veto** (the model cannot keep a short-rule junk).
- **Every short verdict is capped at 0.90** confidence (`short_page.confidence_cap`).
- The General-route junk rules R4b-R4i **do not run on short pages**; only the short route's own versions do.
- S20 is split (2026-12-30): S20a retrieval sheet, S20b note not in the chart, S20c vendor page. RB is its own check
  ID ("RB"), not "R4c".
- **The page's FRAME** (2026-12-30, `stage.frame_split`, the own-lines logic above, on every page): its own lines and how
  many lines it shares with each neighbour. Counts are in `votes.frame`; the lines stay in memory (the LLM's FACTS).

### 2.4 General route (every other page)

Tier 1 (strong junk; then the O3 veto and the invoice check apply), Tier 2 (keeps), Tier 3 (weak junk; veto and
invoice check apply), Tier 4 (the model).

| Tier | ID | Condition | Verdict | Veto? |
|---|---|---|---|---|
| 1 | R4a | A "Financials" / "Financial Summary" heading (a line alone or a section header) | Junk / Others | yes |
| 1 | R4b | Retrieval cover sheet: ≤ 60 words, a "Retrieved by" or "Measure / Dates of service" line, 2+ label lines (Patient name, DOB, Provider, Measure, Dates of service) | Junk / Cover Page (Others if over 20 words) | yes |
| 1 | R4j | Records vendor's release page ("download your records", "record locator", "secure release", "rq.link") (2026-12-30) | Junk / Record Request/Transmittal | no |
| 1 | R4g | A line of ≤ 14 words saying the note is not in the chart (incl. "click here to view"), **and** model p_junk over 0.50 (no model: does not fire). A placeholder phrase also skips G3 | Junk / Others | no |
| 1 | R4h | "Copia de Expediente / del Record" title, page ≤ 150 words, not signed | Junk / Cover Page | no |
| 1 | R4c | Model p_blank **over 98%** | Junk / Others (never Blank on a long page) | no |
| 1 | R4d | Contents page: "Index / Contents / Table of Contents / Documents / Document List" (or "... Contents") as a title, 3+ entries with page numbers or dates, entries ≥ 40% of the lines after it; a title lower than the top third needs 8+ entries and 60% | Junk / Others | yes |
| 1 | R4d | EMR record cover: a "Total Pages N" row + a section with a page range, ≤ 150 words | Junk / Others | yes |
| 1 | R4e | Fax cover sheet: "Fax" + 2 routing boxes (Urgent, For Review, Please Comment, Please Reply, Please Recycle, As Requested), or a short Fax title + From + To | Junk / Letter/Fax | yes |
| 1 | R4k | Covering / transmittal letter, no clinical content (as S22) (2026-12-30) | Junk / Letter/Fax | no |
| 1 | R4l | Only a print stamp, "Printed by <provider>" (2026-12-30) | Junk / Others | no |
| 1 | R4m | A filled section bar (as S21's) under the running header (2026-12-30) | Junk / Cover Page | yes |
| 1 | R4f | Records request letter: 2 different request phrases ("request for medical records", "risk adjustment", "dear provider", "chart retrieval" ...) and no ICD-10 code; or the word Advantmed off a fax header line | Junk / Record Request/Transmittal | yes |
| 1 | R4i | EMR document cover (≤ 150 words, no ICD-10, not signed): "content on the following page", 2+ fields (Document Type, Service Date/Time, Result Status, Document Subject, Sign Information), or a category bar (Consents, Notes, Scanned Documents ...) in the last 4 lines | Junk / Cover Page | yes |
| 1 | G1 | A card on a page stage 1 typed visual (20+ words) | Junk / Cards, confidence 0.95 | **no** (model cannot keep it) |
| 1 | G1 | A card on strong evidence (licence / state ID, 3+ insurance groups, 3+ card-back lines, Medicare / other ID, barcode) | Junk / Cards | yes |
| 2 | R3 | Filled Signature Log (as 2.2) | Main (Signature Page / Signature Log) | |
| 2 | G2 | Handwriting over 30% (not a visual page) | Main | |
| 2 | G3 | Electronic Signature, not repeated in the same spot on a neighbour, and p_junk under 0.95; or signed by the patient (a sign-off line naming the member) whatever the model says | Main | |
| 2 | G3a | "Document Information" + ("Legal Authenticator" or "Encounter Providers") + "Encounter Date" with a date (2026-12-30); after its note's end continuity files it Additional | Main | |
| 2 | G4 | Lab result: a term from each of Lab / Reference Range / Value; or a "Lab Results" title + 3 value lines | Main | |
| 2 | G5 | Medication list: 3+ doses, or a medication word + 2 | Main | |
| 2 | G6 | 2+ ICD-10 codes, 2+ Progress Note sections, or a Social History header | Main | |
| 3 | G7 | Any other card (printed / uncertain page) | Junk / Cards | yes |
| 3 | G8 | "fax / faxed / facsimile" in a section header and no keeping signature. Not when the previous and next pages are both Progress Note pages (2+ sections each): then the model decides | Junk / Letter/Fax | yes |
| 4 | O1 | The model (2.5) | its verdict | |

**O3 veto** (`keep_veto_at` 0.99): a tier-1 / tier-3 junk with model p_keep ≥ 0.99 becomes **Main (review)**, reason
`O3: <rule> would junk it ...`. Not for R4c, R4g, R4h, the visual-page G1, Blank verdicts or short pages.

**Invoice check on tier 1 / 3** (2026-12-21/23): before the veto, a junk verdict (not Cards) with invoice evidence becomes
**Main, Page Type Invoice / Invoice Page** (rule O2): I1 a dollar amount in a table + an invoice title or line; I3 an
invoice title + 2 lines with $ amounts; I4 the word Invoice + 2 different invoice lines (Bill To, Amount Due, You Owe,
Invoice #, Due Date, copy fee ...). Not on a payment terms page without a table.

**Cover → Others**: any Junk / Cover Page verdict on a page over 20 words becomes Junk / Others, except S1, S2, S21, R4h.

### 2.5 Others (O1 the model; O2 invoice)

| Service says | Result |
|---|---|
| No model | Main (review), confidence 0.40 |
| KEEP by protocol keep, but p_junk ≥ 0.95 and p_keep < 0.99 | Junk / the model's subtype (then the invoice step) |
| JUNK, p_keep ≥ 0.99 | Main |
| JUNK | Junk / its subtype (JUNK_COVER_PAGE → Cover Page; JUNK_RECORD_REQUEST / COVER_REQUEST → Record Request/Transmittal; JUNK_INSTRUCTIONS → Instructions; JUNK_LETTER_FAX / FAX_TRANSMISSION → Letter/Fax; JUNK_INSURANCE_ID → Cards; else Others). A model "Invoice" on a card near miss (only card guards stopped it, no note content) → Cards |
| BLANK (on a page with text) | p_junk > p_keep → Junk / subtype (review); else Main (review). Never Blank |
| KEEP | Main |

**O2 invoice step** (`_keep_invoice` and `invoice_evidence`): a model Junk / Invoice is **Main, Page Type Invoice**
(terms pages are kept too since 2026-12-14). A model invoice with no invoice wording but a care provider's name
(hospital, clinic, surgery center ...) → Main, page classification decides (confidence 0.30, "flipped"). There is **no
Junk / Invoice** subtype: anything still stored as invoice shows as Junk / Others.

### 2.6 Post-step: consent keep (all routes)

A Junk verdict (not Blank) on a page of 60+ words with a consent / authorization / privacy notice / patient rights /
advance directive / financial policy title in its first 8 lines, and no records-request wording → **Main** (rule CONSENT).

### 2.7 Post-step: contents page continued

A page that reached the model, right after an R4d contents page (not an EMR record cover), with 2+ entry lines
(page numbers or dates) and at most 120 distinct words → **Junk / Others**, reason "R4d contents page continued".

---

## 3. Junk subtypes

| Subtype | Made by |
|---|---|
| **Cover Page** | R2a, R2b, R4b, R4h, R4i, S1, S2, S5, S20 (retrieval), S21; model JUNK_COVER_PAGE; LLM "cover" answers |
| **Record Request/Transmittal** | R4f (request letter, Advantmed), S20 (Advantmed); model JUNK_RECORD_REQUEST / JUNK_COVER_REQUEST |
| **Instructions** | model JUNK_INSTRUCTIONS only |
| **Letter/Fax** | R4e, G8, S10; model JUNK_LETTER_FAX / JUNK_FAX_TRANSMISSION |
| **Cards** | V1, G1, G7 (card rule); model JUNK_INSURANCE_ID; card near miss on a model invoice |
| **Others** | R2v, R4a, R4c, R4d, R4g, S3, S6, S13, S14, S16, S17, S18, S20 (placeholder); Cover Page over 20 words; model JUNK_OTHERS; any leftover "Invoice"; the LLM's "Continuation" |
| (Invoice) | Not a junk subtype since 2026-12-21: an invoice is Main, Page Type Invoice |

### 3.1 The card rule (`card_rules.detect`)

Runs on pages stage 1 types printed, visual or uncertain, never on short pages. Card words are canon
(`card_words_canon.json`, English and Spanish). A card needs:

- words from **2+ insurance groups** (Member ID, Group, RxBIN/PCN, payer, plan words, copay table ...), or 3+ card-back
  lines, or a Medicare card, or a licence / state ID title + 2 licence fields, or 3 licence-back fields, or a barcode
  (read from the image on pages ≤ 150 words) with any card word, or an SSN / passport / green card / military ID;
- **no form words** (blanks to fill, "relationship to insured", "emergency contact", "sign here", "I authorize" ...);
  no letter / statement words unless the evidence is strong;
- **≤ 150 words per card** (up to 4 cards a page);
- unless strong: the word "card" (or "tarjeta"), a name (a Name label or the member's name found), and text over at most 75% of the page (not checked on visual pages).

Strong evidence = 3+ insurance groups, 3+ back lines, Medicare / other ID, licence, or barcode. On a visual page a
licence / state ID needs only its own words.

---

## 4. Duplicates (pass 3, after continuity)

Decided only by the `duplicates` stage (2026-12-23, "one decider"). Blank pages never take part; Main and Junk do.

**Text** = body only (header / footer lines on 3+ pages, print stamps, "Page x of y" removed; OCR misreads 0/O, 1/l/I,
5/S, 8/B folded); Docling, else the first engine both pages have. **Page score** = word 3-gram overlap over the longer
page. **Short** = 100 body words or fewer. **Range**: copy and original never more than 50 pages or 10% of the chart
apart, whichever is larger.

### Cases (tried in this order: 1, 4, 2, 3; a paired page is not tested again)

| Case | What | Code says Yes (Final) | Sent to the LLM (Final (LLM) only) | Never |
|---|---|---|---|---|
| 1 Whole encounter copy | Same Final DOS, same page count, page k vs page k | Every pair 0.98+, no hard block | otherwise goes to Case 4 | Final DOS differ |
| 4 Contained | An encounter or run inside another (same DOS or one missing, same header provider; 20+ shared 5-grams) | Never in code | Group score 0.90+: DU1 near copy, DU2 contained / reflowed, DU3 partial run; loose page 0.95+: DU6 | Group score under 0.90 |
| 2 Standalone page | A page that is its own encounter | 100% match, not short, no hard block | 0.95-<1.00 (DU4); short at 100% after a duplicate (DU4); handwritten / poorly read with ink 0.90+ and text 0.80+ (DU4); 3+ pages matching each other (DU8) | A page from the middle of a multi-page encounter; under 0.95 |
| 3 Junk repeat | A Junk page, or a Main page copying a Junk page | Not short, 0.98+, no hard block | Not short 0.95-0.98; short (0.95+) after a duplicate (DU5) | A short page after a non-duplicate |

Visual pages: 100% text + ink overlap 0.90+, no block → duplicate in code, short or not.

### Hard blocks

| Block | Rule | Sent as a possible misread (DU7) |
|---|---|---|
| Final DOS | The encounters' Final DOS differ | never |
| Dates / numbers | A date or number differs | every differing word within 2 characters |
| Signature | One signed and one not, or another signer | both signed, signer within 2 characters |
| Provider | Header provider differs | never |
| Length | Shorter page under 90% of the longer | never |
| Image | Short / form / handwritten page, ink overlap under 90% | ink 75-90% |

Also DU7: same image hash, other OCR text. DU9: a page repeated inside its own encounter at 0.98+.

### Labels and what gets stored

- A Main duplicate: flag `duplicate`, `duplicate_of_page_id` N, reason `duplicate_of_page_id:N (case, score, distance, decided by code; found after continuity)`. It joins its original's document.
- A duplicate Junk page stays Junk with the pointer added. A Main page copying a Junk page becomes Junk with the original's subtype.
- "Copy of N": a 100% match a hard block stopped (not a misread): stays Main, a pointer only, scored No.
- Confidence: Case 1 the lowest pair score, Cases 2/3 the page score, LLM its own; × distance factor (1 up to 5 pages apart, −0.005 a page after, floor 0.80; an earlier page as copy of a later one ×0.80); never under 0.30.

### Duplicate LLM checks (switch `LLM_DUPLICATES`, default on; call group 9; uncapped; images 1536 px)

An answer counts only at confidence **0.90+**; it changes **Final (LLM) only**. Every prompt carries the CORE and DUP packs.

| Case | Scenario | Sees | Question (quoted) | Answer |
|---|---|---|---|---|
| DU1 | `dup.near_copy` | each encounter's first page + up to 3 least-matching pairs | "Is visit B visit A printed again, page for page?" | duplicate yes/no, original, differs |
| DU2 | `dup.contained` | first pages + up to 3 mapped pairs (Assessment / Plan first) | "Is visit B the same visit as A, printed again or contained in A?" | same |
| DU3 | `dup.partial_copy` | up to 4 pairs | "Is this run of B pages a copy of the A pages they match?" | same |
| DU4 | `dup.standalone_near` | both pages | "Is page B page A printed or scanned again?" | same |
| DU5 | `dup.junk_repeat` | both + B's previous page | "Is page B page A again (a repeated cover, fax or separator page in a copied run)?" | same |
| DU6 | `dup.loose_page` | both pages | "Is page B (a page on its own) a copy of page A, a page of a visit?" | same |
| DU7 | `dup.blocked` | both pages, the block named | "The pages match but a check found a difference ... Is page B page A printed or scanned again?" | same |
| DU8 | `dup.group` | up to 4 pages A-D | "These pages all match each other. Which pages are copies of which?" | copies list, own_pages |
| DU9 | `dup.within_encounter` | both + the encounter's first page | "Page B repeats page A inside the same visit. Is B the same page scanned again?" | duplicate yes/no |

DUP pack key lines: "Two pages are DUPLICATES only when the second is the same page printed, faxed or scanned again: the
same visit, the same date of service, the same provider, the same content in the same order." Not duplicates: "any
different date, time, value, result or tick, even one"; signed vs unsigned; the same template for another visit; an
addendum or later print; "a page that is part of a Progress Note ... (not its first page): answer no unless the earlier
pages of that note are copies too"; copied-forward text. "Answer yes only at 0.90 or more; when unsure, answer no."

---

## 5. The blank / junk LLM checks

### Switches and budget

| Item | Value |
|---|---|
| Switch | `BLANK_JUNK_LLM` (**default off**), under the master `LLM_ENABLED` (default on); needs `AZURE_OPENAI_ENDPOINT` / `_KEY` / `_DEPLOYMENT` |
| Budget | None: every page that fires is asked (`cap: uncapped`, call group 3). Pages batched per chart |
| Where | Inside the blank / junk stage, after the rules (`llm_cases.run`) |
| Off | The case is still logged in `llm_checks.csv` as "not sent" |
| One case per page | `detect()` returns the first case that fits, in the order below |
| Images | 1024 px; `this` page always (no image of this page = not asked) |
| Effect | **Final (LLM) only** (via `staging/llm_answers.json`). Extracted and Final keep the rules' verdict |
| Confidence | the LLM's own, **capped at 0.90** (`after_llm_capped`) |

### Which pages go (`detect`, in order)

Never sent: an R4g placeholder already junked; a page the invoice step kept (O2 / invoice evidence); an R2v page (Visual,
no letter or digit in its text: its Junk / Others stands, 2026-12-30); a **frame-only** page (not visual): no own line,
or every own line under 3 words (2026-12-30). Duplicates are found later (13b), so there is no duplicate check here.

Every case's FACTS carry the frame: `own lines: ...; shared with previous: n of total; shared with next: n of total`, and
the rule "own lines: none -> answer junk (or blank); continues_note false" (2026-12-30).

| # | Task → scenario (case) | Trigger | Images sent |
|---|---|---|---|
| 1 | `bj_invoice` → `bj.invoice` (B11) | Page junked as Record Request/Transmittal with invoice signs and an amount (a vendor's invoice for the records, 2026-12-30); or a junked page with an invoice keyword (invoice, amount / balance / total due, you owe, remit to, bill to ...) **and a real amount** ($ figure or 0.00; "Amount Due TBD" alone does not fire), not a payment terms page | this |
| 2 | `bj_low_confidence` → `bj.visual_junked` (B2) | Page the rules / model junked **as Invoice** (code CODE_INVOICE) | this |
| -- | (stop) | Page over **50% handwritten**: nothing below is sent | |
| 3 | `bj_placeholder` → `bj.placeholder` (B16; **Skip since 2026-12-31**, never sent) | **Kept** page with a "note not downloaded / not retrieved" line of ≤ 14 words | this |
| 4 | `bj_card` → `bj.card` (B7) | Visual page junked as Cards | this |
| 5 | `bj_low_confidence` → `bj.visual_junked` (B2) | Visual page junked (not Cards), except R2v | this |
| 5a | `bj_card` → `bj.card` (B7) | Visual page the visual route kept (V2) with any text (2026-12-30) | this |
| 6 | `bj_visual_unsure` → `bj.visual_unsure` (B12) | Visual page kept or blanked with confidence under **0.50** | this |
| 7 | `bj_card` → `bj.card` (B7) | Card found but page not junked; or any page junked as Cards | this |
| 8 | `bj_contents` → `bj.contents` (B8) | Kept page that R4d found as a contents page (vetoed by p_keep, or `index_page` recorded) | this |
| 9 | `bj_title_cover` → `bj.short_header_end` (B3) | Junked by S21 (title box) | this + next |
| 10 | `bj_title_cover` → `bj.short_header_end` (B3) | Junked by R4i (EMR document cover) | this + next |
| 11 | `bj_spill_over` → `bj.short_junked` (B5) | **Every** short page junked, by any rule or the model | previous + this |
| 12 | `bj_unreadable_junked` → `bj.unreadable_junked` (B14) | Junked page whose OCR engines agree on under **50%** of words | this |
| 13 | `bj_short_kept` → `bj.short_kept` (B13) | **Every** short page the rules kept, except those kept by S7 / S8 / S11 / S19 (and "S1") | previous + this + next |
| 14 | `bj_unsure` → `bj.unsure` (B15) | Any other page with confidence under **0.50** (not kept by S7 / S8 / S11 / S19) | previous + this + next |

Also, before sending: a **kept** page with a clinical list heading (Visit Diagnoses, Problem List, Medications, Care
Timeline, Assessment, Plan ...) of its own, or carried on from a Main previous page, is **not sent at all**.

### Guards on the answer (`llm_cases.run`, then `final_stage`)

An answer is **not used** (logged "rejected") when:

1. It changes the verdict (the flag, or the junk subtype) and the LLM's own confidence is under **0.90** (`SURE_TO_CHANGE`), "not sure enough".
1a. (2026-12-30) It makes Main a page the rules junked as Record Request/Transmittal (an `invoice` answer to `bj_invoice` aside).
1b. (2026-12-30) It makes Main a frame-only page ("frame only").
1c. (2026-12-30) It makes Main a junked / blank visual page without `proof` (a quote of printed clinical text) found in its OCR text, `bj_card` aside.
2. It junks / blanks a **long** (not short) page the rules kept -- unless the task is `bj_placeholder` or `bj_contents`, or `bj_unsure` on a page of ≤ 50 words.
3. It junks a kept page carried on from the previous page's section (short rule "S1", or a carried list header).
4. It junks a kept page with an e-signature line (except `bj_placeholder`), or the LLM itself said `signed: true`.
5. (Final (LLM)) It junks a page Final keeps signed, a Progress Note / Signature, Demographics or Invoice page -- unless the task is `bj_placeholder`, `bj_card` or `bj_contents`.

How a used answer is mapped:

| Task | Answer → verdict |
|---|---|
| bj_card | card_front / card_back → Junk / Cards; not_card → Main |
| bj_invoice | only invoice / junk / main (any other answer = no answer); invoice → Main, **Page Type Invoice / Invoice Page**, Non-Codable, DOS = the LLM's invoice date if printed on the page (else the DOS stage's), locked against later LLM changes; junk → Junk / its subtype (else the page's own); main → Main |
| bj_contents | contents → Junk / Others; not_contents → Main |
| bj_title_cover, bj_short_kept | cover / junk → Junk / Cover Page (unless a subtype given); not_cover / main → Main |
| others | main / junk / blank as given; subtype mapped to the stored names ("Continuation" → Others) |
| invoice-junked (row 2) kept junk | Junk / Others |
| every task | `continues_note` never decides (2026-12-30): only the verdict sets main / junk / blank |

In Final (LLM): a page made Blank / Junk loses its page type (Others / Others), DOS, encounter type and specialty and is
Non-Codable; a page made Main again takes the previous Main page's type, codability, encounter type, DOS and specialty
(else its own classification). Separately, a readability LLM answer "blank" at 0.90+ makes the page Blank in Final (LLM)
when the blank / junk LLM said nothing.

### The prompts (live)

Each system prompt is built from packs: `<<CORE>>`, `<<FRAME>>`, `<<MAIN>>`, `<<JUNK_BLANK>>` (B7 and B11 use CORE only;
B8 CORE + FRAME; B2 / B12 CORE + FRAME + JUNK_BLANK). Key pack lines:

- **CORE**: "Answer only from what you are given; never guess a value not shown." "confidence 0-1: 0.95+ only when the page states it plainly." "The previous or next page, when given, is context: never take a value from it." "judge only what is printed on the this page ... your reason must name something visible on THIS page." Spanish pages answered in English.
- **FRAME** (set aside): fax and print stamps, letterhead, patient banner, report title, "Page N of N", EMR / HIE printout headers, lines repeated from the previous page's header or footer.
- **MAIN**: "MAIN when the body concerns the patient's care, even one line": clinical content, "electronically signed, unless it is a placeholder", "the rest of the previous page's note, box or list carried over", and any other page about the patient including "an invoice, bill, statement or notice to the patient".
- **JUNK_BLANK**: "JUNK only when MAIN finds nothing. An invoice, bill or statement is always MAIN, never junk": retrieval sheet → Cover Page; records request / RADV / Advantmed → Record Request/Transmittal; fax or cover sheet, unsigned faxed letter → Letter/Fax or Cover Page; placeholder → Others ("its provider, date or e-signature line describes the missing note"); contents / index / separator → Others; only the FRAME or a title for the next page → Cover Page; an empty table ("No Records Found") → Others, "never makes the page main"; card → Cards; a photograph with no clinical text → Others. "BLANK: no text at all, or only stamps". "Change the verdict you were given only at confidence 0.90 or more."

| Case | Scenario | Question and decision rules (summarised; quotes are the prompt's) | Allowed answers |
|---|---|---|---|
| B2 | `bj.visual_junked` | "This picture page (under 25 words) was junked. Is it main, junk or blank?" A tracing, marked-up diagram, chart of measurements or image with a printed report → main; a photograph with no clinical text → junk, Others; scanner artefact / logo / separator → junk, Others; a card → junk, Cards. FACTS: junked as, confidence, model class | main / junk / blank, junk_subtype |
| B3 | `bj.short_header_end` | "This short page ends with a header. Is the header only a cover or title for the next page, with nothing of the page's own above it (junk), or does the page hold content of its own (main)?" Anything MAIN above the header → main; nothing above and the next page starts what the header names → junk, Cover Page | main / junk, covers_next_page |
| B5 | `bj.short_junked` | "This short page was junked. Does it hold anything of its own, or carry the previous page's note on (main), or is it only the frame, a title or a cover (junk)?" "Shared words are normal"; anything MAIN even one line → main | main / junk, continues_note |
| B7 | `bj.card` | "Is this page an ID or insurance card, front or back?" Card signs: licence, Medicare / plan card, member services numbers, Rx BIN/PCN/Group, magnetic stripe or barcode; a boxed report or label is not a card; "A tracing ... is never a card" | card_front / card_back / not_card |
| B8 | `bj.contents` | "Is this a contents page: a table of contents, an index, or a list of the records sent, with no clinical content of its own?" "Answer not_contents only at confidence 0.90 or more." | contents / not_contents |
| B11 | `bj.invoice` | "Is this page an invoice, a junk page, or a page of the medical record?" invoice = a bill (title, number / date, Bill To, priced lines, totals; a records copy-service invoice is an invoice); junk = terms, request letter, cover, transmittal, instructions; main "ONLY a page of the patient's medical record ... that mentions a charge ... in passing". "Payment terms and conditions are junk, never an invoice." A records vendor's release / download page → junk, Record Request/Transmittal, "never main". "Your verdict must agree with your reason." | invoice / junk / main, invoice_date, junk_subtype |
| B12 | `bj.visual_unsure` | "The rules are unsure about this picture page. Is it main, junk or blank?" As B2, plus "Nothing on the page but specks or a faint edge: blank." | main / junk / blank |
| B13 | `bj.short_kept` | "The rules kept this short page. Is it only a cover or title page for what follows (junk, Cover Page), or does it hold information of its own (main)?" Carried-over note → main; "Information the next page does not already show -- an encounter or visit date, a provider, vitals ..." → main; only a title / cover → junk, Cover Page; "Unsure: main." | main / junk, continues_note, covers_next_page |
| B14 | `bj.unreadable_junked` | "This page was junked, but its text could not be read well by OCR. Look at the image: is it clinical content (main) or junk?" Results table (even values only), note, vitals, report, tracing → main; cover / fax / request / card / bill / empty form → junk; "Unsure: main." | main / junk |
| B15 | `bj.unsure` | "The rules were unsure whether this page is main, junk or blank. Decide from the image." MAIN or carried-on → main; a JUNK kind (label, sticker, barcode alone, cover, fax, card) → junk; no text or only stamps → blank | main / junk / blank, continues_note |
| B16 | `bj.placeholder` | "This page says a note is not in the chart ... Is it only a placeholder for the missing note (junk) or does it hold clinical content of its own (main)?" "The provider, specialty, dates and e-signature line around the placeholder describe the missing note: they do not make the page main." | main / junk |

### Prompts that exist but are not sent

`detect()` never produces these tasks, so their scenarios (all `decision: send` in the canon) are never asked:

| Case | Scenario | Canon status | Was for |
|---|---|---|---|
| B1 | `bj.blank_with_text` | Dormant | Model said Blank but the page has text |
| B4 | `bj.few_own_words` | New | Short page adding under 10 own words |
| B6 | `bj.blank_band` | New | Page with a large empty band |
| B9 | `bj.fax_cover` | Dormant | Fax rule vetoed by p_keep 0.99+ |
| B10 | `bj.overturned` | Dormant | Rules vs the model's top label |

Also not live: `llm_judge.py` (the 2026-11-23 short-page judge; only its settings and request builder are reused) and
the B1 / B2 / B3 flags in `llm_canon.json` (retired 2026-12-12; B2 `enabled: false`). `llm_review.py` is a manual
command-line review (`python -m modules.blank_junk.llm_review <chart>`) of pages marked `review_llm_bj`; it writes
`staging/blank_junk_llm_review.json` and changes nothing in the database.

---

## 6. Confidence

| Situation | Confidence |
|---|---|
| Default (any rule, model ran) | The model's probability for the verdict's class: Main → p_keep, Blank → p_blank, Junk → p_junk (`verdict_confidence`) |
| No model | 0.40 (`backup_low`) |
| Measured blanks R1a-R1d, R2v | 1.00 |
| Text rules R1e, R1f, R2a, R2b, R4b, R4g, R4h, R4f, R4i, G1 on a visual page | 0.95 (`pass1_rule`) |
| R4c | p_blank |
| Short-route rules, contents page, cards, and any rule that goes against the model's top class | **Evidence formula** (`evidence.combine`): rule = 0.5 + 0.45 × margin × support; logit(c) = ocr_factor × logit(rule) + logit(model p for the verdict); ocr_factor = 0.5 + 0.5 × OCR match rate. margin = how far past the rule's cut (0.5 when not measured); support = neighbours compared, same OCR engine, share of lines repeated (Junk) or own (Main) |
| O2 invoice | p_junk (scored as the model's invoice call) |
| Model invoice with a facility name, no invoice wording | 0.30 (`flipped_low`) |
| Short page | at most **0.90** |
| Every value | at least **0.30** (floor); calibration for blank_junk is empty (identity) |
| After the LLM | the LLM's own, at most 0.90 |
| Duplicates | section 4 |

The pre-2026-11-14 "strength" is still computed (`decision_confidence` in `blank_junk.json`) as the weight continuity
gives a junk run; it is not the stored confidence.

---

## 7. Where to look when debugging

### review-ui Debug tab

- **Blank / Junk (rules)** table: Decision, Rule, Conf., Model keep / junk / blank, Model label, Why. Built from the
  stored `reason` (first 600 characters) split at `" | model: "`. "not stored" in the model columns = the chart was
  run before 2026-12-29.
- **LLM calls** table: per metric (Blank / Junk, Duplicate ...) why it was asked (B2 "Visual page junked", B13 "Short
  page kept: cover?" ...), Used / Not used, the answer ("Main (not junk)", "Junk (Cover Page)", "Blank"), agrees with Final, confidence, reason. From `imaging_final_llm.llm_detail`.

### `staging/blank_junk.json`

| Field | Meaning |
|---|---|
| `summary[]` | One plain row per page: status, rule, rule_meaning, probability, review, decided_in (route), model_says, copy_check, why, features |
| `check_order` | The check lists per route |
| `pages.<name>.stats` | Page type, visual, handwritten %, ink (no ink, body ink, edge lines), text (characters, words, lines, text area, where the text ends, first / last line, headings), signed, provider, member name found, OCR match rate |
| `pages.<name>.pass_2` | verdict, rule, why, confidence, decision_confidence, `checks` (each `no` / `fired: ...` / `not reached` / `not run`), `route` (short / visual / general, "-> others" when the model decided), `model` (p_keep, p_junk, p_blank, label), `model_service` (flag, subclass, decision_reason), `short_page` (its own checks), `tier`, `notes` (card, card_profile, index_page, fax_cover, keep_veto, flipped_model, signature_repeated, patient_signed ...) |
| `pages.<name>.duplicate` | label, copy_of, case, decided_by, confidence, page / encounter match, top 3 matches, `final_llm` when the LLM layer differs |
| `pages.<name>.final` | decision, rule, why, pass, confidence, `review` (`review_llm_bj` when rules and model disagree at 90%+, confidence under 50%, or a check flagged it; else `ok`) |

### Other files

| File | What |
|---|---|
| `staging/llm_checks.csv` | Every blank / junk and duplicate LLM question: task / case, sent or why not, the rules' verdict, the answer, kept, agrees, error (e.g. "not sure enough to change the verdict") |
| `staging/llm_answers.json` | What Final (LLM) applies (stages `blank_junk`, `duplicates`) |
| `staging/llm_usage.csv` | Tokens and cost |
| `staging/continuity.json` `duplicate_check` | Every duplicate pair's band, case, score |
| `GET /health` (core-pipeline) | Whether the blank / junk model is loaded (`engine: bert` vs keywords) and whether the blank / junk LLM is ready |
