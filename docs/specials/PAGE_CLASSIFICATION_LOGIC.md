# Page Classification Logic

How a page's type is decided today: **Extracted** (each page on its own) and **Final** (each page
inside its continuity document). Read from the code committed on `main` (commit `440ef18`,
2026-12-11). The owner's uncommitted edits are listed separately in section 8 and are **not** in the
pipeline yet.

Code: `core-pipeline/modules/page_classify/` (`stage.py`, `leaf.py`, `leaf_canon.py`, `priority.py`,
`agreement.py`, `taxonomy.py`, `arbitration.py`) and `core-pipeline/modules/imaging_final/`.
Settings: `core-pipeline/resources/canon/page_keywords.json`, `page_taxonomy.json`,
`page_arbitration.json`, `page_final_rules.json`.

---

## 1. Where it runs and what it reads

| Step | Stage (`stage_name`) | Decides | Writes |
|---|---|---|---|
| Extracted | `page_subtype` (Codable / Non Codable, stage 10) | one page type per page, from the page alone | `page_classification`, `staging/page_classification.json`, `imaging/<chart>_codeable.csv` |
| LLM assist | `llm_assist` (stage 12) | a second opinion on flagged pages | `page_classification.llm_*` columns |
| Final | `imaging_final` (stage 15) | the page type inside its document | `imaging_final.page_type` / `page_subtype` / `codability` |

Continuity (stage 13) runs between them and reads the Extracted page type and confidence to see
where a document ends. Final never feeds back into continuity.

**Text used.** Each page's best text: Azure Document Intelligence (Final OCR 2), else Docling (Final
OCR 1), else Tesseract. Tesseract is never used for a handwritten, mixed, non-printed or Low-quality
page; such a page with no final OCR text has no text and is not classified.

**Headings used.** The section-header candidates and matched section headers stored in the Final 2
JSON, else the Final 1 JSON. A keyword found in one of these headings counts double (section 3.2).

**Pages not classified.** These get a fixed answer and no model or keyword work:

| Page | Extracted page type / sub-type | Codability |
|---|---|---|
| Blank, Junk | no page type; sub-type = the junk label (Blank, Cover Page, Cards ...) | Non-Codable |
| Duplicate | the original page's page type and sub-type (`decided_by` = `duplicate_of:<page id>`) | Non-Codable (only the original is coded) |
| Invoice kept by blank / junk (INVOICE rule) | Invoice / Invoice Page | Non-Codable |
| Filled Signature Log kept by blank / junk (SIGLOG) | Signature Page / Signature Log | Non-Codable |

---

## 2. The taxonomy

`page_taxonomy.json` → `label_space`, version **v29.3**: 18 L1 families, 107 L2s, 64 L3s (L3s only
under Lab Report). A page is named by one **leaf**, a whole path: an L1 with no L2s (only `Others`),
an L2 with no L3s, or an L3. There are 168 leaves.

| L1 family | L2s (examples) | Codability |
|---|---|---|
| Progress Note | CC/HPI, Visit Diagnosis, Assessment and Plan, Summary, Vitals, Physical Exam, Signature, Others ... (14) | Codable (whole family) |
| Lab Report | Lab Result, Radiology Report, Pathology Report, Diagnostic Study (each with L3s) | Mostly Non-Codable; Pathology Report (L2 alone) Codable; 30 L3s Codable (e.g. CT / MR Angiography, Nuclear Medicine, Echocardiogram, EKG, Stress Test, Colonoscopy Report) |
| Operative Note | Surgery Report, Pre-operative, Anesthesia Record ... (10) | Codable (whole family) |
| Procedure Note | Dialysis Record, Wound Care, Injection Visit ... (15) | Codable |
| Discharge Summary | Depart/Discharge Note, History and Physical, Consultation Note ... (10) | Discharge |
| Clinical Summary | Summary of Care (C-CDA), After-Visit Summary, Summary, Index Page, Others | Non-Codable |
| Consent and Authorization | 12 consent / authorization kinds | Non-Codable (whole family) |
| Demographics | Patient Information, Face Sheet, Others | Codable (whole family, 2026-12-01, user; but see Final rule F3) |
| Provider Letter | Referral Letter, Consultation Letter, Records Request, Others | Codable |
| Patient Communication | Patient Message, Notice, Patient Education Material, Telephone Encounter, Others | Non-Codable, except Telephone Encounter Codable |
| Immunization, Medication Record, Order and Requisition, Problem List, Forms and Questionnaires, Administrative, Pharmacy Note | various | Non-Codable |
| Others | none | none (the fallback when nothing names the page) |

