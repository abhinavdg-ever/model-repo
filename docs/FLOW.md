# Flow — what happens when

What moves through the system, in order, and what each step leaves behind.
Setup and the API: [API.md](API.md). The VM and the release path:
[specials/VM_GUIDE.md](specials/VM_GUIDE.md).

---

## 1. The pieces

```
            Azure Blob                                   PostgreSQL
  raw_input/... (page images)                    every result, per page
  Processed/... (the chart's outputs)            (schema/schema.sql)
        │   ▲                                         ▲        │
        │   │ writes outputs                   writes │        │ reads
        ▼   │                                         │        ▼
  ┌───────────────────────────┐              ┌──────────────────────────┐
  │ core-pipeline  (port 8001)│              │ review-ui  (4000 / 4001) │
  │ FastAPI + the 14 stages   │              │ viewer + ground truth    │
  │ outputs/charts = scratch  │              │ page images from Blob    │
  └───────────────────────────┘              └──────────────────────────┘
```

- The two services share **data, not code**: the database and Azure Blob.
- They never call each other, with one exception: review-ui's **Playground** (admins
  only) starts a core-pipeline batch run (or, under Tag Run, a `batch-run-tag` rerun of the
  charts with the chosen tags) on one of `CORE_PIPELINE_URLS`.
- `core-pipeline/outputs/charts/<chart>/` is core-pipeline's working folder. review-ui
  never reads it, and a folder not run for 7 days is deleted.
- Either service can be redeployed without the other.
- **db-utilities** is a third, separate deployment: one-off jobs that load manifests and
  ground truth into the database (§5).

---

## 2. One chart, end to end

```
POST /api/charts/run  {input_type, container_name, input_path, chart_name, output_path}
   │   returns 202 at once; the work runs in the background
   ▼
INTAKE   download pages -> outputs/charts/<chart>/pages/1.jpg ... N.jpg
         chart_list + page_list rows; page_stage_status seeded (pages x stages)
         manifest rows swept earlier are linked to the chart
   ▼
STAGES   the 14-stage flow (2026-12-06; the Overview's stage numbers in brackets):
         rotation [2] ─ ocr_quality [1] ─ ocr_prelim + ocr_final1 [3] ─ ocr_final2 ($) + readability [4, 5]
         ─ section_headers [4] ─ kv_extract [7] ─ blank_junk [6] ─ member_verify [7] ─ page_subtype [8]
         ─ dos_extract [7] ─ llm_assist ($) [9] ─ continuity [10] ─ page_sequencing [11]
         ─ imaging_final [12, 13]; cost per page [14] in page_usage
         Two dependencies keep the run order off the numbering: blank / junk reads kv_extract's
         signatures, and DOS reads the page type. encounter_type is retired (continuity decides).
   ▼
FINISH   refresh_chart_status -> completed / needs_review / failed
         outputs written to Blob <output_path>/<chart>/ when an output_path is given
```

Progress: `GET /api/charts/{chart_id}` or `/api/charts/by-name/{chart_name}`.
**`ocr_final2` is billed per page** (Azure Document Intelligence). **`imaging_final` decides
accept / reject** (member decision, stage 13; it needs GLiNER: without it no page can be marked
wrong-member).

---

## 3. What each stage reads and writes

The order is the `pipeline_stage` seed in `schema/schema.sql`. "Best text" means
Final OCR 2, else Final OCR 1, else the preliminary text (only on printed pages).

