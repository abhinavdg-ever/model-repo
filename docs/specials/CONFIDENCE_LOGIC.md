# Confidence logic

How every confidence in the imaging pipeline is scored, as the code works today (2026-11-22).
History is in git; this page is only the current logic.

---

## 1. The rule

**Confidence = how sure we are that the value shown is correct.** One scale everywhere:

| Band | Confidence | Colour |
|---|---|---|
| **High** | 0.80 and above | green |
| **Medium** | 0.50 to under 0.80 | amber |
| **Low** | under 0.50 | red: listed in `imaging_final.review_fields` |

**Blank / Junk and Provider Signature** (2026-11-24, user) are strictest: **High 0.99 and above, Medium 0.75 to
under 0.99, Low under 0.75**; the Confidence Analysis shows them in a 99-100% band and one 95-99% band.
**Orientation** (2026-11-25, user; was 0.95 / 0.75): **High 0.90 and above, Medium 0.60 to under 0.90, Low under 0.60**, with
1-point bands from 95% (page and chart levels, Confidence Analysis). The Pages view's ☰ "Color by Confidence"
can colour the thumbnails by Page Confidence or by any one metric (e.g. Orientation), each by its own cuts. **DOS** is High from **0.75**
(Medium 0.50 to under 0.75, Low under 0.50).

**No calibration** (2026-12-27, user): every level comes from the fixed cut-offs above on the confidence the pipeline stored (the Page Type / Codability curves of 2026-11-24 are removed). The Codability tab's **i** (Agreement) shows Page Type / Codability accuracy per
tier A-E. The Overview's band tables count pages by streams matched (0/7 .. 7/7) before Match / No Match.

No confidence is shown below **0.30** (2026-12-04, user; was 0.20) (the floor; a lower value is raised to it). A field with no
value read (no DOS, nothing extracted, a default date) has **no confidence**, not a number.

1. **A model decided:** the model's own probability for the value it chose.
2. **A rule or a backup decided:** a fixed value (section 2).
3. **A rule went against the model:** a fixed low value (section 2).
4. **A page took its value from its document's anchor page:** the anchor's confidence x 0.90.

All numbers are in `core-pipeline/resources/canon/confidence_canon.json` and reload on change;
`core-pipeline/modules/confidence.py` applies them.

---

## 2. The fixed values