**How codability is read** (`taxonomy.codeability_of`): five families take one codability whatever
the L2 / L3 (Progress Note, Operative Note, Demographics Codable; Consent and Authorization,
Administrative Non-Codable). Otherwise the deepest level listed in `page_taxonomy.json` →
`codeability` (L3, else L2, else the L1's `Others` L2, else the tag all its L2s share, else
`needs_review`). Others / Unknown have no codability.

**How names are written.** `page_type` / `page_subtype`: `L1` / `Others` (one level, an L1 is never
its own sub-type), `L1` / `L2` (two levels), `"L1 (L2)"` / `L3` (three levels), e.g.
`Lab Report (Radiology Report)` / `CT Scan Report`. `model_type` holds the path `L1 > L2 > L3`.

---

## 3. Extracted page type (`leaf.predict`)

Two independent sides each rank candidate leaves; gates, the priority rules and the Deciding words
restrict who may win; rank points pick the winner.

### 3.1 Model side

The **page-leaf model** (`PAGE_LEAF_MODEL_DIR`, default `models/page-family/page-leaf`; section 6)
reads the page text and returns a probability per class plus a specialty.

* Its best leaves: the top **5** (`top_k`) above **0.01** probability, at most **3** under one L1
  (`per_l1`), ties at the cut kept.
* A taxonomy leaf with no class of its own (folded for too few training pages, or never seen) is
  stood for by the class it trained as (its parent's `Others`, or the parent). When the keywords
  rank such a leaf, it takes that class's rank and probability.
* A candidate that is a node rather than a leaf stands for the leaves under it that the keywords
  scored; with none, its `Others` leaf.
* **No model** (folder missing, or torch / transformers not installed): the keywords decide alone;
  `/health` → `page_leaf` says why, and the stage records `model_source: none`.

### 3.2 Keyword side (`leaf_canon.py`, `page_keywords.json`)

Keywords sit on any node (an L1, an `L1 > L2`, or a whole leaf); 189 nodes have lists. A leaf scores
its own node's hits plus its ancestors' hits at half weight (`ancestor_share` 0.5).

| List | Meaning | Points per hit |
|---|---|---|
| Deciding | the node's page titles (Superbill, Discharge Summary ...); one makes the node sure (3.4) | 6 |
| Must Have | at least one must be on the page, else no leaf under the node can win (a Deciding word also counts) | 2 |
| Good To Have | supporting words | 2 |
| Shared | words several types use; count only when another word of the same node matched | 0.5 |
| Negative | one on the page rules out every leaf under the node | (gate only) |

Matching: whole words and phrases, any case; the longest match wins (a term inside a longer matched
term at the same place does not count). A **one-word title** counts only as a heading (a detected
section header, or alone on its own line). A word in a **section header** counts **×2**; a Deciding
title in the **title zone** (the first **12** lines plus the detected headings) counts **×1.5**.

The keyword side ranks its best leaves the same way (top 5, at most 3 per L1), after the gates.

### 3.3 Gates and priority rules (`priority.py`, `page_keywords.json` → `priority`)

1. **Gates.** A leaf is out when a node on its path has Must Have words and none is on the page, or
   a Negative word of a node on its path is on the page.
2. **Progress Note model guard.** When the model's Progress Note probability (summed over its
   Progress Note classes) is **≥ 0.50**, only Progress Note leaves can win, so an embedded lab table
   or medication list cannot move the page. It yields only to rules 1-3 below firing on a **title**
   in the title zone (not on headers alone).