| # | Stage | Runs on | Reads | Writes (database) | Writes (chart folder) |
|---|---|---|---|---|---|
| 0 | `rotation` (2026-12-06, its own stage) | every page | page image | `ocr_quality_results` turn / tilt / mirrored / `rotation_applied`, `quality_detail.rotation` | `imaging/_rotation.csv`, `staging/rotation.json`; `corrected-pages/` when a page is turned or straightened (a tilt over 5° straightened by 5° only). The rotation LLM (2026-12-12, user; overhaul doc stage 1): whenever Tesseract OSD or OpenCV, either one, suggests a turn (90 / 180 / 270), the page image and both suggestions go to the LLM in the stage, no budget (`LLM_ROTATION`); its degrees win; confidence = min(the algorithm's + 0.20, the LLM's, 0.90). A page both leave at 0 is never sent |
| 1 | `ocr_quality` | every page | the page as rotation left it | `ocr_quality_results` (quality, page kind; the rotation columns kept) | `_hw_printed.csv`, `_quality.csv` |
| 2 | `ocr_prelim` | every page | corrected page if any, else the image | `ocr_results` (tesseract) | `ocr/<chart>_prelim.txt` |
| 3 | `ocr_final1` (right after Tesseract since 2026-12-06: one OCR step) | every page | corrected page or image | `ocr_results` (Docling); first / last line check and the spacing-only fix from Tesseract | `ocr/<chart>_final1.json` |
| 4 | — | blank / junk pass 1 removed 2026-12-06 (Overview step 9): its sure rules (no text, placeholder, cover mark, End of Report, visual with no text) run inside the one pass, stage 8 | — | — | — |
| 5 | `ocr_final2` | the Azure rule (§4); readability on every page | corrected page or image | `ocr_results` (Azure); `is_readable` + `readability_*` (rules R1-R6 and E1, text cut at the page edge); the readability LLM in the stage (2026-12-12, user; overhaul doc stage 2, `LLM_READABILITY`, no budget) on 20-50% match and every broken edge (a first / last line missing, a weak side cut), the page image only, its answer at most 90% -> `quality_detail.readability_llm` (`modules/ocr/readability_llm.py`) | `ocr/<chart>_final2.json`, `staging/readability.json`, `staging/llm_checks.csv` |
| 6 | `section_headers` | pages with Final 1 / 2 JSON | those JSON files | headers on BOTH engines' text, each kept with its engine (2026-12-06; no mirroring). One page reads Doc Intel's, else Docling's; two pages compared read the same engine's | rewrites the JSON files |
| 7 | `kv_extract` | pages with word boxes | Final 2 JSON, else Final 1, + image | provider signature, page details | `staging/extraction.json`, `imaging/_provider_signature.csv` |
| 8 | `blank_junk` (one pass, stored as pass 2; a bare `blank_junk` means it) | every page | best text | final verdict (`is_final`); then the blank / junk LLM in the stage (2026-12-12, user; overhaul doc stage 3, `BLANK_JUNK_LLM`, no budget) on six cases, each with the page images it compares: card clue not sure (this page), Blank with text (this + previous), spill-over (this + previous), header only (previous, this, next), fax / cover word (its text, else its image), overturned (rules vs the model, or the model unsure at p(junk) 35-65%; this + previous) -- its answer at most 90% in `llm_*` (`modules/blank_junk/llm_cases.py`); SH (a header page empty below its band) files Junk / Cover Page (was Others); earlier pass-1 rows are deleted | `imaging/_junk.csv`, `staging/blank_junk.json`, `staging/llm_checks.csv` |
| 9 | `member_verify` | not blank / junk | best text + `manifest_member_list` | `member_extraction_results` (page status), a first `member_verification_summary` from Extracted (Final replaces it) | `imaging/_member_*.csv` |
| 10 | `page_subtype` | every page | best text + blank / junk; the encounter model per page (2026-12-06), stored as `axes.encounter_model` (class + probabilities) | `page_classification` | `imaging/_codeable.csv`, `staging/page_classification.json` |
| 11 | `dos_extract` | not blank / junk | best text + page type | On a Demographics page the DOS is kept only when its confidence (the model's probability) is above 0.80, else none (2026-12-09, user; `dos_canon.json` min_confidence_by_family). `dos_extraction_results` | `imaging/_dos.csv` |
| 12 | `llm_assist` | The one LLM stage (2026-12-06, Overview stage 9). Each earlier stage flags only its very unsure pages (`staging/llm_flags.csv`; thresholds `resources/canon/llm_canon.json`): readability Q1, blank / junk B1-B2, page type T1-T2 (confidence under 60%; Others), DOS D1-D6 (D6: a Progress Note page whose DOS differs from both neighbouring Progress Notes', 2026-12-09, user); a rejected DOS answer keeps the Extracted DOS only above 80%, else Not Found (a failed call keeps it); agreeing with a pick at or under 50% is not compounded (at most 0.70); the stay's Admit / Discharge header is proof; agreeing with a date that has no key needs a date-of-service key as proof, and history-table dates (Past Medical History, problem list) are never the DOS; a page on which a new note starts partway down (the ending note's signed-by line / Visit Diagnoses, then the next note's banner and Encounter Date) starts a new encounter, takes that note's date, and keeps the signature above the start (`continuity/note_start.py`, `note_start_canon.json`; 2026-12-09, user); that page is shared (`page_continuity_results.is_shared_start`): it also ends the previous encounter (Encounter tab 1–2, 2–3), its signature is that encounter's last-page signature and never the new encounter's first-page one, and ground truth may share one page between two encounters, member M1-M3, provider P1-P4. One Azure OpenAI call per flagged page for every flagged question whose switch is on (`LLM_ENABLED` master, `LLM_READABILITY`, `BLANK_JUNK_LLM`, `LLM_PAGE_TYPE`, `LLM_DOS`, `LLM_MEMBER`, `LLM_PROVIDER`), at most `LLM_BUDGET_PCT` (25) % of the chart's pages, worst confidence first; the rest are listed for review. Every page a stage flagged for blank / junk goes over and above that limit (2026-12-08, user; its other questions ride in the same call), and so does every readability page and every page with a page type, DOS, member or provider flag at or under 50% confidence, every flagged metric of the page in its one call (2026-12-09, user, `low_confidence_always_at_or_below`); an answer from an earlier run on a question not sent this run is cleared; B1 is a short page, not Blank, that needs debate (DistilBERT disagrees or is unsure at p(junk) 0.35-0.65, or the verdict is under 70%) B3 an unsure card (with its image; the LLM may make it main) and B2 is off (2026-12-10). Every page whose average confidence over all its metrics is above 80% is a candidate too, flagged or not (2026-12-09), and always goes, most sure first, even past the limit (2026-12-09, user); these pages count against the limit, so the other flagged pages get only what is left, least sure first. Such a page is asked every metric (H1): page type, DOS, member, provider (none on a Blank / Junk page), never blank / junk (2026-12-09). Blank / junk works through ordered checks, not a word count (2026-12-09, user): card -> junk; header / footer lines set aside; nothing left -> blank, only those -> junk; a continuation with clinical content (or the provider's own signing) -> main however short, without -> junk; an index or links page -> junk; anything else with lines of its own (forms included) -> main; a short page goes with its image. Page type gets the page and the previous page (one engine) and answers one taxonomy path; it goes to `page_classification.llm_*` and imaging_final's Final vote reads it (`llm_assist/values.apply_to_classification`). An answered value's confidence is the higher of the LLM's (at most 95%) and the previous one (2026-12-08); when the LLM agrees, its share is first 1 - (1 - LLM) x (1 - previous), at most 95% (2026-12-09). The LLM changes a DOS only with specific proof (2026-12-09, user): a keyed candidate of the key / value extractor, or its own `proof` (a DOS key and the page line it is on) that the stage checks is on the page, in its body (not the first / last two lines: running header / footer) and not a print or time stamp ("7/10/25, 2:30 PM"); otherwise the change is refused and Extracted kept. The LLM first checks the Extracted DOS against the page; when it is not on a date-of-service line and the page shows none, the answer is Not Found (`llm_method` not_found, `wrong_because`), accepted only when the date sits on no line with a DOS key of the extractor and no DOB / print / fax / amended / next-visit / signature word (2026-12-09, user). A scanned or handwritten signature mark at the page end counts as signed with no wording (`mark` image) when the handwritten-signature detector found ink there or the LLM is at least 85% sure (2026-12-09, user). The prompt gives the LLM a confidence scale (0.97+ plainly shown, 0.85-0.95 one small doubt, 0.60-0.80 a judgement). A page classified Non-Codable has signature No in Extracted (LLM assist) (`llm_method` non_codable, 2026-12-09, user); it is asked the provider question only when its page type is asked in the same call, and the answer counts only if the LLM makes the page Codable. So is a page the LLM's page-type answer makes Non-Codable. The provider FACTS carry the page's codability and the prompt tells the LLM a Non-Codable page is never signed, and Final clears any Non-Codable page's signature again as its last step. A wrong-format answer is asked once more; answers are cached by the request's SHA-256 under `outputs/llm_cache/`, so a rerun gets the same answer at no cost (`cache_answers`). The rotation stage's R1 calls are listed in `llm_assist.csv` too; an R1 turn is kept only when the page reads at least as well at it (2026-12-08). Fixed system prompt (`resources/canon/llm_prompts.json`, key lists from the extractors), numbered candidates, strict JSON; answers checked (a date a candidate or on the page, a name on the page, readability No only with a visible cause) | the full page image (readability, provider, handwritten / mixed pages) else its full layout text; blank / junk adds the previous and next page on one engine | `quality_detail.readability_llm`; blank / junk: `llm_blank_junk_flag` / `llm_junk_subtype` / `llm_confidence` / `llm_method` on the final `blank_junk_classification` row (the stage's verdict stays; later stages read the LLM's, 2026-12-08); a page it turns from Blank / Junk back to a normal page is extracted again -- member, page type and DOS, that page only (`modules/llm_assist/reextract.py`, 2026-12-08); `llm_*` columns of `dos_extraction_results` / `member_extraction_results` / `provider_signature_results` (`llm_method` llm / extracted / rejected / ambiguous / dropped / not_found / non_codable; every page, a copy of Extracted when not answered); `page_usage` per call | `staging/llm_assist.csv`, `staging/llm_usage.csv` |
| 13 | `continuity` | every page | page types, dates (after LLM assist), signatures at the page end only (after LLM assist); no junk page turned back to Main (2026-12-08, user: the short-page rejoin and the carried-on undo are off; pages they rejoined earlier are junk again on the next run). Then the **duplicate check** on the Main pages (`DUPLICATE_CHECK_AT=continuity`, the default; 2026-12-06 encounter against encounter: `modules/continuity/dup_check.py`, same-engine body text, more than 100 words and lengths within 90%, a standalone page vs standalone pages within 5 Main pages (match or containment), an encounter vs earlier encounters with the same Final DOS, one-to-one matches only; duplicates join their original's document) and the **Progress Note sections**: each Progress Note document's pages are Note (through the page the provider signs) or Additional (after it), the signed page is the note end (`modules/continuity/pn_sections.py`; Operative Note documents too since 2026-12-07, their operative body standing for Assessment / Plan, `note_section_families` in `continuity_canon.json`); where the rules have no provider signature after Assessment / Plan, the note-end model picks the page (`modules/continuity/ml/note_end.py`, `models/continuity/note_end_model`, 2026-12-07; `note_end_reason` = `model`, under 0.5 reviewed) | `page_continuity_results` (+ `pn_section`, `is_note_end`, `note_end_reason`, `note_end_confidence`); duplicates: `blank_junk_classification` pass 3 | `staging/continuity.json` (`progress_notes`, `duplicate_check`), `imaging/_continuity.csv`, `staging/blank_junk.json` |
| 14 | — (`encounter_type`) | removed from the chain 2026-12-06 (Overview step 10; its `pipeline_stage` row kept, not phase 1). Continuity decides each document's encounter type (`modules/continuity/encounter.py`, `encounter_canon.json`): only Progress Note / Discharge Summary documents get a setting (others Not Applicable); a discharge-related page -> Inpatient; else the first page's model answer at 0.60+; else the pages vote with their probabilities (first page x2, a Progress Note's Additional pages out); else the family default (Progress Note: Outpatient F2F) at 0.40 | — | `encounter_type_results` (written by continuity) | `imaging/_encounter.csv` (written by continuity), `staging/continuity.json` `encounters` |
| 15 | `page_sequencing` | every page (junk set aside) | best text + documents (a Progress Note's Note and Additional pages ordered apart) | `page_sequencing_results` | `imaging/_sequencing.csv` |
| 16 | `imaging_final` | every page | all of the above (2026-12-09: a Lab Report page right after an unsigned Progress Note page with the same note title near the top and no other DOS is Progress Note / Lab and Imaging Results, Codable, `imaging_final/lab_in_note.py`; a run of lab pages follows the note until a signed page and a lab page kept in its note never holds the note's provider signature unless continuity marks it the note end, `imaging_final/encounter_signature.py`; one signature survives per encounter: the signed one of the last page and the note-end page, the later first, else the first (top) page's (2026-12-09, user); 2026-12-07: a Progress Note page's sub-type needs its header on the page, else the previous page's in the document, else Progress Note / Summary, `imaging_final/pn_subtype.py`; special studies -- Holter, ECG, Audiology, Echo, stress test, PFT, sleep study -- keep their own type in any document, radiology is still re-placed; both lists in `resources/canon/page_final_rules.json`), DOS / member from Extracted (LLM assist) (in a Progress Note encounter a middle lab / medication page's provider signature is dropped, another middle page's kept at x 0.80; 2026-11-24) | `imaging_final`; then (2026-12-06, stage 13) the chart's member decision from the Final member values of Main pages (duplicates set aside; an LLM name / DOB verified again, an ambiguous LLM page never wrong member, Needs Review when it is all that stops Rejected) into `member_verification_summary`, and chart quality (readable / pages with a readability answer, each No with its reason) into `chart_list.chart_quality` / `chart_quality_detail` (`modules/member/chart_decision.py`) | `imaging/_final.csv`, `imaging/_member_verification.csv` |

**Learned models (2026-11-22).** Continuity and sequencing each have a learned model beside the
rules. **Continuity runs one way, the hybrid** (2026-12-05, user: no mode, no shadow): the rules score
every meeting point, the clue model with the page-pair text model decides the document breaks, the fixed
rules apply after it (a missing model: the rules decide, and `/health` says so), in the same tables and columns, and where it disagrees with the rules the chart's
`staging/continuity.json` lists it under `model_check`. That file is the one continuity output (v3, 2026-12-05): a row
per neighbouring pair with every check as "Name (points / weight)" (e.g. "Different DOS (0 / +5)"), the break score,
the rules' answer, any fixed rule, the model and text model, the text flow, the short-page check and review. `SEQUENCING_MODE` = `rules` | `ml` | `shadow`; **sequencing runs `shadow`**: the rules' order is written and
the repair's moves go to `staging/sequencing_shadow.json` (page names and scores, no text). The models are
`core-pipeline/models/continuity/` (clue model and int8 text model; copied onto each host, not in git) and
`models/sequencing/pair_model/`; without them the stages run on rules. Trainers: `training/continuity/`,
`training/sequencing/`. The continuity rules count only a signature at the END of the page (a typed
end-of-note one or a handwritten signer; not mid-page, not a header "Signed by", not a lab signature in a
results block) for the signed-page break, after LLM assist (its answer wins where it ran).

Every stage also writes a `pipeline_jobs` row and updates `page_stage_status` per page.
One bad page never sinks a chart: its error goes in `page_stage_status.error_message` and
the stage carries on.

---

## 4. Why a page drops out

```
page ──► Tesseract + Docling (one OCR step)
           ▼
      Final OCR 2 (Azure; the Azure rule decides, rows 0, 1, 2 skip it)
           ▼
      blank / junk, one pass on the best text (2026-12-06: pass 1 removed, its sure rules run here)
           │ blank or junk ──► no member, no DOS, no encounter
           ▼
      member, page type, DOS, LLM assist on the best text
           ▼
      continuity ──► duplicate check (Main pages) ──► duplicate: joins its original's document, no encounter,
           │                                          no sequencing, Final copies its original's values
           ▼
      Progress Note sections (Note / Additional, note end) ──► encounter type per document ──► sequencing, Final
```

A skip is recorded as `page_stage_status.status = 'skipped'` with a `skip_reason`.
A skipped page counts as done, so a chart of blank pages still completes.

**Who goes to Azure (Final OCR 2): the Azure rule** (2026-12-06, user; Overview stage 4;
`core-pipeline/modules/ocr/routing.py`, thresholds in `resources/canon/ocr_routing_canon.json`;
replaces the routing table of 2026-11-14). Type: the model's Form / Visual, else the handwritten
share (< 10% Printed, 10-25% Mixed, > 25% Handwritten). Quality: High >= 0.70, Medium >= 0.40;
a grade flip (Handwritten graded High shown Medium, a match-rate downgrade, Low raised after Azure) caps
`quality_score` into the new band (down 0.69 / 0.39, up 0.40 / 0.70), the analyzer's raw score kept in
`quality_detail.raw_quality_score` (2026-12-06).
Match: Docling (Final OCR 1) vs Tesseract, the same Text Match Rate the OCR screen shows (distinct words, shared / all, markup left out; 2026-12-08, user: was Dice on word counts, which read higher, so a page shown at 89% skipped Azure). Gibberish: the share of Docling's word tokens
that are not words (not in the dictionary or our canon vocabulary, or a special character inside the
word; numbers / dates / codes left out; under 20 tokens not judged; `modules/ocr/gibberish.py`, measured
on Tesseract and Docling, stored in `quality_detail.routing.gibberish_rate`).

| # | Page | Azure | Final Quality |
|---|---|---|---|
| 1 | Printed, scan High, match >= 95%, gibberish <= 15%, first / last lines match | No | High |
| 2 | Printed, scan High, match 90-95%, gibberish <= 15%, first / last lines match | No | Medium |
| 3 | Printed, scan High, anything else | Yes | Low |
| 4 | Mixed, Handwritten, Form, Visual, Uncertain; or a scan not High | Yes | the scan's, then the re-grade |
| 0 | no ink at all (a measured blank page) | No | the scan's |

Blank / junk no longer keeps a page from Azure (the old row 12; pass 1 itself removed 2026-12-06):
every page goes where the rule sends it (more pages billed). The re-grade runs after Azure on every page but row 0: the
average overlap of the engines that read it; under 50% one level down, under 10% Low. Each run writes
`imaging/<chart>_ocr_routing.csv` and logs the count per row and the pages sent.

**The same-engine rule** (2026-12-06, `modules/ocr/same_engine.py`): two pages are compared on one OCR
engine, the first both read: Doc Intel, Docling, Tesseract. Blank / junk (a short page against its
neighbours), the duplicate check, continuity's gap clues and text model, and the LLM stage's layout all
use it. The continuity clue model (`continuity/ml`) scores each page on its own best text.

2026-11-19 (user), on top of the rule:

- **Top / bottom row check** (stage 4, `modules/ocr/edge_check.py`): Docling's first and last row
  against Tesseract's first and last line, on pages whose Tesseract is trusted (printed, not
  Low). Letter for letter the same but split or run together differently ("PaulDate of Birth")
  -> Tesseract's line replaces Docling's span in the stored Docling text (content and markdown;
  the word boxes stay Docling's). Not there at all -> **missing**: the overlap is cut to just
  under 90%, so a Printed page cannot be row 1 / 2 for it: Low and Azure (row 3). Since 2026-12-06
  the spacing-only fix runs on every Docling line (not only the first and last): a line with the same
  letters as a Tesseract line, split differently, takes Tesseract's spacing (`spacing_fixed` in the JSON). Stored as
  `edge_check` in the Docling JSON and `edge_top` / `edge_bottom` in the routing CSV.
- **After Azure**, any Low page it read whose three engines agree on 50% or more is Medium.
- **Readability** (stage 5, [`specials/READABILITY_V2_LOGIC.md`](specials/READABILITY_V2_LOGIC.md)):
  the bands (2026-12-06, user; replace R1-R6). Match = across every engine that read the page;
  gibberish = the best engine's gibberish rate (`modules/ocr/gibberish.py`). **Sure No** (red, review,
  0.90 + by margin, at most 0.99): R1 match < 20% (25% before 2026-12-12); R4 gibberish > 60%; R3 not visible at p 0.90+ with
  under 20 tokens; R5 under 20 tokens with sharpness or contrast under 30; E1 a strong text cut at the
  page edge (2026-12-05, `modules/ocr/edge_cut.py`: lines running into the left / right edge ending in
  broken words, confirmed by ink at the image edge; weak -> review). **Yes**: R2 match 80%+ and
  gibberish 15% or less (0.90-0.99); R6 everything else (0.50-0.90 by margin, under 0.70 human
  review). **Q1** (2026-12-12: match 20-50% at any gibberish, or a broken edge at any match): the readability
  LLM inside this stage, whose answer (at most 90%) Final takes. Tesseract's gibberish alone never decides. A
  Blank page is Not Applicable (R0, in Final), never No. Thresholds:
  `resources/canon/readability_canon.json` `bands`.
- **Rejection Rules** (review-ui, Image Quality): a Low page whose final match rate (three
  engines when Azure read it, else Docling vs Tesseract) is under 20%.

**Blank / junk pass 2, in order** (full logic: [`specials/BLANK_JUNK_LOGIC.md`](specials/BLANK_JUNK_LOGIC.md)):

```
blank / tiny / placeholder / cover mark / End of Report (< 10 words)
  ─► visual < 20 words (Main) ─► > 30% handwritten (Main)
  ─► Electronic Signature, none on the previous / next non-blank page, p(junk) < 0.95 (Main)
  ─► lab result words (Main) ─► 2+ ICD-10 codes or Social History (Main)
  ─► card (Junk / Cards) ─► Fax header, unsigned (Junk / Letter/Fax)
  ─► contents page: "Index" / "Contents" title + page numbers (Junk / Others)
  ─► short page (content in the top 20%):
        a. the page before ends in its Electronic Signature, carried on here
           (provider name / credentials or a date on this page) ...... Main
        b. < 5 distinct words not on the previous / next page ........ Junk / Others
  ─► the classifier (an invoice is Main; a terms page, T&C / Terms and Conditions, is Junk / Others)
```

---

## 5. Manifests and ground truth: a separate job (db-utilities)

```
metadata_R1_B1.csv / ground_truth.xlsx  (a file in db-utilities/input, or a Blob prefix)
   ──► docker compose run --rm db-utilities manifest ...      ──► manifest_member_list
   ──► docker compose run --rm db-utilities ground-truth ...  ──► page_ground_truth
```

`db-utilities/` is its own deployment (code, image, `.env`); core-pipeline and review-ui
never load these files. A manifest can be loaded before or after its charts run:
`record_id` is the chart name, and the member stage reads the table when it runs (no rows
= the member stage waits). `run_id` / `batch_id` come from the `R#` / `B#` in the file name.

---

## 6. Running a chart again

| Request | What happens |
|---|---|
| same `input_path` + `chart_name` | Pages already in the workspace are reused; **every stage runs again**, including OCR (Azure is billed again) |
| `"skip_ocr": true` | OCR is reused; everything else runs again. No Azure bill |
| `"only": ["dos_extract"]` | Only those stages, on what is already in the chart folder |
| `"run_through": "ocr_final2"` | Stops after that stage |
| `"skip_completed": true` | A chart already completed / needs_review is not run |
| CLI `python cli.py run --resume` | Completed pages are left alone (the API has no resume) |

`only` and `skip_ocr` need the chart folder, which is deleted 7 days after the chart's
last run. After that, run the chart in full.

---

## 7. Chart status

```
received ──► downloading ──► processing ──► completed
                                  │     └──► needs_review   (member verification unresolved)
                                  └────────► failed ──► processing (run again)
```

`chart_list.status` is the lifecycle and `current_stage` the position: the earliest
stage, in `pipeline_stage.seq` order, where not every page is completed or skipped.
Both are worked out from the page rows after every stage, never set by hand. Accept /
reject is on `member_verification_summary`, not on the chart status.

---

## 8. Where the time goes

Most of a chart's wall-clock is OCR: Tesseract on every page, RapidOCR, then Azure for
the pages the Azure rule sends; stage 5 is the billed one.
`python cli.py usage --days 7` shows the real numbers per day: runs, pages, time and
Azure cost (`run_usage`); `page_usage` has the cost of each page (Doc Intel, LLM calls), priced
from `resources/canon/price_canon.json` (Doc Intel $0.60 per 1,000 pages).

---

## 9. The Service Bus queue (built 2026-11-08, off until RUN_MODE=queue)

With `RUN_MODE=inline` (the default) the API runs the stages itself, in the background of the
same process (§2). With `RUN_MODE=queue` in `core-pipeline/.env` it hands each chart to the
Service Bus queue `chart-runs` and separate workers run it
(`docker compose up -d --build --scale worker=3`; worker = `python -m apps.worker.queue_worker`):

```
 caller ──X-API-Key──► orchestrator API (1 copy, small, no models)
                           │  records the run, 1 message per chart (session = chart_id)
                           ▼
                  Service Bus queue "chart-runs"
                     │            │            │
                     ▼            ▼            ▼
                  worker 1     worker 2     worker 3      docker compose up --scale worker=3
                  1 chart      1 chart      1 chart       models loaded once per worker
                     └────────────┴─────┬──────┘
                                        ▼  each worker runs §2's stages and writes
                               Postgres (Cosmos later) + Blob directly
```

- **The API stops processing charts.** It checks the key (`API_KEY_REQUIRED=true`), records
  the run, queues one message per chart and answers `202` with a `run_id`. Status:
  `GET /api/runs/{run_id}`, or `?wait=60` for a small chart.
- **Workers pull one chart at a time.** A batch spreads itself over the workers; adding a
  worker needs no code change.
- **Session = chart_id**, so the same chart never runs twice at once.
- **Crash-safe.** A dead worker's message returns after its 5-minute lock and another
  worker carries on, skipping finished stages. After 5 failed deliveries it goes to the
  dead-letter queue.
- The stage chain, the tables and review-ui do not change.

The VM side (worker count, memory): [specials/VM_GUIDE.md §3](specials/VM_GUIDE.md). The
whole plan and what is still missing: [specials/PLATFORM_PLAN.md](specials/PLATFORM_PLAN.md).
