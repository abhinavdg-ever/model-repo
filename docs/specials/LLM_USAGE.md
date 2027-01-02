# LLM usage: every call, what triggers it, and its prompt

Last checked against the code on 2026-12-20. The prompts live in `core-pipeline/resources/canon/llm_scenarios.json`
(one per scenario) and `llm_packs/` (the shared rule packs); `llm_prompts.json` keeps only page type's, until the
page-type stage moves onto the scenarios (2026-12-20, user: "Please clean the llm_assist").

## 0. The decoupled design (2026-12-19, being built)

The user's design (`Desktop/f.md`, "LLM calls: critique and a decoupled design") replaces the calls below in stages:
one prompt = one scenario = one question about one field.

| Piece | Where |
|---|---|
| Scenario registry: 47 rows of the design's tables (44 Send), each with trigger, sends, input, cap, decision, system prompt, per-item user template, answer spec | `core-pipeline/resources/canon/llm_scenarios.json` (prompts copied verbatim from f.md; edit them here) |
| Rule packs CORE, FRAME, MAIN, JUNK_BLANK, UPRIGHT, TAXONOMY, PATIENT, SIGNER, DOS_RULES | `core-pipeline/resources/canon/llm_packs/*.txt`, expanded where a prompt names `<<NAME>>` |
| Prompt version: first 12 hex of SHA-256 of the expanded system prompt + user template; a call group's static system prompt (CORE once, packs once, each scenario's block) | `modules/llm_assist/scenarios.py` |
| Batched calls: items cut by text 5 / small image 4 / full image 2 / image pair 2; ITEMS / ASK / FACTS / IMAGE / TEXT / ANSWER wrapper; strict schema per batch; each item and scenario checked alone | `modules/llm_assist/batch.py` |
| Caps: one reason per page per metric; rotation, readability, blank / junk uncapped; page type, member, signature 60%, DOS 100% (2026-12-20); Always first; a page over 80% Spanish always goes | `modules/llm_assist/caps.py` |
| Answer cache (page as sent + prompt version + FACTS) | `common/llm_cache.py`, `staging/llm_cache.json` |
| Resolver: highest-priority scenario wins per field, disagreements flagged, failed calls kept apart | `modules/llm_assist/resolver.py` |

Value layers (user, 2026-12-19): rotation, readability, blank / junk, member, DOS and signature answers go to Final (LLM)
only; the page-type answer goes to Final too (continuity reads it); a field no LLM asked keeps Extracted = Final =
Final (LLM). Modules move onto the registry in this order: rotation, readability, blank / junk; signature, DOS, member;
page type last. Until a module moves, the sections below describe it.