3. **Family rules**, in order; the first that fires restricts the winner to its family, unless the
   model is **more than 0.90** sure of a family the rule yields to:

| # | Rule | Fires on | Yields to |
|---|---|---|---|
| 1 | `discharge_summary` | a title (Discharge Summary, Discharge Note, Transfer Summary ...) in the title zone, or ≥ 2 of its headers (Hospital Course, Discharge Diagnosis, Admission Date ...) | none |
| 2 | `operative_note` | a title (Operative Report, Op Note ...) or ≥ 3 headers (Preoperative Diagnosis, Surgeon, EBL ...) | Discharge Summary |
| 3 | `procedure_note` | a title (Procedure Note / Report) or ≥ 3 headers (Indication, Time-out, Complications ...), and fewer than 2 note-section groups | Discharge Summary, Operative Note |
| 4 | `progress_note_headers` | a visit header (e.g. "Date of Service:", "Visit Date:"), one strong header (Chief Complaint, HPI, Assessment and Plan ...), or headers from ≥ 2 note groups including a subjective or plan group. Never on a letter (opens "Dear", closes "Sincerely" / "Regards") or an order page (a short title-zone line ending in Order(s) / Requisition / Referral, 2026-11-29) | Discharge Summary, Operative Note, Procedure Note, Order and Requisition |

A header here is a line of at most 6 words that starts with the phrase followed by `:` or nothing
else, or an OCR-detected heading.

### 3.4 Deciding words

The best-scored node with a Deciding word on the page (and an eligible leaf, inside the priority
family if there is one) makes the page sure: only leaves under that node can win. **Exception:** the
model is more than **0.90** sure of a different L1; then the Deciding word is overruled and recorded
as `deciding_overruled`.

### 3.5 Rank points: the winner

Each side gives its ranked leaves **6 − rank** points (rank 1 = 5 points ... rank 5 = 1; ties share
a rank). The eligible leaf with the most points wins. Ties break on the model's points, then the
keyword score, then the model's probability, then the `tie_priority` families (Progress Note,
Operative Note, Procedure Note, Discharge Summary, Clinical Summary, Pharmacy Note), then the
taxonomy's order, so the same page always gets the same answer.

An `Others` leaf wins only when no named leaf has points. With no points at all: the Deciding node's
`Others` leaf; else, inside a priority family, the model's likeliest leaf there (else the family's
`Others`); else the model's top; else plain `Others`.

**Example.** The model ranks Lab Report > Lab Result > Chemistry Report 1st (5 points) and
Progress Note > Lab and Imaging Results 2nd (4). The keywords rank Progress Note > Lab and Imaging
Results 1st (5) and Chemistry Report 3rd (3). Totals: Progress Note 9, Chemistry 8: Progress Note >
Lab and Imaging Results wins. If the model's Progress Note probability were ≥ 0.50, the guard would
have restricted the page to Progress Note leaves before any points were counted.

