# LLM usage: every call, what triggers it, and its prompt

Last checked against the code on 2026-12-18. The prompts in Part 3 are copied from
`core-pipeline/resources/canon/llm_prompts.json`; that file is the source, so check it after any prompt change.

## 0. The decoupled design (2026-12-19, being built)

The user's design (`Desktop/f.md`, "LLM calls: critique and a decoupled design") replaces the calls below in stages:
one prompt = one scenario = one question about one field.

| Piece | Where |
|---|---|
| Scenario registry: 47 rows of the design's tables (44 Send), each with trigger, sends, input, cap, decision, system prompt, per-item user template, answer spec | `core-pipeline/resources/canon/llm_scenarios.json` (prompts copied verbatim from f.md; edit them here) |
| Rule packs CORE, FRAME, MAIN, JUNK_BLANK, UPRIGHT, TAXONOMY, PATIENT, SIGNER, DOS_RULES | `core-pipeline/resources/canon/llm_packs/*.txt`, expanded where a prompt names `<<NAME>>` |
| Prompt version: first 12 hex of SHA-256 of the expanded system prompt + user template; a call group's static system prompt (CORE once, packs once, each scenario's block) | `modules/llm_assist/scenarios.py` |
| Batched calls: items cut by text 5 / small image 4 / full image 2 / image pair 2; ITEMS / ASK / FACTS / IMAGE / TEXT / ANSWER wrapper; strict schema per batch; each item and scenario checked alone | `modules/llm_assist/batch.py` |
| Caps: one reason per page per metric; rotation, readability, blank / junk uncapped; page type, member, signature 40%, DOS 60%; Always first; a page over 80% Spanish always goes | `modules/llm_assist/caps.py` |
| Answer cache (page as sent + prompt version + FACTS) | `common/llm_cache.py`, `staging/llm_cache.json` |
| Resolver: highest-priority scenario wins per field, disagreements flagged, failed calls kept apart | `modules/llm_assist/resolver.py` |

Value layers (user, 2026-12-19): rotation, readability, blank / junk, member, DOS and signature answers go to Final (LLM)
only; the page-type answer goes to Final too (continuity reads it); a field no LLM asked keeps Extracted = Final =
Final (LLM). Modules move onto the registry in this order: rotation, readability, blank / junk; signature, DOS, member;
page type last. Until a module moves, the sections below describe it.

**Moved so far:** member / signature / DOS in `llm_final` (stage 5, 2026-12-19: each page's reasons become
`mem.*` / `sig.*` / `dos.*` scenarios, one per page per metric, each metric's budget from `caps.py` -- member and
signature 40%, DOS 60%, Always cases first -- and one batched call per group 5 / 6 / 7; new triggers M4 missed first
page, M6 handwritten page with no name / DOB, S2 handwritten closing page, D3 list page with a DOS, and from the extraction rows S5 weak / address-word credential, D4 date from a header /
footer band, D5 admit-discharge range on a report page, D8 two or more weak dates, D9 weak / keyless key or score under
0.30; S7 Skip; S3's
`note_ends_here` stored, no regrouping; the checks on each answer unchanged), the chart call in `llm_encounter`
(`chart.type_consistency`, group 8; a kept change also sets Final (LLM) codability), blank / junk (call group 3, the five live cases: `bj.card`, `bj.visual_junked`, `bj.contents`,
`bj.short_header_end` for the S21 title box, `bj.short_junked` for a spill-over; which pages go and the guards on
the answer unchanged; Final (LLM) only), duplicates (new, call group 9: `dup.*` DU1-DU6 on the dicey pairs only, the yes / no at 0.90+;
see DUPLICATE_LOGIC.md), readability (`read.edge_cut` Q2, `read.low_match` Q1, `read.handwritten_low` Q3 -- new: every page over 25%
handwriting, any match; batched 2 a call; a confident `blank` answer makes the page Blank in Final (LLM) only), rotation (`rot.turn`, 2026-12-19). Its turn still turns the image OCR reads, but Extracted and Final
keep the algorithm's turn and confidence; Final (LLM) takes the LLM's (`llm_final`, `llm_detail.rotation`).

## 1. How every call works