**Moved so far:** member / signature / DOS in `llm_final` (stage 5, 2026-12-19: each page's reasons become
`mem.*` / `sig.*` / `dos.*` scenarios, one per page per metric, each metric's budget from `caps.py` -- member and
signature 60%, DOS 100% (2026-12-20), Always cases first -- and one batched call per group 5 / 6 / 7; new triggers M4 missed first
page, M6 handwritten page with no name / DOB, S2 handwritten closing page, D3 list page with a DOS, and from the extraction rows S5 weak / address-word credential, D4 date from a header /
footer band, D5 admit-discharge range on a report page, D8 two or more weak dates, D9 weak / keyless key or score under
0.30; S7 Skip; S3's
`note_ends_here` stored, no regrouping; the checks on each answer unchanged), the chart call in `llm_encounter`
(`chart.type_consistency`, group 8; a kept change also sets Final (LLM) codability), blank / junk (call group 3, the six live cases: `bj.card`, `bj.invoice`, `bj.visual_junked`, `bj.contents`,
`bj.short_header_end` for the S21 title box, `bj.short_junked` for a spill-over; which pages go and the guards on
the answer unchanged; Final (LLM) only), duplicates (call group 9: `dup.*` DU1-DU9, 2026-12-23 rewrite, the yes / no at 0.90+ in Final (LLM) only;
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
| `bj_short_kept` (B13, `bj.short_kept`) | Every short page the rules kept (2026-12-29): a cover / title for what follows -> Junk / Cover Page; information the next page lacks (encounter date, provider, results) -> Main | previous + this + next page |
| `bj_unreadable_junked` (B14, `bj.unreadable_junked`) | A junked page whose OCR engines agree on under 50% of words (2026-12-29): main if it holds clinical content (a lab table included) | this page |
| `bj_unsure` (B15, `bj.unsure`) | Any other page with blank / junk confidence under 50% (2026-12-29); may junk a kept long page only with 50 words or fewer | previous + this + next page |
| `bj_placeholder` (B16, `bj.placeholder`; Skip since 2026-12-31, user: never sent) | A kept page with a "note not downloaded / not retrieved" line (R4g did not fire: the model leaned keep), 2026-12-29 | this page |
| `bj_invoice` | Off since 2026-12-21 (user: "No double check please!"): a page typed Invoice is checked by the page type LLM only (flag T3) | -- |

  The prompts `bj_blank_with_text`, `bj_header_only`, `bj_fax_cover` and `bj_overturned` still exist (Part 3) but nothing sends them since 2026-12-16.
* **Answer:** `verdict` (main / junk / blank, or card_front / card_back / not_card, cover / not_cover, contents / not_contents), `junk_subtype`, `continues_note` (2026-12-30: never decides), `proof` (bj.visual_*: a quote of printed clinical text, needed for main), confidence, reason.
* **Guards (2026-12-30, user):** every case's FACTS carry the page's own lines and how many lines it shares with each neighbour (`stage.frame_split`); a frame-only page (no own line, or every own line under 3 words; not visual) is not sent and never made Main; every change of verdict or subtype needs the LLM's confidence ≥ 0.90; a Record Request/Transmittal page is never made Main (an `invoice` answer aside); a junked visual page is made Main only with `proof` found in its OCR text; `bj_invoice` takes only invoice / junk / main. A visual page the visual route kept with any text goes to the card check (`bj.card`). A page junked as Record Request/Transmittal with invoice signs and an amount asks `bj.invoice` (invoice / junk).
* **Use:** `blank_junk_classification.llm_*` and `staging/llm_answers.json`; Final (LLM) takes it. Later stages read it through `common.db.get_blank_junk_final`.
* **Separate, manual:** `python -m modules.blank_junk.llm_review <chart>` (`modules/blank_junk/llm_review.py`) sends pages marked `review_llm_bj` with the previous and next pages and writes `staging/blank_junk_llm_review.json` only; nothing in the database changes. Its prompt is built in that file, not in `llm_prompts.json`.

### 2.4 Page type (stage `llm_page_type`, before continuity), task `page_type`

* **Code:** `modules/llm_assist/page_type_stage.py`. **Switch:** `LLM_PAGE_TYPE`. **Budget:** none.
* **When:** flag T1 (page type confidence under 60%, `flags.T1.confidence_below`) or T2 (page type Others). Never a Blank / Junk page.
* **Sends:** the page's layout text and section headers, **or** its image instead when it is handwritten, mixed, a form, visual or read Low; the top leaves with probabilities, the taxonomy leaf list, the previous and next pages' types, the previous page's encounter type and the encounter model's.
* **Answer:** `leaf` (a taxonomy leaf), `encounter_type`, `encounter_confidence`, confidence, reason.
* **Use:** kept in `staging/llm_answers.json`. Since 2026-12-20 **Final** takes it (`imaging_final` stage, `apply_llm_page_types`: placed in its encounter, a one-type multi-page document keeps its type, `continuation_rule = llm_page_type`; Final's Progress Note / Consent keep rules still have the last word), and `llm_final` applies the same answer on `imaging_final_llm` (grey there). Continuity reads only the LLM's encounter type. The encounter check (`llm_encounter`) changes Final (LLM) only.

### 2.5 Continuity: no LLM (removed 2026-12-20)

The design's "Continuity uses no LLM": `modules/continuity/llm_check.py` and `LLM_CONTINUITY` are gone; the models
decide break, note end and split. In-page split pages are still flagged S1 for review and `llm_final`.

### 2.6 Final (LLM) (stage `llm_final`), tasks `final_page` + `member` / `signature` / `dos`

* **Code:** `modules/llm_assist/final_stage.py`. **Switches:** `LLM_MEMBER`, `LLM_PROVIDER`, `LLM_DOS`.
* **Budget:** at most 50% of the chart's pages (`final_check.max_pct`), least sure first; a page with a DOS question always goes, outside the limit.
* **Never sent:** duplicates, Blank / Junk pages, Sure No (unreadable) pages -- except a handwritten Sure No page (over 25% handwriting, or kind Handwritten / Visual / Uncertain), which still goes for member, DOS and signature only (2027-01-02, user).
* **One call per page** holding all its open questions, from the page's cart (`staging/llm_flags.csv`) plus the final checks:

| Question | Flags / checks that open it |
|---|---|
| `member` | M1: full name or DOB under 50%; M2: two or more people among the page's patient contenders (2026-12-27: a second name above 0.75 -- 0.80 from 2026-12-25 -- sends the page to confirm it, always, and the LLM gives every patient name, header and footer included; KV Extract's own pick of another person too; 2026-12-28: a name beside a print stamp ('... Printed at') and another person's name the model accepted above 0.75 too (`print_name_conflict`); it lowers the name's confidence (the lowest less 10 points); above 0.98 the name also shows in Extracted); M4 two or more DOBs among the contenders, always (2026-12-27; two DOBs left in the answer mean No). Every member prompt's FACTS start with MANIFEST (the manifest member's name and DOB, 2026-12-27, user): only to tell the member from another person and pick the manifest form among labelled names, never copied onto the page. M5 (2026-12-30, user): the member's name found only by the member text search and no key / value name, on a page that also prints a role that is not the patient's (Guarantor, Insured, Subscriber, Responsible party, Emergency contact, Next of kin, ... -- `member/stage.py` OTHER_PERSON_LABEL), always sent; the LLM gives the name's role, and any role other than patient (guarantor, insured, family, contact, other = a random mention) removes the member's name and its DOB. M9 (`mem.print_stamp`, 2026-12-31, user): a print stamp ('Printed at / by / on' with a date, `Print Date:`) in the page's first or last 5 lines and only one person among the contenders (M2 did not fire), always sent with the page image; the LLM reads every patient name, the print stamp's included. M3 off |
| `signature` | P1-P4 provider flags; signed on a Non-Codable page; signed mid-way through a Progress Note; a Progress Note's note end unsigned |
| `dos` | D1: DOS under 60%; D2: weak source / tier under 30%; D5: two or more dates under 50%; D6: differs from both neighbouring Progress Notes; D7: two dates each above 0.80; Final DOS differs from Extracted; S1 in-page split; D4 a DOS label but no date read and D12 a Progress Note with no DOS that prints a date (2026-12-29: `dos.no_date`; Spanish keys, a number glued to a date's front read off) |

* **Sends:** `final_page` (the page's Final type, position, Extracted and Final DOS, the previous page's type, DOS, signature and last 3 lines as context only) plus the open question blocks; the page text, or its image when handwritten, mixed, a form, visual or read Low.
* **Answers:** member `names`, `dobs`; signature `signed`, `provider_name`, `credentials`; dos `dos_from`, `dos_to`, `not_found`, `wrong_because`, `proof {key, line}`; each with confidence and reason.
* **Checks before use:** a DOS must be a candidate or printed on the page; a changed or keyless DOS needs proof (a date-of-service key on its line); a DOS before 2015 is refused (`dos_canon.json` `old_dates.floor_year`). Member match stays No unless both name and DOB match the member; two people mean No.
* **Use:** writes `imaging_final_llm` (`final_llm_*`), plus the waiting page type and blank / junk answers.

### 2.7 Encounter consistency (stage `llm_encounter`, last), task `encounter_consistency`

* **Code:** `modules/llm_assist/encounter_stage.py`. **Switch:** `LLM_PAGE_TYPE` (under `LLM_ENABLED`). **Budget:** one text call per chart, split at encounter boundaries over 300 pages (`encounter_check.max_pages`).
* **Sends:** no page text or images: every page in order, grouped by encounter (number, Final type L1 > L2, recognised section headers, DOS, Main / Additional, whether llm_final changed it). Duplicates and Blank / Junk pages left out.
* **Answer:** `changes`: only the pages whose type breaks their encounter (`page`, `to`, `reason`).
* **Use:** a change is kept only when the new type is a taxonomy leaf in the page's own family or its encounter's; written to `imaging_final_llm.page_type` / `page_subtype`; confidence unchanged.

## 3. The prompts

Not copied here any more: read them where they live. Each scenario's prompt is its `system` / `user` in
`core-pipeline/resources/canon/llm_scenarios.json`, expanded from the packs in `llm_packs/` (CORE, FRAME, ...); the
call group's system prompt is `scenarios.group_system_prompt(group)`. Page type's is `shared` + `tasks.page_type` in
`llm_prompts.json`.

**Invoice check in the page type LLM (flag T3, 2026-12-21, user).** A page typed Invoice (blank / junk's invoice step; only these, no other invoice question) goes to `llm_page_type` whatever its confidence, with an INVOICE CHECK fact. `Administrative > Billing & Invoices` keeps an Invoice page Invoice / Invoice Page; any other leaf replaces the type in Final and Final (LLM) (not placed in or held to its encounter); the answer's `junk` (Cover Page, Letter/Fax, Record Request/Transmittal, Instructions, Others) junks the page in Final and Final (LLM).

**Duplicates, call group 9 (2026-12-23, user: "Duplicates: logic and LLM calls"; [DUPLICATE_LOGIC.md](DUPLICATE_LOGIC.md)).** Rewritten: DU1 `dup.near_copy` (Case 4d), DU2 `dup.contained` (4a / 4b, a reprint with moved page breaks included), DU3 `dup.partial_copy` (4c), DU4 `dup.standalone_near` (Case 2 0.95-1.00, a short page at 100% after a duplicate, a handwritten / poorly read page with ink 0.90+ and text 0.80+), DU5 `dup.junk_repeat` (Case 3), DU6 `dup.loose_page` (4e), DU7 `dup.blocked` (a hard block that may be a misread, the same image hash with other text), DU8 `dup.group` (3+ standalone pages matching each other), DU9 `dup.within_encounter` (a page repeated inside its own note). Page images and scores only, never text; always sent, outside the budget. A code Yes is never sent (the old DU7 "verify every sure pair", the old DU8 reprint and DU9 visit group are gone). The answer at 0.90+ changes **Final (LLM) only** (`staging/llm_answers.json` stage `duplicates` → `imaging_final_llm`, `llm_detail.duplicate`); Final is the code's verdict alone.



**A visual page the rules are unsure of (B12 `bj.visual_unsure`, 2026-12-22, user).** A visual page that is kept or blank with a blank / junk confidence under 0.50 goes alone, as its image, to the blank / junk LLM (call group 3). A junked visual page already goes as B2, except an R2v page (Visual, no letter or digit in its text), whose Junk / Others stands unasked (2026-12-30, user).