**Who decided** (`decided_by`): `model` (the model's first leaf won, with or without the keywords'
agreement), `canon` (a Deciding word, or the keywords alone), `rule` (a priority rule chose a
different family from the model's first), `others` (nothing named the page).

### 3.6 Confidence

The stored `page_classification.confidence` is the **agreement tier** (`agreement.py`, on since
2026-11-24, read on the **family** since 2026-11-25). Each side's families are ranked by their best
leaf; *mass* is the model's probability summed over every class in the chosen family.

| Tier | Model's rank of the chosen family | Keywords' rank | Confidence |
|---|---|---|---|
| A | 1 | 1 | mass |
| B | 1 | 2-3 | mass × 0.90 |
| C | 1 | lower / none | mass × 0.75, at most 0.79 |
| D | 2-3 (or, no model: keywords rank it 1) | any | 0.40 + 0.5 × mass, at most 0.69 (no model: 0.55) |
| E | lower / none | any | 0.20 + 0.5 × mass, at most 0.49 (no model: 0.30) |

A model **over 0.90** sure of the family lifts B and C half-way back to the mass (C at mass 0.98:
0.735 → 0.8575). Two cases skip the tiers: an `Others` leaf reads **0.40** (backup), and a Deciding
word the model overruled reads **0.30** (flipped).

Under **0.50** the page needs review; it also needs review when it has no page type, its codability
is `needs_review`, or it is `Others`.

The older strength value (model probability lifted by keyword support, with penalties; settings
`confidence` in `page_keywords.json`) is still computed and kept in `axes.decision_confidence` /
`leaf.strength`: it is the **weight** continuity and the Final vote use, so they did not change when
the stored confidence did.

> Code vs comment: `leaf.py`'s header describes the 2026-11-14 confidence (the model's probability,
> 0.40 backup, 0.30 flipped). That value is computed first, but with `agreement.enabled = true` the
> tier above replaces it for every page except Others and a model-overruled Deciding word, including
> pages where a priority rule went against the model.

### 3.7 Codability and its confidence

Extracted codability is the chosen leaf's (section 2). Its confidence: the model's probability summed
over every class with that codability; full when both sides' first leaves share it, × 0.75 (at most
0.79; lifted when the model is over 0.90 sure) when one does, E's spread when neither. With no model:
0.55 when the keywords' first shares it, else 0.30.

### 3.8 Specialty

First that applies: the model's specialty head when **≥ 0.50** and not Unknown / Others (its own
probability); a `specialty_titles` phrase in the title zone (148 phrases, 0.40); the specialty
keywords (`specialty_keywords.py`, 0.40); else **General** (0.40). In Final, only pages whose Final
family is Progress Note, Lab Report, Discharge Summary, Operative Note or Procedure Note carry a
specialty, and every page of a document takes its **first page's** specialty.

---

## 4. LLM assist's part

The page type stage flags pages for the LLM stage (`resources/canon/llm_canon.json` → `flags`):

| Flag | When |
|---|---|
| T1 | Extracted confidence under **0.60** |
| T2 | nothing named the page (`Others`) |

Pages whose average confidence over all metrics is above 80% are also asked every metric, page type
included. Switch: `LLM_PAGE_TYPE` (default on). The LLM gets the classifier's numbered candidates
(decision paths, model top, keyword top, at most 8) and must answer with a valid taxonomy path, else
the answer is `rejected` and Extracted is kept. Its confidence: agreeing, the two readers combined
(1 − (1 − LLM) × (1 − previous)), at most 0.95, or at most 0.70 when the previous value was 0.50 or
under; changing, the LLM's own, at most 0.95; a raise is at most +0.25 over the previous value.

Where `llm_method = 'llm'`, the LLM's page type, sub-type, codability and confidence **replace**
Extracted: review-ui shows them as Extracted, and `imaging_final` uses them (including as the vote
weight) before any Final rule runs, provided the row the LLM checked is still the row stored.

---

## 5. Final page type per document (`arbitration.decide_final`, `imaging_final`)

**Documents.** Continuity's documents, blank / junk / duplicate pages left out, with two changes:
short **consent packets** are joined (a document whose last page is Consent and Authorization
absorbs the documents just before it while the packet stays within **4** pages and their pages are
all Consent, Administrative, Demographics or Forms and Questionnaires); and a Progress Note's
**Additional** pages (after the note end) are decided on their own, and the Note pages agree
without them (2026-12-07).

A page alone (no document, or a one-page document) keeps its own answer, except
**embedded_same_page**: a Lab Report, Medication Record, Immunization, Problem List or Order and
Requisition page headed by a Progress Note title becomes Progress Note / its placement (below).

### 5.1 Pages that keep their own type in any document