| Item | Value |
|---|---|
| Provider | Azure OpenAI only (the client's tenant): `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_KEY`, `AZURE_OPENAI_DEPLOYMENT`, `AZURE_OPENAI_API_VERSION` (default `2025-04-01-preview`) |
| Model | The deployment named in `AZURE_OPENAI_DEPLOYMENT`: `gpt-6-luna` since 2026-12-19 (was `gpt-5-mini`; any gpt-5 or later deployment gets the reasoning parameters); `AZURE_OPENAI_REASONING_EFFORT` default `minimal`. Per call group (2026-12-20, user): `reasoning_effort` on a metric in `llm_scenarios.json` overrides it -- DOS (7) and duplicates (9) reason `low`, the rest use the `.env` effort (gpt-6-luna has no `minimal`: sent as `none`). |
| One caller | `core-pipeline/modules/llm_assist/caller.py` `ask()`: every stage goes through it |
| System message | `shared` in `llm_prompts.json`: the same text on every call, so the provider caches it |
| User message | The task block(s) `tasks.<name>` with their `{placeholders}` filled by the stage, then the page text **or** the page image(s), never both for one page |
| Page text | Full layout text (`modules/llm_assist/layout.py`): each line with its position (`y=0.00` top to `1.00` bottom) and a label (`[section_header]` / `[text]`, tables kept). Engine: Doc Intel, else Docling, else Tesseract; neighbours compared on one engine |
| Images | JPEG quality 80, longest side 2048 px (`image_side`) |
| Answer | Strict JSON schema per task (`modules/llm_assist/schemas.py`, `structured_output: true`), validated before use; every answer has `confidence` and `reason` |
| Attempts | 1 (`attempts`); a failed call keeps the stage's own value. No answer cache: every call is asked |
| Parallel calls | 2 (`workers`) |
| Prompt version | First 12 hex of SHA-256 of `shared` + the task blocks used, kept with each answer |
| Usage | Tokens and cost to `run_usage` and `page_usage` (DB), `staging/llm_usage.csv`; prices in `resources/canon/price_canon.json` (gpt-6-luna $0.10 input / $0.01 cached input / $0.50 output per 1M tokens; gpt-5-mini kept for older runs) |
| Audit | `staging/llm_checks.csv`: one row per page and check (sent or why not, the stage's value, the LLM's answer and reason, value kept, method, confidence, model, prompt version, tokens). No page text, names, DOB or member IDs are logged |
| Thresholds | `resources/canon/llm_canon.json` |

### Switches (core-pipeline `.env`)

| Switch | Default | Turns on |
|---|---|---|
| `LLM_ENABLED` | true | Master: off means no LLM call anywhere |
| `LLM_ROTATION` | true | 2.1 Rotation |
| `LLM_READABILITY` | true | 2.2 Readability |
| `BLANK_JUNK_LLM` | **false** | 2.3 Blank / Junk |
| `LLM_PAGE_TYPE` | true | 2.4 Page type |
| `LLM_CONTINUITY` | true | 2.5 Continuity |
| `LLM_DOS`, `LLM_MEMBER`, `LLM_PROVIDER` | true | The DOS, member and signature questions of 2.6 Final (LLM) |

A switched-off check keeps the stage's own value. `curl localhost:8001/health` names what is off or missing.

### Where answers go (the three value layers)

* **Extracted** = the stage tables. Readability, rotation and blank / junk answers are stored with their stage (see each section); page type answers wait in `staging/llm_answers.json`.
* **Final** = `imaging_final`: no LLM answer.
* **Final (LLM)** = `imaging_final_llm`: `llm_final` first copies every page's Final row, then writes every LLM answer (its own and the waiting ones). The client view shows this layer.

### Confidence after an LLM answer (`modules/confidence.py`, `llm_canon.json` `confidence`)

| Where | Rule |
|---|---|
| Page type, DOS, member, signature | min(stage's confidence + 0.25 (`raise_max`), the LLM's, 0.90 (`high_ceiling`)); no stage value counts as 0 |
| Rotation | min(the lower algorithm confidence + `raise_max`, the LLM's, 0.90) |
| Readability, blank / junk | the LLM's, at most 0.90 |
| Continuity | min(the model's + 0.20, the LLM's) |
| DOS, two or more different candidate dates | less 0.10 (`dos_multiple_candidates_penalty`) |

## 2. The calls, in pipeline order

### 2.1 Rotation (stage `rotation`), task `rotation`

* **Code:** `modules/llm_assist/rotation.py`. **Switch:** `LLM_ROTATION`. **Budget:** none.
* **When:** Tesseract OSD or OpenCV suggests a turn of 90, 180 or 270 degrees. A page both leave at 0 is never sent.
* **Sends:** the page image and both suggestions with their confidences (`tesseract_deg/conf`, `opencv_deg/conf`).
* **Answer:** `degrees` (0 / 90 / 180 / 270), confidence, reason.
* **Use:** the LLM's degrees win when they differ; the image is turned once, before OCR. Stored in `ocr_quality_results` turn columns.

### 2.2 Readability (stage `ocr_final2`, after Doc Intel), task `readability`

* **Code:** `modules/ocr/readability_llm.py`. **Switch:** `LLM_READABILITY`. **Budget:** none.
* **When (flag Q2, first; 2026-12-19 edge overhaul):** text cut at the left or right page edge -- `modules/ocr/edge_cut.py` finds 2+ lines touching one side that end in a broken word (a right-side hyphen is hyphenation; the image must show ink at the edge), at any match over the Sure No line; the side, cut lines and their zone (top / middle / bottom) go in `{edge_note}`.
* **When (flag Q1):** text match across OCR engines 20-50% (`flags.Q1.match_min` / `match_max`), or a broken edge (first or last line missing in one engine) on a page whose match is under 70% (`edge_match_below`). Under 20% is Sure No without asking; 50%+ with no broken edge is rules only.
* **Sends:** the page image (no OCR text), the match rate, gibberish rate and which edge is missing.
* **Answer:** `readable`, `unreadable_part`, `cut_at_edge`, `cut_matters`, confidence, reason.
* **Use:** stored as `quality_detail.readability_llm` (method llm); Final reads it instead of the rules' answer.

### 2.3 Blank / Junk (stage `blank_junk`), tasks `bj_*`

* **Code:** `modules/blank_junk/llm_cases.py`. **Switch:** `BLANK_JUNK_LLM` (default **off**). **Budget:** none.
* **Never sent:** a page over 50% handwritten, an invoice page (rule O2), duplicates (decided later).
* **When (since 2026-12-16), one case per page:**

| Case (task) | Trigger | Images sent |
|---|---|---|
| `bj_card` | A visual page junked as Cards; or card words found on a page that was not junked | this page |
| `bj_low_confidence` | A visual page junked (not Cards) | this page |
| `bj_contents` | A contents / index page (R4d) the model kept | this page |
| `bj_title_cover` | A title box over a blank page junked by short rule S21 | this page |
| `bj_spill_over` | A short page junked as a continuation of its neighbour | this + previous page |

  The prompts `bj_blank_with_text`, `bj_header_only`, `bj_fax_cover`, `bj_placeholder` and `bj_overturned` still exist (Part 3) but nothing sends them since 2026-12-16.
* **Answer:** `verdict` (main / junk / blank, or card_front / card_back / not_card, cover / not_cover, contents / not_contents), `junk_subtype`, `continues_note`, confidence, reason.
* **Use:** `blank_junk_classification.llm_*` and `staging/llm_answers.json`; Final (LLM) takes it. Later stages read it through `common.db.get_blank_junk_final`.
* **Separate, manual:** `python -m modules.blank_junk.llm_review <chart>` (`modules/blank_junk/llm_review.py`) sends pages marked `review_llm_bj` with the previous and next pages and writes `staging/blank_junk_llm_review.json` only; nothing in the database changes. Its prompt is built in that file, not in `llm_prompts.json`.

### 2.4 Page type (stage `llm_page_type`, before continuity), task `page_type`

* **Code:** `modules/llm_assist/page_type_stage.py`. **Switch:** `LLM_PAGE_TYPE`. **Budget:** none.
* **When:** flag T1 (page type confidence under 60%, `flags.T1.confidence_below`) or T2 (page type Others). Never a Blank / Junk page.
* **Sends:** the page's layout text and section headers, **or** its image instead when it is handwritten, mixed, a form, visual or read Low; the top leaves with probabilities, the taxonomy leaf list, the previous and next pages' types, the previous page's encounter type and the encounter model's.
* **Answer:** `leaf` (a taxonomy leaf), `encounter_type`, `encounter_confidence`, confidence, reason.
* **Use:** kept in `staging/llm_answers.json`; `llm_final` writes it on `imaging_final_llm`. Continuity and Final still read the model's page type.

### 2.5 Continuity (stage `continuity`), task `continuity`

* **Code:** `modules/continuity/llm_check.py`. **Switch:** `LLM_CONTINUITY`. **Budget:** 3 calls per 50 pages, rounded up (120 pages = 9).
* **Candidates (least sure first):** every break / continue call of the clue model (confidence max(p, 1 - p)), every Progress Note end the model chose, every page with an in-page split flag (S1, confidence 0.50). One call per pair of neighbouring pages A, B.
* **Sends:** both page images (no OCR text), the model's call and probability, each page's type, DOS and signature, A's section, B's first header, whether the running header is the same.
* **Answer:** `break`, `section` (main / additional), `split_inside_b`, confidence, reason.
* **Use:** break / continue decides that meeting point (`decided_by` llm); section moves the note end; a split inside B sets B's split flag (review and llm_final), never a new document.

### 2.6 Final (LLM) (stage `llm_final`), tasks `final_page` + `member` / `signature` / `dos`

* **Code:** `modules/llm_assist/final_stage.py`. **Switches:** `LLM_MEMBER`, `LLM_PROVIDER`, `LLM_DOS`.
* **Budget:** at most 50% of the chart's pages (`final_check.max_pct`), least sure first; a page with a DOS question always goes, outside the limit.
* **Never sent:** duplicates, Blank / Junk pages, Sure No (unreadable) pages.
* **One call per page** holding all its open questions, from the page's cart (`staging/llm_flags.csv`) plus the final checks:

| Question | Flags / checks that open it |
|---|---|
| `member` | M1: full name or DOB under 50%; M2: two or more people among the page's patient contenders (a second name needs the model above 0.98). M3-M5 off |
| `signature` | P1-P4 provider flags; signed on a Non-Codable page; signed mid-way through a Progress Note; a Progress Note's note end unsigned |
| `dos` | D1: DOS under 60%; D2: weak source / tier under 30%; D5: two or more dates under 50%; D6: differs from both neighbouring Progress Notes; D7: two dates each above 0.80; Final DOS differs from Extracted; S1 in-page split |

* **Sends:** `final_page` (the page's Final type, position, Extracted and Final DOS, the previous page's type, DOS, signature and last 3 lines as context only) plus the open question blocks; the page text, or its image when handwritten, mixed, a form, visual or read Low.
* **Answers:** member `names`, `dobs`; signature `signed`, `provider_name`, `credentials`; dos `dos_from`, `dos_to`, `not_found`, `wrong_because`, `proof {key, line}`; each with confidence and reason.
* **Checks before use:** a DOS must be a candidate or printed on the page; a changed or keyless DOS needs proof (a date-of-service key on its line); a DOS before 2015 is refused (`dos_canon.json` `old_dates.floor_year`). Member match stays No unless both name and DOB match the member; two people mean No.
* **Use:** writes `imaging_final_llm` (`final_llm_*`), plus the waiting page type and blank / junk answers.

### 2.7 Encounter consistency (stage `llm_encounter`, last), task `encounter_consistency`

* **Code:** `modules/llm_assist/encounter_stage.py`. **Switch:** `LLM_PAGE_TYPE` (under `LLM_ENABLED`). **Budget:** one text call per chart, split at encounter boundaries over 300 pages (`encounter_check.max_pages`).
* **Sends:** no page text or images: every page in order, grouped by encounter (number, Final type L1 > L2, recognised section headers, DOS, Main / Additional, whether llm_final changed it). Duplicates and Blank / Junk pages left out.
* **Answer:** `changes`: only the pages whose type breaks their encounter (`page`, `to`, `reason`).
* **Use:** a change is kept only when the new type is a taxonomy leaf in the page's own family or its encounter's; written to `imaging_final_llm.page_type` / `page_subtype`; confidence unchanged.

## 3. The prompts (verbatim)

`{name}` is filled per page by the stage (shown in each task's FACTS). The DOS, member, signature and page type
vocabularies inside the prompts come from the extractors' own key lists (`modules/llm_assist/prompts.py`).
The top-level `opening`, `blocks`, `user`, `give` and `rotation` entries of `llm_prompts.json` belong to the old
single `llm_assist` stage; no stage sends them, so they are not repeated here.

### 3.1 System message (`shared`, every call)

```text
You review pages of a scanned, de-identified medical chart for a coding team.
Answer only from what you are given: the page text, the page images and the
FACTS block. Never guess a value that is not printed on the page.

Rules:
- Reply with ONE JSON object, exactly the shape the task asks for, no prose.
- "confidence" is 0 to 1: how sure you are of THIS answer.
  0.95+ only when the page states it plainly; 0.60-0.80 when you had to judge;
  under 0.50 when you are mostly guessing.
- "reason" is one short sentence a reviewer can check against the page.
- To change a value the stage gave you, quote the page line that proves it
  in "proof". No proof, no change: keep the stage's value.
- When in doubt, keep the stage's value. A wrong change costs more than a
  missed one.
- Lines are given with their position on the page, y = 0.00 (top) to
  1.00 (bottom).
- Each task below has the same parts: QUESTION (what to answer), YOU GET
  (what is sent), DECIDE (the rules), FACTS (what the pipeline knows) and
  ANSWER (the JSON to return).
```

### 3.2 `rotation` (2.1 Rotation)

```text
QUESTION: How many degrees clockwise make this page upright?
YOU GET: this page's image.
DECIDE:
- Judge where MOST of the page reads: the body text, or the main picture
  when there is little text.
- One upright line (a stamp, a fax header, a page number) on a turned body
  means the page is turned.
- A table or form reads the way its row labels read.
- No text and no picture -> 0.
FACTS: Tesseract suggests {tesseract_deg} degrees ({tesseract_conf});
OpenCV suggests {opencv_deg} degrees ({opencv_conf}).
ANSWER: {"degrees": 0 | 90 | 180 | 270, "confidence": 0-1, "reason": "..."}
```

### 3.3 `readability` (2.2 Readability)

```text
QUESTION: Can a medical coder read this page's clinical content?
YOU GET: this page's image.
DECIDE:
- Judge the image: poor OCR on a clear image is still readable.
- Readable: a coder can read the diagnoses, plan, results, dates and
  signature on the page, even if some words are faint.
- Not readable: the clinical lines are blurred, cut, faded, covered or too
  small to read with confidence.
- When the edge check reports a missing line: is text cut off at the
  image's edge, and does the missing part hold clinical content?
FACTS: engines agree on {match_rate}% of words; gibberish
{gibberish_rate}%; edge check: {edge_note}.
ANSWER: {"readable": true | false,
 "unreadable_part": "none" | "top" | "bottom" | "left" | "right" | "most" | "all",
 "cut_at_edge": true | false, "cut_matters": true | false | null,
 "confidence": 0-1, "reason": "..."}
```

### 3.4 `bj_card` (2.3 Blank / Junk: card)

```text
QUESTION: Is this page an ID or insurance card, front or back?
YOU GET: this page's image only.
DECIDE:
- Card signs: a licence or state ID; a Medicare, Medicaid or health plan
  card; member services or claims phone numbers; Rx BIN / PCN / Group;
  "present this card"; a magnetic stripe or barcode.
- A card-sized box on a mostly empty page is a card ONLY with these signs
  in it. A box alone is never enough: a printed report, form or table in a
  box is not a card -- a patient abstract, an account, charges, payments or
  billing summary (Account Number, Copay, Deductible, Charges, Pay), a
  label or a sticker -> not_card.
- A card stays a card even when it lists a drug plan or a diagnosis.
- A tracing is never a card: EKG / ECG strips, a rhythm or monitor strip,
  a graph or chart with its patient label -> not_card.
FACTS: card clues found {card_clues}.
ANSWER: {"verdict": "card_front" | "card_back" | "not_card",
 "confidence": 0-1, "reason": "..."}
```

### 3.5 `bj_low_confidence` (2.3 Blank / Junk: visual page / low confidence)

```text
QUESTION: The blank / junk check is not sure of this page. Is it main, junk
or blank?
YOU GET: this page's image only (a visual page, judged on itself;
the previous page's verdict is in FACTS).
DECIDE:
- Set aside header and footer lines (letterhead, patient block, report
  title, "Page N of N", fax or print stamps, a running header or footer
  repeated from the previous page). A body line is NOT set aside because its
  words also appear higher up on the previous page: the rest of a box or
  list cut at the page break (one diagnosis, a care timeline) continues the
  note -> "main". Nothing at all -> "blank"; only those lines -> "junk",
  subtype "Cover Page".
- A clinical record, a form of its own, or a continuation of a Main
  previous page -> "main": the rest of its note, box or list carried
  over, even one line (a diagnosis, a care timeline, a plan line).
- A card, fax or cover sheet, unsigned fax letter, records request, index
  or link page, or a page with only a line or two that is no record of its own
  and does not continue the previous page -> "junk" with its subtype.
BLANK / JUNK RULES (2026-12-15). Apply in order.

1. JUDGE THE BODY, NOT THE FRAME
   Set aside: fax and print stamps, letterhead, patient banner, report
   title, "Page N of N", EMR / HIE printout headers ("Printout Information",
   "Document Contents", "Document Source Organization", "generated on"),
   and lines repeated from the previous page's header or footer.

2. MAIN: the body concerns the patient's care, even in one line
   a. Clinical: a note, history, exam, assessment, plan, order, result,
      vital sign, medication (drug, dose, frequency), diagnosis or problem
      list (even 1-2 bare lines with no header, code or date), care
      timeline, EKG / monitor strip, or a signature closing a note.
   b. Electronically signed ("electronically signed by", "e-signed"),
      unless it is a placeholder (3d).
   c. Carry-over: the rest of the previous page's note, box or list, even
      when the same words also appear on the previous page.
   d. Any other page about the patient: lab or imaging; consent or
      authorization; questionnaire; registration or insurance form; order
      or scheduling form; care plan; a letter from the provider or
      hospital; an invoice, bill, statement or notice to the patient
      (every invoice, a retrieval vendor's included).

3. JUNK: only when rule 2 finds nothing
   a. Records-retrieval sheet ("Retrieved by ...", vendor cover)
      -> Cover Page
   b. Records request (plan or vendor letter, RADV / risk adjustment
      audit, "awaiting the medical records"), or any Advantmed page beyond
      a fax header line -> Record Request/Transmittal
   c. Fax or cover sheet, or an unsigned letter sent by fax
      -> Letter/Fax or Cover Page
   d. Placeholder ("note / document / report not downloaded, retrieved,
      received or available") -> Others. Its provider, date or e-signature
      line describes the missing note; it does not make the page main.
   e. Contents / index or separator page -> Others. Only the frame from
      rule 1 (a repeated header, banner, letterhead), or a title for the
      next page -> Cover Page.
   f. ID or insurance card, front or back -> Cards

4. BLANK: no text at all, or only stamps (page number, fax or print line).

5. continues_note = true when the previous page is a Main note and this
   page carries any of it on (only where the answer has the field).

6. Change the verdict you were given only when very sure (confidence
   0.9 or more); otherwise keep it.
FACTS: verdict {verdict} at {confidence} ({reason}); model {model_conf};
previous page {prev_verdict}; subtypes {subtypes}.
- continues_note: true when the previous page is a Main note and this page
  holds anything of that note carried over below its header -- a
  diagnosis, a care timeline, admission / discharge dates, a plan line, a
  result, a medication, the rest of a box or list -- even one line or a
  word; false when it holds only a running header / footer, a stamp or
  "continued". It decides on its own: true makes the page main.
ANSWER: {"verdict": "main" | "junk" | "blank", "junk_subtype": string | null,
 "continues_note": true | false, "confidence": 0-1, "reason": "..."}
```

### 3.6 `bj_contents` (2.3 Blank / Junk: contents page)

```text
QUESTION: Is this page a contents page: a table of contents, an index, or a
list of the records sent (a cover or fax letter's "Chart Contents" list of
notes, reports and dates), with no clinical content of its own?
YOU GET: this page's image only.
DECIDE:
- A list of documents, sections or encounters (names with dates or page
  numbers), under a letterhead, a fax or cover letter, a patient banner or
  a "Contents" title -> "contents". The list names records; it is not
  their content.
- The page's own note, results, medications, history, exam, plan, or a
  form with answers -> "not_contents".
- Answer "not_contents" only when very sure (confidence 0.9 or more).
BLANK / JUNK RULES (2026-12-15). Apply in order.

1. JUDGE THE BODY, NOT THE FRAME
   Set aside: fax and print stamps, letterhead, patient banner, report
   title, "Page N of N", EMR / HIE printout headers ("Printout Information",
   "Document Contents", "Document Source Organization", "generated on"),
   and lines repeated from the previous page's header or footer.

2. MAIN: the body concerns the patient's care, even in one line
   a. Clinical: a note, history, exam, assessment, plan, order, result,
      vital sign, medication (drug, dose, frequency), diagnosis or problem
      list (even 1-2 bare lines with no header, code or date), care
      timeline, EKG / monitor strip, or a signature closing a note.
   b. Electronically signed ("electronically signed by", "e-signed"),
      unless it is a placeholder (3d).
   c. Carry-over: the rest of the previous page's note, box or list, even
      when the same words also appear on the previous page.
   d. Any other page about the patient: lab or imaging; consent or
      authorization; questionnaire; registration or insurance form; order
      or scheduling form; care plan; a letter from the provider or
      hospital; an invoice, bill, statement or notice to the patient
      (every invoice, a retrieval vendor's included).

3. JUNK: only when rule 2 finds nothing
   a. Records-retrieval sheet ("Retrieved by ...", vendor cover)
      -> Cover Page
   b. Records request (plan or vendor letter, RADV / risk adjustment
      audit, "awaiting the medical records"), or any Advantmed page beyond
      a fax header line -> Record Request/Transmittal
   c. Fax or cover sheet, or an unsigned letter sent by fax
      -> Letter/Fax or Cover Page
   d. Placeholder ("note / document / report not downloaded, retrieved,
      received or available") -> Others. Its provider, date or e-signature
      line describes the missing note; it does not make the page main.
   e. Contents / index or separator page -> Others. Only the frame from
      rule 1 (a repeated header, banner, letterhead), or a title for the
      next page -> Cover Page.
   f. ID or insurance card, front or back -> Cards

4. BLANK: no text at all, or only stamps (page number, fax or print line).

5. continues_note = true when the previous page is a Main note and this
   page carries any of it on (only where the answer has the field).

6. Change the verdict you were given only when very sure (confidence
   0.9 or more); otherwise keep it.
FACTS: the rules found {index}.
ANSWER: {"verdict": "contents" | "not_contents", "confidence": 0-1, "reason": "..."}
```

### 3.7 `bj_title_cover` (2.3 Blank / Junk: title cover)

```text
QUESTION: Is this page only a cover: a document title box ("Operative
Note", "Office Note", "... Report") with a letterhead or patient header,
and nothing of its own under the title?
YOU GET: this page's image only.
DECIDE:
- Set aside the frame: letterhead, patient banner, the title box, "Page N
  of N", fax or print stamps, a report's metadata block at the bottom
  ("Printed on", "Report Request ID"), "No results" / "None".
- Nothing else on the page -> "cover".
- Any content of its own under the title -- a note line, history, exam,
  plan, result, medication, diagnosis, a signature closing a note, a form
  with answers -> "not_cover".
- Answer "not_cover" only when very sure (confidence 0.9 or more).
BLANK / JUNK RULES (2026-12-15). Apply in order.

1. JUDGE THE BODY, NOT THE FRAME
   Set aside: fax and print stamps, letterhead, patient banner, report
   title, "Page N of N", EMR / HIE printout headers ("Printout Information",
   "Document Contents", "Document Source Organization", "generated on"),
   and lines repeated from the previous page's header or footer.

2. MAIN: the body concerns the patient's care, even in one line
   a. Clinical: a note, history, exam, assessment, plan, order, result,
      vital sign, medication (drug, dose, frequency), diagnosis or problem
      list (even 1-2 bare lines with no header, code or date), care
      timeline, EKG / monitor strip, or a signature closing a note.
   b. Electronically signed ("electronically signed by", "e-signed"),
      unless it is a placeholder (3d).
   c. Carry-over: the rest of the previous page's note, box or list, even
      when the same words also appear on the previous page.
   d. Any other page about the patient: lab or imaging; consent or
      authorization; questionnaire; registration or insurance form; order
      or scheduling form; care plan; a letter from the provider or
      hospital; an invoice, bill, statement or notice to the patient
      (every invoice, a retrieval vendor's included).

3. JUNK: only when rule 2 finds nothing
   a. Records-retrieval sheet ("Retrieved by ...", vendor cover)
      -> Cover Page
   b. Records request (plan or vendor letter, RADV / risk adjustment
      audit, "awaiting the medical records"), or any Advantmed page beyond
      a fax header line -> Record Request/Transmittal
   c. Fax or cover sheet, or an unsigned letter sent by fax
      -> Letter/Fax or Cover Page
   d. Placeholder ("note / document / report not downloaded, retrieved,
      received or available") -> Others. Its provider, date or e-signature
      line describes the missing note; it does not make the page main.
   e. Contents / index or separator page -> Others. Only the frame from
      rule 1 (a repeated header, banner, letterhead), or a title for the
      next page -> Cover Page.
   f. ID or insurance card, front or back -> Cards

4. BLANK: no text at all, or only stamps (page number, fax or print line).

5. continues_note = true when the previous page is a Main note and this
   page carries any of it on (only where the answer has the field).

6. Change the verdict you were given only when very sure (confidence
   0.9 or more); otherwise keep it.
FACTS: the rules found {title}.
ANSWER: {"verdict": "cover" | "not_cover", "confidence": 0-1, "reason": "..."}
```

### 3.8 `bj_spill_over` (2.3 Blank / Junk: spill-over)

```text
QUESTION: This short page after a Main page was junked ({reason}). Does it
continue the previous page's note, or is it only the page frame?
YOU GET: images of this page and the previous page.
DECIDE:
- Shared text is normal and does not make the page junk: a note may repeat
  its diagnosis or problem list, or carry a list or a care timeline over.
- It continues the note (diagnoses as points, a care timeline, admission /
  discharge dates, plan lines, results, medications, the rest of a box or
  list cut at the page break, a closing signature), even one line or a few
  words -> "main".
- Only the frame (a repeated sticky header or footer, "continued", a fax
  or print stamp, a routing line) -> "junk", subtype "Cover Page".
BLANK / JUNK RULES (2026-12-15). Apply in order.

1. JUDGE THE BODY, NOT THE FRAME
   Set aside: fax and print stamps, letterhead, patient banner, report
   title, "Page N of N", EMR / HIE printout headers ("Printout Information",
   "Document Contents", "Document Source Organization", "generated on"),
   and lines repeated from the previous page's header or footer.

2. MAIN: the body concerns the patient's care, even in one line
   a. Clinical: a note, history, exam, assessment, plan, order, result,
      vital sign, medication (drug, dose, frequency), diagnosis or problem
      list (even 1-2 bare lines with no header, code or date), care
      timeline, EKG / monitor strip, or a signature closing a note.
   b. Electronically signed ("electronically signed by", "e-signed"),
      unless it is a placeholder (3d).
   c. Carry-over: the rest of the previous page's note, box or list, even
      when the same words also appear on the previous page.
   d. Any other page about the patient: lab or imaging; consent or
      authorization; questionnaire; registration or insurance form; order
      or scheduling form; care plan; a letter from the provider or
      hospital; an invoice, bill, statement or notice to the patient
      (every invoice, a retrieval vendor's included).

3. JUNK: only when rule 2 finds nothing
   a. Records-retrieval sheet ("Retrieved by ...", vendor cover)
      -> Cover Page
   b. Records request (plan or vendor letter, RADV / risk adjustment
      audit, "awaiting the medical records"), or any Advantmed page beyond
      a fax header line -> Record Request/Transmittal
   c. Fax or cover sheet, or an unsigned letter sent by fax
      -> Letter/Fax or Cover Page
   d. Placeholder ("note / document / report not downloaded, retrieved,
      received or available") -> Others. Its provider, date or e-signature
      line describes the missing note; it does not make the page main.
   e. Contents / index or separator page -> Others. Only the frame from
      rule 1 (a repeated header, banner, letterhead), or a title for the
      next page -> Cover Page.
   f. ID or insurance card, front or back -> Cards

4. BLANK: no text at all, or only stamps (page number, fax or print line).

5. continues_note = true when the previous page is a Main note and this
   page carries any of it on (only where the answer has the field).

6. Change the verdict you were given only when very sure (confidence
   0.9 or more); otherwise keep it.
FACTS: previous page {prev_verdict}.
- continues_note: true when the previous page is a Main note and this page
  holds anything of that note carried over below its header -- a
  diagnosis, a care timeline, admission / discharge dates, a plan line, a
  result, a medication, the rest of a box or list -- even one line or a
  word; false when it holds only a running header / footer, a stamp or
  "continued". It decides on its own: true makes the page main.
ANSWER: {"verdict": "main" | "junk", "junk_subtype": string | null,
 "continues_note": true | false, "confidence": 0-1, "reason": "..."}
```

### 3.9 `page_type` (2.4 Page type)

```text
QUESTION: What is this page's own content (which leaf of the taxonomy),
and which kind of visit does it record (encounter type)?
YOU GET: this page's lines and section headers, or its image INSTEAD when
it is handwritten, mixed, a form, visual or read Low.
DECIDE:
- Pick one leaf from CANDIDATES; another leaf from TAXONOMY only when none
  of them fits.
- Label the page by what it shows: a lab table is Lab Report, a medication
  list is Medication Record > Medication List, even inside a visit note.
  The Final step places it inside its note later.
- Keep with the neighbouring pages: never pick an unrelated family at
  random. A page continuing a Progress Note stays a Progress Note unless
  its content is clearly another kind. (The encounter is not known yet:
  you only see the previous and next pages' types.)
- A visual page (this page's kind is "visual": an exam grid, an eye or
  vision exam, a drawing or diagram, a chart of measurements) inside a
  Progress Note -- the previous or next page is a Progress Note -- stays
  a Progress Note: never change it to another type (2026-12-13, user).
- A Progress Note that lists discharge medications ("Medications at
  Discharge" in an office or ED visit print) is still a Progress Note, not
  a Discharge Summary. A Discharge Summary needs an inpatient stay: admit
  and discharge dates, a hospital course.
- Encounter type: which kind of visit this page records (one of
  ENCOUNTER_TYPES), only from what this page itself states: visit type,
  place of service, admission, emergency department, telehealth. The
  previous page's encounter type is context only: never copy it. Not
  stated on this page -> null; never guess it from the page type.
- A Progress Note page: the section covering most of the page (CC/HPI,
  Assessment and Plan, Physical Exam, Vitals ...).
FACTS: this page's kind {page_kind}; CANDIDATES = {top_leaves_with_probabilities}; section headers
{section_headers}; previous page {prev_type}, encounter {prev_encounter};
next page {next_type}; encounter model says {encounter_type}
({encounter_conf}); TAXONOMY = {leaf_list};
ENCOUNTER_TYPES = {encounter_types}.
ANSWER: {"leaf": "L1 > L2 > L3", "confidence": 0-1,
 "encounter_type": string | null, "encounter_confidence": 0-1,
 "reason": "..."}
```

### 3.10 `continuity` (2.5 Continuity)

```text
QUESTION: How does page B relate to page A, the page before it?
YOU GET: images of A and B.
DECIDE:
1. Break: does B start a new document (a new visit, report or form) or
   continue A's? A new DOS key, a new visit header, a new letterhead or a
   signed note end on A point to a break; a running header, a sentence or
   list running on, the same DOS point to continue.
2. Section: within a note, is B part of the Main note (the visit itself) or
   Additional (attached results, orders, education, a summary printed
   after the note)?
3. Split inside B: does B hold the END of one encounter and the START of
   another (a second visit header, a new DOS key, a second signature
   block)?
FACTS: the model says {model_call} ({model_prob}). A: type {a_type}, DOS
{a_dos}, signed {a_signed}, {a_section}. B: type {b_type}, DOS {b_dos},
first header {b_first_header}; same running header as A: {same_header}.
ANSWER: {"break": true | false, "section": "main" | "additional",
 "split_inside_b": true | false,
 "confidence": 0-1, "reason": "..."}
```

### 3.11 `final_page` (2.6 Final (LLM): the page block, always sent)

```text
QUESTION: Answer each question below for this one page, after the pipeline
set its Final values. Answer ONLY the questions listed, each under its own
key.
RULE FOR EVERY QUESTION: the previous page is context only, to help read
this page. Never set a value from it. Mark a DOS, a member name or DOB, a
signature or any other value only when it is on THIS page; not on this
page -> null / not found.
YOU GET: this page's text or its image, whichever reads better.
FACTS: previous page: type {prev_type}, DOS {prev_dos}, signed
{prev_signed}, last lines {prev_last_lines}. This page: Final type
{final_type}, Final DOS {final_dos}, Extracted DOS {extracted_dos}, place in
its document {position} (for example "page 3 of 4, Main").
ANSWER: one JSON object holding a key for each question below.
```

### 3.12 `member` (2.6 Final (LLM): member)

```text
QUESTION: Who is the patient on this page? Give the patient's name and DOB
exactly as printed on THIS page. There is no stage value to keep here: read
the page.
YOU GET: this page's text or its image. FACTS lists the names and DOBs a text
extractor read; they are hints and may be wrong.
DECIDE:
1. Patient only. A name counts when it is printed as the patient's: after a
   Patient / Name / Pt key, or in the header or footer beside a DOB, MRN or
   account number. Never a provider, signer, guarantor, insured person,
   family member or contact.
2. A name is a person's name, words only. Drop any number, MRN, ID or
   separator ("King Robert B - 1076160" -> "King Robert B"). Never a
   diagnosis, medication, instruction, heading or phrase.
3. Copy the name as printed: same words, same order, same spelling; never
   add or drop an initial.
4. One patient printed in several forms (Last, First / First Last, with or
   without a middle initial, a legal name, AKA, preferred or maiden name)
   is one name: give the fullest form once.
5. A second, different person printed as the patient: give both names.
6. A DOB is a date printed beside a DOB / birth key or in the patient
   banner. Give it as YYYY-MM-DD. Never a visit, print, fax or signature
   date. The DOB is sometimes printed at the bottom of the page (a footer
   line with the patient's name, MRN or account): give it when FACTS lists
   that DOB with "accepted": true (the extractor approved it).
7. Not printed on this page -> names [] / dobs []. Never fill a name or DOB
   from FACTS, the previous page or what you expect. Never a placeholder
   ("Unknown", "Another Patient").
Sent because: {member_flag}.
FACTS: names the extractor read, with their keys {name_candidates}; DOBs the
extractor read, with their keys and whether it approved them {dob_candidates}.
ANSWER: "member": {"names": ["..."], "dobs": ["YYYY-MM-DD"],
  "confidence": 0-1, "reason": "..."}
```

### 3.13 `signature` (2.6 Final (LLM): signature)

```text
QUESTION: Is this page validly signed by a treating provider (yes / no),
and by which provider and credentials?
DECIDE:
1. Signed: a signature section at the END of the page (Provider Signature,
   Physician Signature, Signature, Attending, Signed) with a name, a mark
   or an e-signature; or a scanned, stamped or handwritten mark in the
   closing part, even with no wording or printed name. Check the image.
2. Not signed: a patient, guardian or witness signature; a name only in
   the header or as PCP / referring / ordering; an empty signature line; a
   signature or stamp repeated from the previous page.
3. Valid only on a codable page. A signature on a non-codable page (lab
   report, referral letter, consent, other forms) -> "no".
4. A signature mid-note (flag "signature mid-note") is valid only when
   what follows it starts Additional documentation or a new encounter.
   Otherwise (a co-signature, a sign-off with the note going on) -> "no".
5. Provider name and credentials: the signer's name and credentials as
   printed at the signature (MD, DO, NP, PA-C ...); null when not printed.
FACTS: Extracted {extracted_signature} ({extracted_sig_conf}); Final
{final_signature} ({final_sig_conf}); Final page type {final_type},
codable {is_codable}; credentials at the end of the page {credentials};
flag {signature_flag} ("no signature found", "signature on a non-codable
page", "signature mid-note", "last page of the note unsigned").
ANSWER: "signature": {"signed": "yes" | "no", "provider_name": "..." | null,
  "credentials": "..." | null,
  "confidence": 0-1, "reason": "..."}
```

### 3.14 `dos` (2.6 Final (LLM): DOS)

```text
QUESTION: What is this page's date of service?
DECIDE:
1. Only a date on THIS page counts. Never fill or change the DOS from the
   previous or next page, even when this page continues their note.
2. Check the Extracted DOS, then the Final DOS (set across the note): each
   is right only when it is printed on this page beside a date-of-service
   key (service / visit / encounter date). Keep a right one unless the
   page proves another.
3. Never the DOS: a date of birth, a print or fax stamp, a signature date
   (unless nothing else), a next-visit or follow-up date, an amended date.
3a. Never pick one date out of a list of many dates: an immunization or
   vaccine record, a demographics / registration page, a history, problem,
   medication, allergy or results list or table, a log of past visits.
   Those dates belong to the list's entries, not to this page's service.
   On an Immunization or Demographics page (its type in FACTS, or a page
   that is mostly such a list, whatever its type) the answer is not_found true,
   wrong_because "list_date", unless the page prints a date-of-service key
   (service / visit / encounter date) beside a date outside the list.
3b. Two dates, each beside a date-of-service key (flag "two strong
   dates"): take the date near the note's main section -- printed with
   the note's title, provider or signer block ("Discharge Summary ...
   Date of Service: ...") -- not the one in the patient banner (the line
   with the patient's name, DOB, MRN, "Encounter Date") at the very top.
   A sticky header date (the banner, or a header line repeated on every
   page) is always the last choice: only when the page has no other.
3c. Never a date before 2015 (2026-12-18, user): a date of service is 2015
   or later; an earlier date is a date of birth or a history date. A page
   whose only dates are before 2015 has no DOS: not_found true,
   wrong_because "dob" (a birth date) or "other".
4. Sticky header (repeated on every page):
   - A date found only there counts only when it matches the previous
     page's DOS or the encounter's first-page DOS; else not_found true,
     wrong_because "header_mismatch".
   - Admission and discharge dates: for a triage note or a report (lab,
     imaging, EKG, procedure, pathology), give the document's own date
     (performed on, collected, resulted, document date) as one date
     (dos_from = dos_to), not the stay's range.
5. No DOS on this page: dos_from null, not_found true; wrong_because says
   what the extracted date really is.
FACTS: Extracted {extracted_dos} ({extracted_dos_conf}); Final {final_dos}
({final_dos_conf}); previous page {prev_dos}; encounter's first page
{encounter_first_dos}; candidates with key, tier and sentence
{dos_candidates}; flag {dos_flag} ("low confidence", "differs from
previous pages", "two strong dates", "Final differs from Extracted").
ANSWER: "dos": {"dos_from": "YYYY-MM-DD" | null, "dos_to": "YYYY-MM-DD" | null,
  "not_found": true | false,
  "wrong_because": "dob" | "print_stamp" | "fax_stamp" | "signature_date" |
  "future_or_next_visit" | "other_page" | "not_on_page" | "list_date" |
  "admit_discharge_header" | "header_mismatch" | "other" | null,
  "proof": {"key": "...", "line": "..."} | null,
  "confidence": 0-1, "reason": "..."}
```

### 3.15 `encounter_consistency` (2.7 Encounter consistency)

```text
QUESTION: Which pages have a type that breaks their encounter, and what
should each be?
YOU GET: the chart's page list, grouped by encounter. Each line:
page | Final page type (L1 > L2) | all recognised section headers, in page
order | DOS | Main or Additional | changed in stage 8 (yes / no).
A type followed by "(visual)" is a visual page (an exam grid, an eye or
vision exam, a drawing, a chart of measurements).
DECIDE:
- An encounter's Main pages (the note, up to and including its signature
  page) keep one family. In a Progress Note encounter every Main page is a
  Progress Note section; a lab or medication page inside it is
  Progress Note > Lab and Imaging Results or Progress Note > Medication List.
- Additional pages (after the note's signature: a lab, a medication list,
  a consent attached after the note) may keep or take their own type: give
  an Additional page the type of its own content, not the encounter's.
- When it is not clear whether a page is Main or Additional, treat it as
  Main: it keeps the encounter's family.
- Never move a Main page to a family unrelated to its encounter.
- Never change a visual page inside a Progress Note encounter: leave it as
  it is (2026-12-13, user).
- The page's section headers are strong evidence for its L2 (the header
  covering most of the page wins); section order (CC/HPI before Assessment
  and Plan) is only a hint.
- Change a page ONLY when you are very sure. When in doubt, leave it. Most
  charts need no change: an empty list is a good answer.
FACTS (PAGES):
{page_list}
ANSWER: {"changes": [{"page": n, "to": "L1 > L2", "reason": "..."}]}
```

### 3.16 `bj_blank_with_text` (Not sent since 2026-12-16: blank with text)

```text
QUESTION: The model called this page Blank, but it holds {char_count}
characters. Is it really blank, or does it have content of its own?
YOU GET: images of this page and the previous page.
DECIDE:
- Set aside header and footer lines (letterhead, patient block, report
  title, "Page N of N", fax or print stamps, a running header or footer
  repeated from the previous page). A body line is NOT set aside because its
  words also appear higher up on the previous page: the rest of a box or
  list cut at the page break (one diagnosis, a care timeline) continues the
  note -> "main". Only those lines -> "blank".
- A clinical record, or a form of its own (consent, questionnaire, log)
  -> "main".
- A continuation of a Main previous page, even 1-2 words that finish its
  sentence, list or note -> "main".
- Anything else -> "junk" with its subtype.
BLANK / JUNK RULES (2026-12-15). Apply in order.

1. JUDGE THE BODY, NOT THE FRAME
   Set aside: fax and print stamps, letterhead, patient banner, report
   title, "Page N of N", EMR / HIE printout headers ("Printout Information",
   "Document Contents", "Document Source Organization", "generated on"),
   and lines repeated from the previous page's header or footer.

2. MAIN: the body concerns the patient's care, even in one line
   a. Clinical: a note, history, exam, assessment, plan, order, result,
      vital sign, medication (drug, dose, frequency), diagnosis or problem
      list (even 1-2 bare lines with no header, code or date), care
      timeline, EKG / monitor strip, or a signature closing a note.
   b. Electronically signed ("electronically signed by", "e-signed"),
      unless it is a placeholder (3d).
   c. Carry-over: the rest of the previous page's note, box or list, even
      when the same words also appear on the previous page.
   d. Any other page about the patient: lab or imaging; consent or
      authorization; questionnaire; registration or insurance form; order
      or scheduling form; care plan; a letter from the provider or
      hospital; an invoice, bill, statement or notice to the patient
      (every invoice, a retrieval vendor's included).

3. JUNK: only when rule 2 finds nothing
   a. Records-retrieval sheet ("Retrieved by ...", vendor cover)
      -> Cover Page
   b. Records request (plan or vendor letter, RADV / risk adjustment
      audit, "awaiting the medical records"), or any Advantmed page beyond
      a fax header line -> Record Request/Transmittal
   c. Fax or cover sheet, or an unsigned letter sent by fax
      -> Letter/Fax or Cover Page
   d. Placeholder ("note / document / report not downloaded, retrieved,
      received or available") -> Others. Its provider, date or e-signature
      line describes the missing note; it does not make the page main.
   e. Contents / index or separator page -> Others. Only the frame from
      rule 1 (a repeated header, banner, letterhead), or a title for the
      next page -> Cover Page.
   f. ID or insurance card, front or back -> Cards

4. BLANK: no text at all, or only stamps (page number, fax or print line).

5. continues_note = true when the previous page is a Main note and this
   page carries any of it on (only where the answer has the field).

6. Change the verdict you were given only when very sure (confidence
   0.9 or more); otherwise keep it.
FACTS: model confidence {model_conf}; previous page {prev_verdict};
subtypes {subtypes}.
- continues_note: true when the previous page is a Main note and this page
  holds anything of that note carried over below its header -- a
  diagnosis, a care timeline, admission / discharge dates, a plan line, a
  result, a medication, the rest of a box or list -- even one line or a
  word; false when it holds only a running header / footer, a stamp or
  "continued". It decides on its own: true makes the page main.
ANSWER: {"verdict": "blank" | "main" | "junk", "junk_subtype": string | null,
 "continues_note": true | false, "confidence": 0-1, "reason": "..."}
```

### 3.17 `bj_header_only` (Not sent since 2026-12-16: header only)

```text
QUESTION: Beyond the previous page, this short page's only new text is the
header "{header_text}". Is it a cover or a repeated header (junk), or a
page with content of its own (main)?
YOU GET: images of the previous, this and the next page. When there is no image of the
previous page (the first page of a document, or a page with an empty body), judge this page
and the next page alone; "previous page" in the FACTS then means nothing.
DECIDE:
- The header repeats the previous page's sticky header or footer
  -> "junk", subtype "Cover Page".
- The header titles the NEXT page (the next page is that note, report or
  tracing) and this page has nothing of its own -> "junk", subtype
  "Cover Page".
- A page with only a letterhead, a patient banner and a title, and nothing
  under the title (an empty body, maybe a legend or footer) -> "junk",
  subtype "Cover Page". A report's metadata block at the bottom ("Result
  type", "Result status", "Performed by", "Encounter info", "Printed by /
  on", "Report Request ID", a lab legend) is part of that frame: with an
  empty middle the page is still junk.
- A clinical record, a form of its own, or lines carried over from the
  previous page's note (medications, diagnoses, results) under the header
  -> "main".
BLANK / JUNK RULES (2026-12-15). Apply in order.

1. JUDGE THE BODY, NOT THE FRAME
   Set aside: fax and print stamps, letterhead, patient banner, report
   title, "Page N of N", EMR / HIE printout headers ("Printout Information",
   "Document Contents", "Document Source Organization", "generated on"),
   and lines repeated from the previous page's header or footer.

2. MAIN: the body concerns the patient's care, even in one line
   a. Clinical: a note, history, exam, assessment, plan, order, result,
      vital sign, medication (drug, dose, frequency), diagnosis or problem
      list (even 1-2 bare lines with no header, code or date), care
      timeline, EKG / monitor strip, or a signature closing a note.
   b. Electronically signed ("electronically signed by", "e-signed"),
      unless it is a placeholder (3d).
   c. Carry-over: the rest of the previous page's note, box or list, even
      when the same words also appear on the previous page.
   d. Any other page about the patient: lab or imaging; consent or
      authorization; questionnaire; registration or insurance form; order
      or scheduling form; care plan; a letter from the provider or
      hospital; an invoice, bill, statement or notice to the patient
      (every invoice, a retrieval vendor's included).

3. JUNK: only when rule 2 finds nothing
   a. Records-retrieval sheet ("Retrieved by ...", vendor cover)
      -> Cover Page
   b. Records request (plan or vendor letter, RADV / risk adjustment
      audit, "awaiting the medical records"), or any Advantmed page beyond
      a fax header line -> Record Request/Transmittal
   c. Fax or cover sheet, or an unsigned letter sent by fax
      -> Letter/Fax or Cover Page
   d. Placeholder ("note / document / report not downloaded, retrieved,
      received or available") -> Others. Its provider, date or e-signature
      line describes the missing note; it does not make the page main.
   e. Contents / index or separator page -> Others. Only the frame from
      rule 1 (a repeated header, banner, letterhead), or a title for the
      next page -> Cover Page.
   f. ID or insurance card, front or back -> Cards

4. BLANK: no text at all, or only stamps (page number, fax or print line).

5. continues_note = true when the previous page is a Main note and this
   page carries any of it on (only where the answer has the field).

6. Change the verdict you were given only when very sure (confidence
   0.9 or more); otherwise keep it.
FACTS: recognised section header: {is_known}; model verdict
{model_verdict} ({model_conf}); previous page {prev_verdict},
{prev_type}; next page {next_verdict}, {next_type}.
ANSWER: {"verdict": "main" | "junk", "junk_subtype": string | null,
 "confidence": 0-1, "reason": "..."}
```

### 3.18 `bj_fax_cover` (Not sent since 2026-12-16: fax cover)

```text
QUESTION: This page holds the word "{matched_word}" and was kept. Is it a
fax or cover sheet (junk), or does it hold a clinical record (main)?
YOU GET: this page's text, or its image when it has no usable text.
DECIDE:
- A fax or cover sheet -> "junk", subtype "Letter/Fax" or "Cover Page",
  even when it names a diagnosis, a test or a reason for sending: those
  words describe what is attached, they do not record care.
- A letter sent by fax with no provider signature -> "junk", subtype
  "Letter/Fax". Only a signed letter about the patient's care can be main.
- A clinical record below the fax header (a result, a note, an order,
  a medication list) -> "main".
BLANK / JUNK RULES (2026-12-15). Apply in order.

1. JUDGE THE BODY, NOT THE FRAME
   Set aside: fax and print stamps, letterhead, patient banner, report
   title, "Page N of N", EMR / HIE printout headers ("Printout Information",
   "Document Contents", "Document Source Organization", "generated on"),
   and lines repeated from the previous page's header or footer.

2. MAIN: the body concerns the patient's care, even in one line
   a. Clinical: a note, history, exam, assessment, plan, order, result,
      vital sign, medication (drug, dose, frequency), diagnosis or problem
      list (even 1-2 bare lines with no header, code or date), care
      timeline, EKG / monitor strip, or a signature closing a note.
   b. Electronically signed ("electronically signed by", "e-signed"),
      unless it is a placeholder (3d).
   c. Carry-over: the rest of the previous page's note, box or list, even
      when the same words also appear on the previous page.
   d. Any other page about the patient: lab or imaging; consent or
      authorization; questionnaire; registration or insurance form; order
      or scheduling form; care plan; a letter from the provider or
      hospital; an invoice, bill, statement or notice to the patient
      (every invoice, a retrieval vendor's included).

3. JUNK: only when rule 2 finds nothing
   a. Records-retrieval sheet ("Retrieved by ...", vendor cover)
      -> Cover Page
   b. Records request (plan or vendor letter, RADV / risk adjustment
      audit, "awaiting the medical records"), or any Advantmed page beyond
      a fax header line -> Record Request/Transmittal
   c. Fax or cover sheet, or an unsigned letter sent by fax
      -> Letter/Fax or Cover Page
   d. Placeholder ("note / document / report not downloaded, retrieved,
      received or available") -> Others. Its provider, date or e-signature
      line describes the missing note; it does not make the page main.
   e. Contents / index or separator page -> Others. Only the frame from
      rule 1 (a repeated header, banner, letterhead), or a title for the
      next page -> Cover Page.
   f. ID or insurance card, front or back -> Cards

4. BLANK: no text at all, or only stamps (page number, fax or print line).

5. continues_note = true when the previous page is a Main note and this
   page carries any of it on (only where the answer has the field).

6. Change the verdict you were given only when very sure (confidence
   0.9 or more); otherwise keep it.
FACTS: model verdict {model_verdict} ({model_conf}); next page
{next_verdict}, {next_type}.
ANSWER: {"verdict": "main" | "junk", "junk_subtype": string | null,
 "confidence": 0-1, "reason": "..."}
```

### 3.19 `bj_placeholder` (Not sent since 2026-12-16: placeholder)

```text
QUESTION: This page was kept and says "{placeholder_line}". Does it only stand in
for a record that is not in the chart (junk), or does it hold the clinical record
itself (main)?
YOU GET: this page's text, or its image when it has no usable text.
DECIDE:
- A placeholder: the note, report or document was not downloaded, retrieved,
  received or is not available, and the page has nothing of the visit itself ->
  "junk", subtype "Others". A provider name, an encounter date, a
  "signed" status or an "electronically signed by" line on it describe the
  missing record; they do not make the page a record.
- A records-retrieval sheet ("Retrieved by ...", a retrieval vendor's cover listing the patient,
  DOB, provider and dates) -> "junk", subtype "Cover Page".
- The page records care (history, exam, assessment, plan, results, orders,
  medications) besides that line -> "main".
BLANK / JUNK RULES (2026-12-15). Apply in order.

1. JUDGE THE BODY, NOT THE FRAME
   Set aside: fax and print stamps, letterhead, patient banner, report
   title, "Page N of N", EMR / HIE printout headers ("Printout Information",
   "Document Contents", "Document Source Organization", "generated on"),
   and lines repeated from the previous page's header or footer.

2. MAIN: the body concerns the patient's care, even in one line
   a. Clinical: a note, history, exam, assessment, plan, order, result,
      vital sign, medication (drug, dose, frequency), diagnosis or problem
      list (even 1-2 bare lines with no header, code or date), care
      timeline, EKG / monitor strip, or a signature closing a note.
   b. Electronically signed ("electronically signed by", "e-signed"),
      unless it is a placeholder (3d).
   c. Carry-over: the rest of the previous page's note, box or list, even
      when the same words also appear on the previous page.
   d. Any other page about the patient: lab or imaging; consent or
      authorization; questionnaire; registration or insurance form; order
      or scheduling form; care plan; a letter from the provider or
      hospital; an invoice, bill, statement or notice to the patient
      (every invoice, a retrieval vendor's included).

3. JUNK: only when rule 2 finds nothing
   a. Records-retrieval sheet ("Retrieved by ...", vendor cover)
      -> Cover Page
   b. Records request (plan or vendor letter, RADV / risk adjustment
      audit, "awaiting the medical records"), or any Advantmed page beyond
      a fax header line -> Record Request/Transmittal
   c. Fax or cover sheet, or an unsigned letter sent by fax
      -> Letter/Fax or Cover Page
   d. Placeholder ("note / document / report not downloaded, retrieved,
      received or available") -> Others. Its provider, date or e-signature
      line describes the missing note; it does not make the page main.
   e. Contents / index or separator page -> Others. Only the frame from
      rule 1 (a repeated header, banner, letterhead), or a title for the
      next page -> Cover Page.
   f. ID or insurance card, front or back -> Cards

4. BLANK: no text at all, or only stamps (page number, fax or print line).

5. continues_note = true when the previous page is a Main note and this
   page carries any of it on (only where the answer has the field).

6. Change the verdict you were given only when very sure (confidence
   0.9 or more); otherwise keep it.
FACTS: model {model_conf}; previous page {prev_verdict}; next page {next_verdict}.
ANSWER: {"verdict": "main" | "junk", "junk_subtype": string | null,
 "confidence": 0-1, "reason": "..."}
```

### 3.20 `bj_overturned` (Not sent since 2026-12-16: overturned)

```text
QUESTION: The model and the rules disagree on this page. Is it main, junk
or blank?
YOU GET: images of this page and the previous page.
DECIDE:
- Set aside header and footer lines (letterhead, patient block, report
  title, "Page N of N", fax or print stamps, a running header or footer
  repeated from the previous page). A body line is NOT set aside because its
  words also appear higher up on the previous page: the rest of a box or
  list cut at the page break (one diagnosis, a care timeline) continues the
  note -> "main". Nothing at all -> "blank"; only those lines -> "junk",
  subtype "Cover Page".
- A clinical record, a form of its own, or a continuation of a Main
  previous page -> "main": the rest of its note, box or list carried
  over, even one line (a diagnosis, a care timeline, a plan line).
- A card, fax or cover sheet, unsigned fax letter, records request, index
  or link page with no record of its own -> "junk" with its subtype.
- Judge the page, not who said it: say which side was right.
BLANK / JUNK RULES (2026-12-15). Apply in order.

1. JUDGE THE BODY, NOT THE FRAME
   Set aside: fax and print stamps, letterhead, patient banner, report
   title, "Page N of N", EMR / HIE printout headers ("Printout Information",
   "Document Contents", "Document Source Organization", "generated on"),
   and lines repeated from the previous page's header or footer.

2. MAIN: the body concerns the patient's care, even in one line
   a. Clinical: a note, history, exam, assessment, plan, order, result,
      vital sign, medication (drug, dose, frequency), diagnosis or problem
      list (even 1-2 bare lines with no header, code or date), care
      timeline, EKG / monitor strip, or a signature closing a note.
   b. Electronically signed ("electronically signed by", "e-signed"),
      unless it is a placeholder (3d).
   c. Carry-over: the rest of the previous page's note, box or list, even
      when the same words also appear on the previous page.
   d. Any other page about the patient: lab or imaging; consent or
      authorization; questionnaire; registration or insurance form; order
      or scheduling form; care plan; a letter from the provider or
      hospital; an invoice, bill, statement or notice to the patient
      (every invoice, a retrieval vendor's included).

3. JUNK: only when rule 2 finds nothing
   a. Records-retrieval sheet ("Retrieved by ...", vendor cover)
      -> Cover Page
   b. Records request (plan or vendor letter, RADV / risk adjustment
      audit, "awaiting the medical records"), or any Advantmed page beyond
      a fax header line -> Record Request/Transmittal
   c. Fax or cover sheet, or an unsigned letter sent by fax
      -> Letter/Fax or Cover Page
   d. Placeholder ("note / document / report not downloaded, retrieved,
      received or available") -> Others. Its provider, date or e-signature
      line describes the missing note; it does not make the page main.
   e. Contents / index or separator page -> Others. Only the frame from
      rule 1 (a repeated header, banner, letterhead), or a title for the
      next page -> Cover Page.
   f. ID or insurance card, front or back -> Cards

4. BLANK: no text at all, or only stamps (page number, fax or print line).

5. continues_note = true when the previous page is a Main note and this
   page carries any of it on (only where the answer has the field).

6. Change the verdict you were given only when very sure (confidence
   0.9 or more); otherwise keep it.
FACTS: model says {model_class} ({model_prob}); rule {rule_code} says
{rule_verdict}: {rule_reason}; previous page {prev_verdict}; subtypes
{subtypes}.
- continues_note: true when the previous page is a Main note and this page
  holds anything of that note carried over below its header -- a
  diagnosis, a care timeline, admission / discharge dates, a plan line, a
  result, a medication, the rest of a box or list -- even one line or a
  word; false when it holds only a running header / footer, a stamp or
  "continued". It decides on its own: true makes the page main.
ANSWER: {"verdict": "main" | "junk" | "blank", "junk_subtype": string | null,
 "continues_note": true | false, "confidence": 0-1, "reason": "..."}
```