| Case | Confidence | Canon key |
|---|---|---|
| A model decided | the model's probability | — |
| A key / value row (KV Extract) | rule score x LightGBM `model_score`; rule score 0 -> `model_score`; no `model_score` -> 0.60 | `rules_find` |
| A rule / label found it with no model behind it | **0.60** | `rules_find` |
| A value post-processing dropped (a clinic read as the provider, a DOB far from the manifest's) | **0.60**, or its own score if lower | `dropped_value` |
| A backup that is not a label (signature date, no model available, keywords only) | **0.40** | `backup_low` |
| A rule went against the model's top answer | **0.30** | `flipped_low` |
| Carried from the anchor page | anchor x **0.90** | `carried_factor` |
| A measured fact (no ink, no text) | **1.0** | `measured` |
| A blank / junk pass-1 text rule | **0.95** | `pass1_rule` |
| Floor | **0.30** (was 0.20) | `floor` |

---

## 3. Per field

| Field | Confidence |
|---|---|
| **Member name / DOB** | raw: the KV row the shown value came from: score x `model_score` (score 0: `model_score`); found by the rules / GLiNER with no row: 0.60; dropped by post-processing: 0.60 or lower. Then **calibrated** per source (section 5a); a name / DOB / ID **not found: 0.90** (`member_not_found`, 2026-11-23, user; 0.80 until 2026-12-01), or once fitted the measured chance "not found" is right. **Another person / DOB beside it** (2026-12-13, user): KV Extract's own pick of another person, or a key / value name / DOB under a patient key whose raw `model_score` is above **0.75** (`M2.model_score_above`, 2026-12-27, user; 0.80 from 2026-12-25) that is a different person / date -> the **highest of the page's and the others' confidences less 10 points**, floored (`conf.highest_less`, 2026-12-25; was the lowest less 10, 2026-12-13). After the member LLM: min(base + 0.25, the LLM's, 0.90), never above base on a page with a second name; two people or two different DOBs in the answer make the member match No (2026-12-27) |
| **Member ID** | the mean of every ID row KV Extract accepted and selected |
| **Member verification (chart)** | not a confidence: the agreement rate (pages agreeing / pages checked), decided in Final from the Final member values of Main pages (2026-12-06; LLM answers change the pages counted) |
| **Readability (page)** | the readability bands (2026-12-06): Sure No 0.90 + by margin, at most 0.99; Yes at the top (match 80%+, gibberish 15% or less) 0.90-0.99; other Yes 0.50-0.90 by margin, under 0.70 human review; Blank: the Blank verdict's; a Q1 page the LLM answered: the LLM's |
| **Chart quality (chart)** | not a confidence: a share, readable pages / pages with a readability answer (Not Applicable left out; the LLM's Q1 answer counts), every No listed with its reason (2026-12-06) |
| **Provider signature** | the signature row's score x `model_score` (rules only: 0.60); several signers: their mean; a facility read as the provider: 0.60 or lower. A signature towards the middle of the page's text (its centre 25-75% of the text's extent): 90% of its value, e.g. 0.80 -> 0.72 (2026-12-02, user; ×0.90 since 2026-12-03). In a Progress Note document of 3+ pages, a page other than the first, the last and the last that is not short: another ×0.90; nothing is dropped (the 2026-11-24 drop of lab / medication pages undone 2026-12-03). No signature: 1 - the best model-scored candidate; KV read the page and offered none: 1.0; KV never read the page: 0.40 (2026-12-03, user) |
| **DOS** | the KV row the shown date came from: its `model_score` alone (2026-12-04, user; was score x `model_score`; rules only 0.60; a weak date kept by weak_edge at most 0.30). Signature date: 0.40. Only dates KV Extract read count (2026-12-12, user: no edge label, keyword pass, dictated date or print-date rule). No neighbour step (removed 2026-12-04, user: a page keeps its own date or none). Not Found: 0.90 |
| **Blank / Junk** | section 4 |
| **Duplicate** | from the match score s to the original: Yes `max(0.30, 1 - 10 x (1 - s))` (exact 1.0, 98% 0.80, 95% 0.50); Partial (a blocked exact match) 1.0. No: s < 0.80 -> 1.0; 0.80-0.90 -> 1.0 falling to 0.80; 0.90-1.00 -> 0.80 falling to 0.30; nothing to compare: 1.0 |
| **Page type / sub-type** (Extracted) | **By agreement of the leaf model and the keywords on the chosen type's FAMILY** (2026-11-24, user; on the family since 2026-11-25, the level the ground truth grades; `page_classify/agreement.py`, settings in `page_keywords.json` -> `confidence.agreement`). Each approach's families are ranked by their best path; *mass* = the model's probability over every type in the chosen family. **A** both rank the family first: mass; **B** model first, keywords 2nd-3rd: mass x 0.90; **C** model first only: mass x 0.75, at most 0.79; **D** model ranks it 2nd-3rd: 0.40 + 0.50 x mass, at most 0.69; **E** otherwise: 0.20 + 0.50 x mass, at most 0.49 (D and E spread with the model, not one value each: 2026-11-25, user, no pile on). No model: D (keywords' first family) 0.55, E 0.30. An Others leaf: 0.40; the model overruling a Deciding keyword: 0.30 |
| **Page type / sub-type** (Final) | 2026-12-06: the anchor page (the document's first page of the Final family): its own; a page of the same family: min(anchor x 0.90, own); a page re-placed under the document's family with a mapped sub-type: join x own, at most 0.85, at least 0.30 (join = continuity's confidence for the page); re-placed into Others: join x min(own, 0.50), at least 0.30. Codability follows the page type (`modules.final_page_type` in the canon) |
| **Codability** | its own (2026-11-24, user): the model's probability summed over every type with the chosen codability; both approaches' first choices share that codability -> that sum; one does -> x 0.75, at most 0.79; neither -> 0.20 + 0.50 x that sum, at most 0.49; no model: keywords' first shares it 0.55, else 0.30. Carried like the page type (other pages of the document x 0.90). Rows from before: the page type's. A Blank / Junk page: Non-Codable with the Blank / Junk confidence |
| **Specialty** | the page-leaf model's specialty probability (>= 0.50, not Unknown / Others); else a specialty title, specialty keywords or General: 0.40. Final: the encounter's first page; other pages x 0.90 |
| **Encounter type** | decided per document in continuity (2026-12-06): the first page's model probability (0.60+); a vote: the winner's share of the counted weight x the mean probability behind it; the discharge rule or the family default: 0.40; Not Applicable 0.90; carried x 0.90 |
| **Handwritten / printed / form / visual** | the page-tag model's probability; the handwritten-share rule changed the type: 0.30; no ink: 1.0; faint marks / ink upgrade: 0.40 |
| **Orientation** | the rotation stage's OSD score, squashed `1 - exp(-c / 3)` (a score, not a probability); an R1 page the rotation LLM turned: the LLM's stated confidence (missing 0.50; 2026-12-06) |
| **Image quality** | a measurement (score / 100), shown outside the confidence colours |
| **Continuity** (document break) | rules engine (live): a points score through `1 / (1 + exp(-score / 2))`, `abs(2P - 1)`; a decisive rule at least 0.90. Continuity clue model (shadow until switched on): its **calibrated** P(break): confidence `max(p, 1 - p)` |
| **Page sequence** | printed "page x of y" 1.0, "page x" 0.85; a held page 0.48; other pages: the share of numbered pages that kept their place (>= 3), else 0.60. Not part of the Final confidences |

**Final vs Extracted (review-ui, 2026-12-03, user).** Page Type, Codability and DOS each have a Final and an Extracted value. Where only the Extracted value matches the ground truth, the metric reads the Extracted value's own confidence. Where the Final value differs from the Extracted one, the metric reads at most 0.90 (`FINAL_DIFFERS_CAP`, confidenceLevel.ts). In the pipeline a carried value already reads the anchor's × 0.90. On Final only neither applies: the Final value's own confidence. **Final is the default everywhere**
(the chart view's strip and bar, the History list, the Accuracy page as it opens, and always on the
client's copy); the cap and the Extracted substitution apply only while the Accuracy page's toggle is
on No LLM or LLM (`scoringMode()`, clientView.ts).

**Final DOS (pipeline, 2026-12-03/04, user; `core-pipeline/modules/imaging_final/final_dos.py`).** imaging_final writes it; review-ui shows what it stores.
1. Final = the page's own (Extracted) DOS, a date or none (Not Found). The document's date continuity carries is no longer the Final.
2. A non-first page of a document (continue / last) whose Extracted DOS is Key/Value Extract's accepted + selected date with rule score x model score under 0.30: none, confidence 1 - (score x model score), at most 0.80.
3. The accepted + selected date kept: its model score.
4. Where the document's carried date differs from the Extracted DOS: that confidence x 0.90, at most 0.90 (Not Found 0.90 -> 0.81). Not on rule 2's none.

**DOS overhaul (2026-12-31, user; "Date of service logic" doc).** Switched OFF on 2027-01-01 (user: ground truth marked inconsistently; `dos_canon.json` `encounter_first_only: false`): rules 1-7 above apply again, with E6 (Admit / Discharge only in Inpatient) kept; the DOS extraction changes and the LLM questions (`dos.missed_first`, `dos.report_no_date`) stay. With the switch on, rules 2 and 4 above, and the middle-page rules 5, 6 and 9, are replaced:
- DOS stage: each page group has its own key order (`dos_canon.json` `kv_priority`, groups from "L1 > L2"). A keyless date reads its score x 0.70, at most 0.60 in the body and 0.50 in the header / footer. A body keyless date has no model score: 0.60 stands in for it. Signature date: 0.50, Notes pages only, only when no other date was found.
- Final, the encounter rule E1-E8 (`final_dos.encounter_rules`), on encounters whose first page is Notes or Discharge. A later page made Not Found by a rule: 0.90. A first page dated from page 2's service key (E2): that key's model score x 0.90. Admit / Discharge outside Inpatient (E6): Not Found 0.90.

---

## 4. Blank / Junk

| Who decided | Confidence |
|---|---|
| DistilBERT, or a rule agreeing with its top class | the model's probability for the class filed (Main p(keep), Blank p(blank), Junk p(junk)) |
| No ink, no text | 1.0 |
| Pass-1 text rule | 0.95 |
| A short-page rule, contents page, cover sheet, card, or any rule against the model | **from evidence** (below) |

**From evidence** (`core-pipeline/modules/blank_junk/evidence.py`):

```
rule        = 0.5 + rule_span x margin x support          (a coin flip on the rule's own cut)
logit(conf) = ocr_factor x logit(rule) + logit(model p for the verdict)
ocr_factor  = 0.5 + 0.5 x the page's OCR match rate
```

* **margin**: how far past the rule's own cut the page is (0 = on the cut, 1 = far past it):
  words of its own against the short-page cut, the share of lines in order on the neighbour,
  how many cover-sheet fields or contents entries, how much card evidence.
* **support**: how sure the measurement itself is: both neighbours compared or one, the same OCR
  engine on both, the share of lines that are the neighbour's (Junk) or its own (Main).
* **rule_span**: each rule's own ceiling (2026-11-22, user: different rules, different confidence):
  its **measured accuracy** on the ground truth minus 0.5, once it has 30+ ground-truth pages; until
  then the shared 0.45 (a rule alone never passes 95%). A rule right half the time or less adds
  nothing: the model decides. Measure and store on the VM:
  `python -m modules.blank_junk.rule_reliability` (table) and `--write` (stores it).
* Every part is stored with the verdict (`votes.confidence_parts`). Weights:
  `confidence_canon.json` -> `modules.blank_junk.evidence`.

---

## 5. Page and chart levels

**Features:** the seven accuracy metrics: Member Verification (the average of Member Name
and DOB, 2026-11-23), DOS, Blank / Junk, Page Type, Codability, Provider Signature, Orientation. A Blank / Junk
or duplicate page counts Blank / Junk and Codability only.

**Scores** (2026-12-13, user: "For every metric have 1-5 and range basis the confidence accuracy I
gave"): each feature's confidence is scored **1-5 through its own five ranges** in
`confidenceScores.json` (one file, identical in `review-ui/frontend/src` and
`review-ui/backend/app/data`), cut where that metric's accuracy drops on the Confidence Analysis of
2026-12-13 (170 charts, 7,672 pages, Final (LLM)). A level is its score's: **High 5, Medium 4 / 3,
Low 2 / 1**.

| Feature | 5 | 4 | 3 | 2 | 1 |
|---|---|---|---|---|---|
| Member | 95%+ | 80-95% | 70-80% | 50-70% | <50% |
| DOS | 95%+ | 90-95% | 80-90% | 50-80% | <50% |
| Blank / Junk | 99%+ | 95-99% | 90-95% | 80-90% | <80% |
| Page Type | 80%+ | 60-80% | 50-60% | 40-50% | <40% |
| Codability (2026-12-13, user: as Page Type) | 80%+ | 60-80% | 50-60% | 40-50% | <40% |
| Provider Signature | 99%+ | 95-99% | 60-95% | 40-60% | <40% |
| Orientation | 60%+ | 50-60% | 40-50% | 30-40% | <30% |

**Page**: the features' scores **weighted** -- Page Type and Codability 0.5 each, the rest 1
(2026-12-13, user) -- over 5 x the weights (0-100%; 30 points on a full page), bucketed (2026-12-13, user):

| Bucket | Points | Also |
|---|---|---|
| Very High | 29+ / 30 | |
| High | 25+ / 30 | no feature scored 3 or below |
| Medium | 18+ / 30 | no feature scored 1 |
| Low | the rest | |

No caps: the page's confidence is its points over the most. A chart: its pages' values averaged, every page
weighing 1 and a Junk page 0.5 (2026-12-30; critical pages twice until then); High 25 / 30 (83.3%)+, Medium 60%+;
then capped by its pages (below).

**Not Found** (2026-12-01, user): a value not found on the page -- DOS, encounter type, member name /
DOB / ID -- reads **90%** (`not_found` / `member_not_found` in confidence_canon.json; review-ui reads
90% for older runs too). Not the duplicate check (its own score) nor the Provider Signature (its
credentials rule).

**Discharge Summary** (2026-11-30, user): no cap. The 49% cap on a Discharge Summary's Codability
(2026-11-25) is undone: a Discharge page is scored on Codability (the pipeline's Discharge against a
ground-truth Codable is a Match), so its own confidence stands.

**Chart** (2026-11-23, user):

1. **Score** (2026-11-30, user) = the average of its pages' scores (section 5, the 1-5 points since 2026-12-13). A **critical page**
   (Final page type Discharge Summary, Operative Note or Procedure Note) counted **twice** until 2026-12-30; since
   then every page weighs 1 and a **Junk page** (Blank / Junk = Yes (Junk), not Junk / Invoice) **0.5** (user: "make
   it equal.. Just junk pages count 0.5"). (2026-11-23 to 11-29: the pages' levels weighted High 1.0, Medium 0.6, Low 0.)
2. **Level** = the score banded like any confidence, then **capped by the pages** (2026-12-30, user: "also apply the
   cap"): more than half the scored pages Low -> **Low**; a High score with fewer than a quarter of the pages High ->
   **Medium**. The % shown stays the average. (2026-11-23 to 12-29: no guardrails.)

| Chart level | Score | Review |
|---|---|---|
| **High** | 80% or more | straight through |
| **Medium** | 50% to under 80% | review the flagged Medium / Low pages |
| **Low** | under 50% | full manual review |

Examples (100 pages): 75 High, 25 Medium -> 90%, **High**. 82 High, 12 Medium, 6 Low -> 89.2%, **High**.
40 High, 15 Medium, 45 Low -> 49%, **Low**.
Code: `review-ui/frontend/src/confidenceLevel.ts`, twin `review-ui/backend/app/services/chart_confidence.py`.

**One number everywhere** (2026-12-10, user): the chart view's bar, the History list and the Accuracy
view's chart confidence are the same number. The History list's twin reads each page exactly as the
chart view does (`view_page_level`: the LLM's answers where it gave them, the stage's own confidences on
a page with no Final row, a Final member / DOS not found 90%) and the Accuracy report sends every page
of a chart, so its chart confidence counts all pages like the bar; the page-level tables and the
accuracy stay on the pages with ground truth. Checked against the frontend code on every dev chart.

**Filters** (2026-11-25, user): History and the Accuracy view filter on the **Confidence** column (levels
High / Medium / Low / (Blank) = not scored, and a Min / Max % on the shown, rounded value) and the **Pages**
column (Min / Max, inclusive; History: the chart's pages, Accuracy: the scored pages). History filters on
the server (`folder_list.py`: chart confidence is read only when that filter is on, after the other filters),
the Accuracy view in the browser.

---

## 5a. Member calibration (2026-11-23)

Member confidence was out of step with how often it is right (the 0.60 whole-page find right about
96%; pages at 95-100% right about 57%, suspected: a sure name beside a missed DOB that carried no
confidence). `core-pipeline/modules/member/calibration.py` measures each field (Name, DOB) by source
on the ground truth, with "right" as the Accuracy View's member call (Yes / No / Not Found, against
the manifest member; Blank / Junk and duplicate pages left out):

| Source | Calibrated confidence |
|---|---|
| `kv_row` (a key / value row) | the raw score through an increasing curve fitted on the labelled pages |
| `whole_page` (rules / GLiNER, no row) | that source's measured accuracy |
| `dropped` (post-processing dropped it) | that source's measured accuracy |
| `not_found` (nothing read) | how often "not found" was right |

A source with under 30 labelled pages keeps its raw value. The raw value and source are kept in
`imaging_final.confidences.member_raw`, so a refit uses raw scores. On the VM:
`python -m modules.member.calibration` (table), `--write` (stores it in `confidence_canon.json` ->
`modules.member.calibration`), then re-run the charts with `only: ["member_verify", "imaging_final"]`,
`skip_ocr: true`.

---

**Manual Review** (2026-11-25, user): a database Pipeline Output value shows its confidence in brackets,
"Progress Note (87%)", read as the chart view reads it (Page Type / Codability calibrated, a Discharge
Summary's Codability at most 49%, a member field not found 90%). Shown on the screen only, never
compared; an uploaded pipeline sheet has none. Code: `excel_compare/database_system.py`
(`Confidence: <field>` columns), `ManualReviewView.tsx`.

## 5b. An LLM assist answer (2026-12-08 to 12-10, user)

Where the LLM assist stage answers a page, the value's confidence is (`combined_confidence`,
`llm_assist/stage.py`; numbers in `llm_canon.json` -> `confidence`):

| Case | Confidence |
|---|---|
| LLM agrees, previous confidence above 0.50 | two readers: 1 - (1 - LLM) x (1 - previous), at most **0.95** (0.80 and 0.75 -> 0.95) |
| LLM agrees with an unsure pick (previous 0.50 or less) | the higher of the LLM's own (at most **0.70**) and the previous |
| LLM changes the value | the higher of the LLM's own (at most **0.95**) and the previous |
| Any raise | at most **+0.20** over the previous confidence (2026-12-11; was +0.25) |
| 90% ceiling | never over **0.90** unless the previous was already over 0.90 (no previous: 0.90 at most) (2026-12-11) |
| DOS with several different dates on offer | **-0.10** after the above, even when the LLM picks one (2026-12-11) |
| LLM gave no confidence | reads **0.50** |
| Readability No with no cause given | **0.70** |
| Member, two names and unclear which | at most **0.60** |

An answer the stage rejects or drops keeps the Extracted value and its own confidence. The rules for
which pages go to the LLM: `docs/specials/LLM_ASSIST_LOGIC.md`.

## 6. Confidence Analysis (review-ui, Accuracy)

Over the filtered charts' pages with ground truth (the chart confidence over all of each chart's
pages, 2026-12-10), by confidence band (**95-100, 90-95, 85-90,
80-85, 75-80, 70-75, 60-70, 50-60, 40-50, 30-40, <30%**). Header: the average chart confidence, charts
and pages. Overview (2026-11-25, user): three groups, set apart, each with two tables: **Chart
Confidence** (pages under their chart's band), **Page Confidence** (basis level) and **Page Score**
(basis average). Table 1, the level: per band Charts (chart group only), Pages, pages by streams
matched 0/7 .. 7/7, Match, No Match, Accuracy, where Match = every metric on the page matches, and
Accuracy (6/7): pages with at least 6 of the 7 matching. Every table has a copy icon (paste into Excel).
Table 2, the metrics: per band, each metric's accuracy, one column per metric. Each metric's tab: its
accuracy by its own confidence; Blank / Junk, Provider Signature and Orientation split 95-100 into
**99-100, 98-99, 97-98, 96-97, 95-96**. Accuracy should rise with confidence.

---

## 7. Not done yet

* **Calibration.** A raw 0.80 does not yet mean "right 8 times in 10". The `calibration` slot in
  `confidence_canon.json` is empty; fit it per metric on the ground-truth charts. The continuity
  clue model is the one calibrated score so far (isotonic; out-of-fold calibration error 0.007).
* **The fixed values are set, not measured.** 0.60 / 0.40 / 0.30 should become each rule's
  measured accuracy on the ground truth, as the blank / junk rules (section 4) and the member
  fields (section 5a) now can; next the family priority rules and the DOS backups.