1. **Invoice** pages (2026-11-15).
2. **Special studies** (`page_final_rules.json` → `keep_own_type`): Diagnostic Study, Audiogram,
   Echocardiogram, EKG / ECG, Holter Monitor, Stress Test, Pulmonary Function Test, Sleep Study
   (2026-12-07). Radiology is not listed and is still re-placed.

### 5.2 The document's family (`agree_document_type`), first that applies

| # | Basis | Rule |
|---|---|---|
| 1 | `last_page` | ≤ 4 pages, last page Consent and Authorization, every other page a consent-packet kind (or with no sure family) → Consent and Authorization |
| 2 | `visit_majority` | the document does not open on a visit note, but one visit family (Progress / Operative / Procedure Note) has ≥ 4 pages and more than half → that family |
| 3 | `note_sections` | same condition on the opening page; the pages together head every note group (complaint / history, exam, assessment, plan) and the last page is signed → Progress Note |
| 4 | `demographics_summary` | **off since 2026-12-17** (user): no L1 opens it; a Demographics document stays Demographics |
| 5 | `long_summary` | opens on Problem List, Medication Record or Immunization (Demographics taken out 2026-12-17), ≥ 5 pages, more than one family → Clinical Summary |
| 6 | `first_page` | the first page's family, when it is not Unknown, Others or Invoice (a signature-only first page is skipped) |
| 7 | `vote` | the pages' families weighted by their strength (0.5 when missing); the winner needs **≥ 60%** of the weight; a tie goes to the first page's / the earliest. Below 60%: `no_agreement`, every page keeps its own and is flagged |

Then (2026-12-10): a document that would be **Clinical Summary** but holds both a Progress Note page
and a Summary of Care page is a **Progress Note** (`progress_note_over_summary_of_care`).

### 5.3 Each page against the agreed family

| Check | Result | `continuation_rule` |
|---|---|---|
| The page is Progress Note (or Discharge Summary / Operative Note / Procedure Note) and the agreed family is Non-Codable | keeps its own type and sub-type (2026-12-06) | `progress_note_kept` / `clinical_note_kept` |
| Agreed family is Consent, the page is a sure family that is not a consent-packet kind | keeps its own | `not_consent_kind` |
| The page is of the agreed family | keeps its own type and sub-type | `agreed` |
| Otherwise | re-placed under the agreed family (below); review when decided by vote or on a weak continuity link | `agreed_<basis>` |

**Re-placement** (`final_placement` in `page_arbitration.json`):

| Agreed family | Page's own family | Final |
|---|---|---|
| Progress Note | Lab Report | Progress Note / Lab and Imaging Results |
| Progress Note | Medication Record | Progress Note / Medication List |
| Progress Note | Problem List | Progress Note / Problem List |
| Progress Note | Forms and Questionnaires | Progress Note / Questionnaire |
| Progress Note | Clinical Summary > Summary of Care | Progress Note / Summary (2026-12-10) |
| Progress Note | anything else | its own name if Progress Note has it (Summary, Vitals ...), else Others |
| Operative Note | Procedure Note | Operative Note / Intra-operative Record |
| Clinical Summary | any | Clinical Summary / Summary |
| any other | any | the leaf the page would take under that family (`under_l1`, from the same rank points), else its own name if the family has it, else Others |

> Code vs comment: `arbitration.py` says Clinical Summary documents still take Progress Note pages in.
> In the code they do not: Clinical Summary is Non-Codable in the taxonomy, so the Progress Note
> protection keeps such a page's own type (the Summary of Care rule above is the exception).

### 5.4 Final codability

From the **Final** path's tag, never the Extracted one (2026-10-25): a lab page re-placed into a
Progress Note is Codable. A `needs_review` tag takes the document's codability, else Non-Codable
and flagged. `imaging_final` then applies, in this order:

| # | Rule | Effect |
|---|---|---|
| F1 | Invoice / Signature Log page | Invoice / Invoice Page or Signature Page / Signature Log, Non-Codable, in any document |
| F2 | every provider credential in the page's document (or its Note / Additional part) is a non-codable one (RN, LPN, MA, PharmD ...) | Codable → Non-Codable |
| F3 | Blank / Junk page | Non-Codable, no page type |
| F4 | `lab_in_note` (2026-12-09): a Lab Report page right after an unsigned Progress Note page with the same note title line and no differing DOS | Progress Note / Lab and Imaging Results, Codable |
| F5 | `chart_codability` (2026-12-05) | the chart's first Demographics page Codable, every other Demographics page Non-Codable; a visual EKG / ECG tracing Non-Codable |
| F6 | `encounter_signature` | one signature per encounter (the end page first, else the first page, else -- 2026-12-13 -- from the back the first signed page within one page of the note-end or last page); that page is Progress Note / Signature (2026-12-11; with no surviving signature, continuity's note-end page); a page the classifier called Signature that is not it becomes Progress Note / Others |
| F6b | `unsigned_short_note` (2026-12-11) | an encounter that is mostly Progress Note, at most **5** content pages, no page signed anywhere: every content page of the encounter is **Non-Codable**, its page type kept (2026-12-13, user: no longer Clinical Summary / Summary; `page_final_rules.json` → `unsigned_short_note`). A page whose Final codability differs from the classifier's drops 30 points off its codability confidence (never under the 0.30 floor) |
| F7 | `pn_subtype` (2026-12-07) | a Progress Note page (by its classifier family) keeps its sub-type only when the page heads it (`page_final_rules.json` headers); else the previous page's in the same document; else Summary. Summary, Others, Signature need no header |
| F8 | duplicates | take the original page's Final values |

### 5.5 Final confidence (`confidence.final_page_type`)

| Page | Confidence |
|---|---|
| The anchor (the page whose type the document took) | its own |
| Same family as the anchor | min(anchor × 0.90, own) |
| Re-placed with a named sub-type | continuity's link confidence × own, at most 0.85, at least 0.30 |
| Re-placed into Others | link confidence × min(own, 0.50), at least 0.30 |

Codability's Final confidence follows the page type's.

---

## 6. The models and how to compare them

| Folder | What it is | Test scores (`metrics_summary.json`) |
|---|---|---|
| `models/page-family/page-leaf/` (**in use**, copied 2026-12-07) | Bio_ClinicalBERT, taxonomy v29.3, 121 leaf classes (18 rarer leaves folded into a parent class), 29 specialties; best epoch 16 | 557 pages: leaf macro F1 0.51, leaf accuracy 0.50, top-5 recall 0.68, L1 accuracy 0.76 |
| `models/page-family/page-leaf_before_2026-12-07/` (older) | same base model and taxonomy, 113 classes (22 folded), trained 2026-11-02; best epoch 18 | 439 pages: leaf macro F1 0.47, leaf accuracy 0.58, top-5 recall 0.76, L1 accuracy 0.81 |

The two were scored on different test sets (557 vs 439 pages), so their numbers are not a
head-to-head comparison. The newer folder's `README.md` is a copy of the older one (it still says
113 classes and the older scores, and that "the page-axes model stands in" when the folder is
missing; the code uses the keywords alone). Trust `metrics_summary.json` and `label_space.json`.
The model was trained on Tesseract text; the pipeline feeds it the best OCR text (section 1).

**Comparing on a page: `utilities/page_type_check.py`.** For a local `.jpg` / `.png` / `.tif` (or a
folder, read in name order) it shows, per page: model v1 alone and model v2 alone (each model's top
page types with probabilities); the rules alone (keyword canon + priority rules, no model, what the
pipeline does with no model installed); and the pipeline's decision (`leaf.predict`) with v1 and
with v2: the Extracted page type, confidence and how it was decided.

```bash
core-pipeline/.venv/bin/python utilities/page_type_check.py ~/Desktop/page58.jpg
core-pipeline/.venv/bin/python utilities/page_type_check.py ~/Desktop/chart_pages --csv out.csv
```

`--v1` / `--v2` choose other model folders; `--text-dir` reads `<stem>.txt` instead of running
Tesseract. Caveats: the text is Tesseract's (as `ocr_prelim`), not Final 2 / Final 1, and no section
headings are passed, so a page that hangs on a heading can read differently from a chart run.
Nothing is written to the database.

---

## 7. Where it is stored and shown; what to edit

**Stored.** `page_classification` (Extracted): `page_type`, `page_subtype`, `model_type`,
`classification_category`, `confidence`, `decided_by`, `needs_review`, `axes` (JSON: L1 / L2 / L3,
specialty, codability and their confidences, both sides' top lists, gates, keyword hits, priority
rule, `under_l1`, the strength), and `llm_page_type` / `llm_page_subtype` /
`llm_classification_category` / `llm_confidence` / `llm_method` / `llm_detail`. The `bert_*` /
`keyword_*` columns are no longer filled. The same answer, with a plain-English summary per page,
is in `staging/page_classification.json`. `imaging_final` (Final): `page_type`, `page_subtype`,
`model_type`, `specialty`, `codability`, `classification_category`, `page_type_source` (page /
continuation / embedded / duplicate), `continuation_rule`, `needs_review`, and the confidences.

**Shown.** review-ui's **Extracted** reads `page_classification`, using the `llm_*` values where
`llm_method = 'llm'`; **Final** reads `imaging_final`.

**Settings to edit** (all reload on change; no code change needed):

| File | Holds |
|---|---|
| `page_keywords.json` | keyword lists per node (also via `python -m modules.page_classify.leaf_canon export / import` to Excel), weights and multipliers, `top_k` / `per_l1`, `model_sure_other_l1`, `tie_priority`, the priority rules and Progress Note guard, specialty titles, the agreement-tier numbers |
| `page_taxonomy.json` | the L1 / L2 / L3 names and each path's codability |
| `page_arbitration.json` | Final: `final_placement`, `document_agreement.vote_min_share`, `visit_document`, `demographics_summary`, `long_summary`, `last_page_documents`, `embedded_families` |
| `page_final_rules.json` | Final: special studies that keep their type; Progress Note sub-type headers |
| `llm_canon.json` | T1 threshold (0.60) |
| `confidence_canon.json` | backup 0.40, flipped 0.30, review bands, Final page-type factors |

Five whole-family codabilities are fixed in code (`taxonomy.L1_CODEABILITY`), so a taxonomy refresh
cannot change them.

---

## 8. Uncommitted edits (not yet in the pipeline)

The working tree holds the owner's uncommitted changes (dated 2026-12-06 in the code). **None of
this runs until it is committed and deployed.**

* **New family Growth Chart** (L1 with one L2, Growth Chart > Growth Chart, Non-Codable, fixed in
  `L1_CODEABILITY`), with its own Deciding words (Growth chart, weight-for-age, BMI-for-age ...).
* **New L2s:** Procedure Note > Colonoscopy (Codable), Forms and Questionnaires > Checklist
  (Non-Codable), Administrative > Policy (Non-Codable, e.g. financial / no-show policy), each with
  keyword lists. Growth-chart and checklist words are removed from Forms and Questionnaires >
  Questionnaire.
* **Final-only paths** (`page_taxonomy.json` → `final_only`): Progress Note > Signature, Medication
  List, Problem List, Lab and Imaging Results and Questionnaire can only be set in Final; Extracted
  never names them. The model's probability for such a class is moved to the path the page is
  classified as instead (e.g. Medication Record > Medication List; Lab Report for lab pages).
* **Final placement:** a Forms and Questionnaires or Growth Chart page inside a Progress Note
  becomes Progress Note / **Others** (was Questionnaire).
* **Sub-type equal to type:** Final no longer turns Growth Chart / Growth Chart into Others, since
  that pair is a real path.
* The review-ui taxonomy copies and `tests/test_page_classify.py` are updated to match; an untracked
  `final_only_classes.patch` and `tests/test_final_only_classes.py` sit alongside.
