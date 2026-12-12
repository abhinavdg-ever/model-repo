# LLM assist logic

> **Retired in part, 2026-12-12 (user).** The one LLM stage (`llm_assist`), its run loop and its
> `LLM_BUDGET_PCT` budget (section 2.3) are gone: each stage asks its own LLM (rotation, readability,
> blank / junk, page type, continuity), and member / DOS / signature questions wait for `llm_final`.
> **Where answers go:** Extracted = the stage tables (no LLM answer; their old `llm_*` columns are no
> longer written, `schema/tools/drop_stage_llm_columns.sql` drops them); Final = `imaging_final`
> (no LLM answer); Final (LLM) = `imaging_final_llm` (llm_final and llm_encounter). Page sequencing
> and the chart member decision run last, on Final (LLM). The client's Final is Final (LLM).
> The prompts, answer checks and case codes below still hold. See `docs/FLOW.md` stages 12-20.


What the LLM assist stage ("LLM interventions") does, as the code works today (2026-12-11).
Read from `core-pipeline/modules/llm_assist/`, `common/llm_flags.py`, the stages that set flags, and
`resources/canon/llm_canon.json` / `llm_prompts.json`. History is in git; this page is only the
current logic. Where a code comment or docstring says something else, the code is followed and the
difference is noted.

---

## 1. What the stage is and where it sits

`llm_assist` is one stage (pipeline_stage seq 85), **after `dos_extract` and before `continuity`**.
It does not look at every page. Each earlier stage marks only its own unsure pages with a **flag code**
(B1, D1, M2 ...) and the numbers that tripped it. The flags go to `staging/llm_flags.csv`, one row per
flag, with no page text. This stage reads that file and makes **one call per page**. That call asks
every flagged question whose switch is on.

The model is the Azure OpenAI deployment in `AZURE_OPENAI_DEPLOYMENT`, asked for a JSON answer. What
the LLM says is never written straight into the pipeline's values. It goes into separate `llm_*`
columns as **Extracted (LLM assist)**. The stage's own values stay as they are. Continuity and
`imaging_final` then read the LLM-assist value where the LLM answered (section 6).

Rotation (R1) is the one exception. It is asked inside the `rotation` stage, on its own call, because
OCR needs the turn first (section 5.6).

---

## 2. Which pages go

### 2.1 The flags

| Code | Question | Set by (stage) | Condition | Threshold (canon `flags`) | On? |
|---|---|---|---|---|---|
| R1 | rotation | `rotation` | Tesseract OSD and OpenCV disagree on the turn **and** the reading check is weak | under 20 English words or under 40% English | on (`LLM_ROTATION`) |
| Q1 | readability | `ocr_final2` | match rate between engines 25% to under 50% (any gibberish rate); or a weak edge cut with gibberish over 30%. Never on rule R0. Outside the 25–50% band, a Sure No is never flagged | `match_min` 0.25, `match_max` 0.50, `weak_edge_gibberish_above` 0.30 | on |
| B1 | blank / junk | `blank_junk` | a **short** page that is **not Blank** and is debatable: the junk model disagrees with the verdict (p(junk) on the other side of 0.50), or p(junk) is 0.35–0.65, or the verdict's confidence is under 0.70 | `unsure_min` 0.35, `unsure_max` 0.65, `confidence_below` 0.70 | flag on; question **off by default** (see below) |
| B2 | blank / junk | `blank_junk` | any verdict under 0.90 | `enabled: false`, `confidence_below` 0.90 | **off** since 2026-12-10 |
| B3 | blank / junk | `blank_junk` | the card rule found a card but is not sure: the model disagrees with Junk / Cards, the verdict is under 0.70, or the model (p(keep) ≥ 99%) kept the page Main. Short or not. Not set when B1 is set | `enabled: true`, `confidence_below` 0.70 | flag on; question off by default |
| T1 | page type | `page_subtype` | page-type confidence under 0.60 | `confidence_below` 0.60 | on |
| T2 | page type | `page_subtype` | the classifier fell back to Others | none | on |
| D1 | DOS | `dos_extract` | a date was read but its confidence is under 0.40 | `confidence_below` 0.40 | on |
| D2 | DOS | `dos_extract` | the date comes only from a weak source (the signature date, or a key of tier weak / weak_last / keyless; edge, dictation and keyword_pass sources ended 2026-12-12) and its confidence is under 0.30 | `confidence_below` 0.30, `weak_sources`, `weak_tiers` | on |
| D3 | DOS | `dos_extract` | the date is before 2020 and was taken by the old-date rule | none (not in canon) | on |
| D4 | DOS | `dos_extract` | a DOS label is on the page but no date was read | none (not in canon) | on |
| D5 | DOS | `dos_extract` | 2+ different dates in the page kind's top key/value priority group, and the date's confidence is under 0.50 | `min_dates` 2, `confidence_below` 0.50 | on |
| D6 | DOS | `dos_extract` | a Progress Note page whose DOS differs from **both** neighbouring Progress Notes' DOS (blank / junk pages are nobody's neighbour). Not on a page where a new note starts | none | on |
| M1 | member | `member_verify` | a name or DOB was read but its confidence is under 0.40 | `confidence_below` 0.40 | on |
| M2 | member | `member_verify` | the extraction model's patient name (model score ≥ 0.90) and the name the manifest search found are two different people | `model_score_min` 0.90 | on |
| M3 | member | `member_verify` | 2+ names on the page agree only through an initial ("J Smith" / "Jane Smith") | none (not in canon) | on |
| P1 | provider | `kv_extract` | provider credentials in the last 35% of the page's text (not the header), but no signature read | `last_lines_share` 0.35 | on |
| P2 | provider | `kv_extract` | a signature key was read but no signer name follows it, or the "name" is under two words of 2+ letters | none (not in canon) | on |
| P3 | provider | `kv_extract` | a signature was found but its confidence is under 0.40 | `confidence_below` 0.40 | on |
| P4 | provider | `kv_extract` | the handwritten-signature detector found a signer at 0.80+ that no row used | `score_min` 0.80 | on |
| H1 | page type, DOS, member, provider | `llm_assist` itself | the page's **average confidence over all its metrics is above 80%**: every metric it has is asked as a check | 0.80, fixed in `stage.py` (`PAGE_HIGH_ABOVE`), not in canon | on |

**Blank / junk is off by default.** `BLANK_JUNK_LLM` defaults to `false` in `common/config.py`
and in `.env.example`. B1 and B3 flags are written, but the question is not sent unless that switch is
turned on. Until then those pages keep the blank / junk stage's verdict and are listed as "switched
off" in `llm_assist.csv`.

### 2.2 Who is never asked what

- **Duplicate pages** are never sent.
- **A Blank or Junk page** (the blank / junk stage's verdict) is asked only blank / junk and
  readability, never page type, DOS, member or provider.
- **A Blank page** is never asked readability: its Q1 flag is dropped.
- H1 never adds blank / junk or readability. On a Blank / Junk page the average counts only
  blank / junk and codability.

### 2.3 The limit (budget)

The limit is `ceil(pages × LLM_BUDGET_PCT / 100)` pages, default 25%. A question is "on" only when
its switch is on **and** the Azure endpoint, key and deployment are set. A flagged question that is
off keeps Extracted and is listed for review. The pages are taken in this order:

1. **Always sent, outside the limit:** a page with a blank / junk flag (B1 / B3) or a readability
   flag (Q1).
2. **Always sent, outside the limit:** a page with a page type, DOS, member or provider flag at
   confidence **≤ 0.50** (`low_confidence_always_at_or_below`). Every flagged metric of the page
   rides in the same call. A flag with no confidence (for example D4) does not qualify here.
3. **Always sent, but counted against the limit:** every H1 page (average above 80%), most sure first,
   even past the limit.
4. **What is left of the limit** goes to the other flagged pages, least sure first, with ties in page
   order. "Least sure" means the page's lowest flag confidence; a flag with none reads 0.50
   (`missing_confidence`). If the H1 pages use up the limit, no other page is added.

Pages left out are "over the LLM budget". They keep Extracted and are listed in `llm_assist.csv`.

> Code vs comment: the stage's docstring still describes the budget as plain "worst first". The code
> is the four steps above.

---

## 3. The call

**One call per page.** The system prompt is always the same text, so the provider can cache it.
It is built from `resources/canon/llm_prompts.json`: an opening plus one block per question
(readability, blank / junk, page type, DOS, member, provider). At load, its key lists are filled from
the extractors' own vocabularies: the DOS keys and blocklists, the member name / DOB keys, the
signature keys, and every taxonomy path. This keeps the prompt and the extractor in step. The user
message holds:

- **ASK** (the questions), **FLAGS** (codes and their numbers) and **FACTS** (JSON). FACTS carry the
  Extracted value, its confidence, and numbered candidates from the key/value extractor or the
  classifier (at most 8, sentences cut to 240 characters). They also carry neighbour context, such
  as the previous / next page's DOS and the previous page's type.
- **The page.**
  - **As its image** (up to 2048 px a side, high detail) when readability or provider is asked, when
    the page is handwritten or mixed, when it has no text, or when blank / junk is asked on a short
    page (or a B3 card).
  - **As full layout text** (`layout.py`): each line with its height on the page (y = 0.00 to 1.00),
    `[section_header]` / `[text]` labels, and tables kept as tables. Doc Intel is used first, else
    Docling, else Tesseract.
  - Blank / junk also gets the **previous and next pages'** layout text. Page type gets the
    **previous** page's. Neighbours are taken in page order with duplicates skipped, and all pages in
    one call use one OCR engine.
  - When the page goes as an image and neither blank / junk nor page type is asked, **no text is
    sent**, only the image.

The prompt tells the LLM that every answer is about the **current page alone**. Neighbouring pages
are context only, and a value counts only if it is printed on the current page. On an H1 page it
should keep the Extracted value unless the page plainly shows another. Every answer carries
`confidence` (with a scale given in the prompt) and a one-sentence `reason` that must not hold names,
DOBs or IDs.

**Retries and repeatability.**

- A call is retried up to 6 times (`attempts`) on 408 / 429 / 5xx and network errors, with backoff
  and Azure's retry-after honoured.
- If the answer is missing a question's part, **one more call** asks again in the right format.
- Answers are cached under `outputs/llm_cache/`, keyed by the SHA-256 of the deployment plus the full
  request (`cache_answers: true`). The same prompt on the same page gets the same answer and costs no
  tokens. Any change to the prompt or the page is a new request.
- Pages run 2 at a time (`workers: 2`; the code's own fallback is 4).

---

## 4. Per question: how the answer is checked and what is written

`llm_method` records what happened to each question:

| `llm_method` | Meaning |
|---|---|
| `llm` | The LLM answered and the answer passed the checks. Its value is used. |
| `extracted` | Not asked, or the call failed or came back in the wrong format: a copy of Extracted. |
| `rejected` | An answer came back but failed the checks. DOS has its own rule; the others keep Extracted. |
| `not_found` | DOS only. The LLM removed a wrong Extracted DOS; the page has no DOS. |
| `ambiguous` | Member only. The LLM could not tell two people apart, so Extracted is kept. |
| `dropped` | In the same call the LLM made the page Blank / Junk, so its other answers are not used. |
| `non_codable` | **No longer written** (section 7). |

DOS, member and provider rows get `llm_*` values on **every** page each run: a copy of Extracted
(`extracted`) where nothing was asked. Page type gets them only on flagged pages. An answer left over
from an earlier run, on a page not sent that question this run, is cleared for page type, blank / junk
and readability. Each row's `llm_detail` (JSON) holds the cases, the value the answer was checked
against (`based_on`), the answer, any error or review note, and whether the LLM agreed.

### 4.1 Readability (Q1)

- **Question:** can a person read the page at 200% zoom? The page is sent as its image.
- **Check:** `readable` must be true or false. A "not readable" answer needs a visible cause: faint,
  blurred, cut, smeared or handwriting.
- **No cause given:** the page is read as **readable at 0.70** and marked for review.
- **Written to:** `ocr_quality_results.quality_detail.readability_llm`. Final's `is_readable` takes it
  (a Blank page stays Not Applicable).

### 4.2 Blank / junk (B1, B3; only with `BLANK_JUNK_LLM=true`)

- **Question:** is the page main, junk or blank? The prompt gives a fixed order of steps: cards,
  then header / footer lines set aside, then blank, continuation, index or links, then own content.
- **Check:** the verdict must be main / junk / blank. The junk sub-type is matched to Invoice, Cover
  Page, Record Request/Transmittal, Instructions, Letter/Fax, Others or Cards, and anything else
  becomes Others.
- **Guards** (the LLM's "main" is not used):
  - **Card guard:** a page the stage called Junk / Cards stays Junk / Cards, unless it carried a B3
    flag.
  - **Header-only guard:** when the stage said junk or blank and every line of the page with words
    also appears on the previous or next page (70%+ word overlap, digits masked), the page is a
    running header / footer only. It is not made main.
- **Written to:** `blank_junk_classification.llm_blank_junk_flag / llm_junk_subtype / llm_confidence`
  with `llm_method = 'llm'`. The stage's own verdict stays. Every later stage reads the LLM's verdict
  (`get_blank_junk_final`).
- **Made blank / junk by the LLM:** the page's other answers in that call are `dropped`.
- **Turned back to main by the LLM:** member, page type and DOS are run again on that page alone
  (`reextract.py`), because those stages skipped it as junk. The new values are not sent to the LLM
  again.
- **Duplicates:** a duplicate takes its original's verdict when the LLM made the original blank or
  junk. In the default setup (`DUPLICATE_CHECK_AT=continuity`), duplicates are found after this stage,
  so this applies only where a duplicate row already exists when the stage runs.

### 4.3 Page type (T1, T2, H1)

- **Question:** which **one** taxonomy path fits the page (L1, L1 > L2 or L1 > L2 > L3)? The LLM
  sees the classifier's numbered candidates and the full path list.
- **Check:** the answer must be a candidate number or a path of `page_taxonomy.json`, written as
  listed (case and spacing are forgiven). Codability follows from the path's taxonomy tag.
- **Failure:** any other answer is `rejected` and Extracted is kept.
- **Written to:** `page_classification.llm_page_type / llm_page_subtype /
  llm_classification_category / llm_confidence`. Final's page-type vote uses the LLM's path as the
  page's Extracted type, with `decided_by = llm`.

### 4.4 Date of service (D1–D6, H1)

- **Question:** the page's DOS, by the extractor's key precedence for the page kind. The prompt lists
  what is never a DOS: DOB, print / fax stamps, amended dates, next visits, medication or order
  dates, and dates in history lists. The LLM must give **proof** (the key and the page line) for any
  change.
- **Format check:** a date must be a real date. It must also be a numbered candidate's date, the
  Extracted date, or a date printed on the page.
- **Removing the Extracted DOS** (answer null): **refused** if that date sits on a page line next to a
  DOS key with no never-DOS word on the line (DOB, print, fax, amended, follow-up, appointment,
  signed, medication / order words). Otherwise it is `not_found`, at the LLM's confidence capped at
  0.95.
- **Changing the date** needs **specific proof**. One of these counts:
  - a keyed candidate (not keyless, and not on a print / time-stamp line), or
  - the answer's `proof`, where all of these hold:
    - the key is a DOS key or an admit / discharge key;
    - the line holds both the key and the date, and is on the page;
    - the line is not above a new note that starts partway down the page;
    - the line is not only in the first or last 2 lines (header / footer) of a page with more than
      5 lines, unless the key is admit / discharge;
    - the line is not a print or time stamp.
- **Agreeing with a keyless Extracted date** needs the same proof.
- **A rejected DOS answer** (unusable, removal refused, or no proof) is `rejected`:
  - if the Extracted confidence is **above 0.80** (`dos_rejected_keep_above`), Extracted is kept;
  - otherwise the page's DOS becomes **Not Found at 0.90**.
  A call that failed or came back in the wrong format is technical, not a judgement: Extracted is
  kept (`extracted`).
- **Written to:** `dos_extraction_results.llm_dos_from / llm_dos_to / llm_confidence`. Continuity and
  Final use them for `llm`, `not_found` and `rejected`.

### 4.5 Member (M1–M3, H1)

- **Question:** who is the patient on the page (name and DOB as written)? It also asks whether they
  match the requested member and, for M3, whether the two names are the same person.
- **Check:** every word of the name must be on the page, or the name must equal (in any word order) a
  known name: a candidate, the extracted name, or the **requested member**. A DOB must be a date.
- **Failure:** any other answer is `rejected` and Extracted is kept.
- **Ambiguous** (two people, or same person / match "unclear"): Extracted is kept, the confidence is
  stored at most 0.60 (`member_unclear_max`), both names go to `llm_detail`, and the page goes to
  review.
- **Written to:** `member_extraction_results.llm_name / llm_dob / llm_confidence`. Final uses them for
  `llm` only.

### 4.6 Provider signature (P1–P4, H1)

- **Question:** is the current page signed by a treating provider, by whom, and where ("end" or
  "middle")? The page is sent as its image.
- **"Middle"** (another note starts below the signature) counts as not signed.
- **The LLM says signed but Extracted did not:** the page's own text must show signature wording
  (signed / signature / e-signed, `/s/`, authenticated, attested), or the provider's name in the last
  35% of its lines. Failing that, it is accepted only as a scanned or handwritten **image mark at the
  end**. That needs the handwritten-signature detector's ink in the closing area, or an LLM confidence
  of 0.85 or more. Otherwise the answer is `rejected`.
- **Names:** a signer name not in the OCR text is dropped (the signature stays). A "signer" that is
  not a person (a procedure, test, facility or eye note) means not signed, unless the mark is an image,
  in which case only the name is dropped.
- **Credentials:** if the LLM agrees and gives none, Extracted's are kept.
- **Codability:** FACTS tell the LLM the page's codability, and the prompt says a Non-Codable page is
  never signed. The stage itself **no longer** clears the signature of a Non-Codable page
  (2026-12-10): continuity needs it to find the note's end. Final clears it on a page whose **Final**
  type is Non-Codable.
- **Written to:** `provider_signature_results.llm_signature_present / llm_provider_name /
  llm_provider_credentials / llm_confidence`.

---

## 5. Confidence of an LLM answer

The **module's** confidence is the stage's own confidence for the value. The **LLM's** is its stated
`confidence`, read as 0.50 when missing and kept between 0 and 1. Then, in `combined_confidence`:

| Case | Result |
|---|---|
| LLM **agrees**, module above 0.50 | Both readers back the value: `1 − (1 − LLM) × (1 − module)`, capped at **0.95** (`agreed_max`), and never below the module's |
| LLM **agrees**, module **at or under 0.50** | The LLM's own, capped at **0.70** (`agreed_low_max`), never below the module's. Agreeing with an unsure pick is not a second reader |
| LLM **changes** the value | The higher of the LLM's own (capped at **0.95**, `changed_max`) and the module's |
| **Raise cap** (2026-12-11; +0.25 before) | A confidence the LLM raises goes up at most **+0.20** (`raise_max`) over the module's |
| **90% ceiling** (always last, 2026-12-11) | Never over **0.90** (`high_ceiling`) unless the module's was already over 0.90 |
| No module confidence | The LLM's own, at most 0.90 |
| **DOS, several dates on offer** (2026-12-11) | Two or more different dates among the DOS candidates: **−0.10** (`dos_multiple_candidates_penalty`) off the result, even when the LLM picks one |

Worked examples:

- LLM 0.80 agrees with module 0.75: 0.95, then the ceiling: **0.90**.
- LLM 0.80 agrees with module 0.93: **0.95** (already over 0.90).
- LLM 0.90 agrees with module 0.40: min(0.70, 0.90) = 0.70, then the raise cap gives 0.40 + 0.20 =
  **0.60**.
- DOS: LLM 0.90 agrees with module 0.60 on a page offering two different dates: 0.80, less 0.10 = **0.70**.

Two things follow from these rules:

- Because the result is never below the module's (the DOS penalty aside), a module confidence above 0.90 stays as it is.
- When the LLM **changes** a value, the module's confidence for the *old* value can still win.

Fixed values outside the table:

| Case | Confidence |
|---|---|
| Readability "not readable" with no visible cause | 0.70 (`readability_no_without_cause`) |
| DOS removed (`not_found`) | the LLM's own, at most 0.95 |
| DOS answer rejected, Extracted at or under 0.80 | Not Found, 0.90 (`confidence_canon.json` `not_found`) |
| Member ambiguous | at most 0.60 (stored only, see section 7) |
| Rotation (R1) | the LLM's stated confidence (0.50 if missing), no cap |

---

## 6. Guards and exceptions in one place

| Guard | Effect |
|---|---|
| Card guard | A Junk / Cards page stays a card unless B3 flagged it |
| Header-only guard | The LLM's "main" is not used on a page whose every line repeats on the previous / next page |
| E-signature guard (`e_signature_closes`, 2026-12-10) | Extracted says signed, the LLM says not signed or "middle", and the page has a "Digitally / Electronically / e- signed" line with no new note starting below it: the signature is kept at the module's confidence (`llm_method` `llm`, review note "the LLM's answer not used") |
| Current-page-only signature | A signature the page's own text does not show is refused, unless it is an image mark at the end |
| DOS proof rules | No change without a keyed line in the page body; no removal of a date beside a DOS key (section 4.4) |
| New note partway down the page | A DOS proof line above the new note belongs to the ending note and is refused |
| Name on page | A member or provider name must be on the page (member: or a known name) |
| Dropped | A page the LLM makes Blank / Junk loses its other answers |
| Rotation | The LLM's turn is kept only when it equals the stage's turn or the page reads at least as many English words at it; otherwise the stage's turn stands |

### 6.1 Rotation (R1), its own call

R1 pages are asked inside the `rotation` stage. The page image goes as it arrived, with the two
candidate turns. The answer must be 0 / 90 / 180 / 270. R1 is **not** part of `LLM_BUDGET_PCT`. Its
tokens go to `llm_usage.csv` under module `rotation`, and the R1 pages are listed in `llm_assist.csv`
as well.

> Code vs CLAUDE.md: CLAUDE.md calls the R1 answer "final". The code keeps it only under the
> reading check above (2026-12-08).

---

## 7. Outputs and where they are shown

| Output | What |
|---|---|
| `llm_*` columns + `llm_detail` | `blank_junk_classification`, `page_classification`, `dos_extraction_results`, `member_extraction_results`, `provider_signature_results`; readability in `quality_detail.readability_llm` |
| `staging/llm_flags.csv` | The input: one row per flag (module, page, code, confidence, numbers) |
| `staging/llm_assist.csv` | One row per flagged page and question: cases, flag numbers, sent (or why not: switched off / over the limit), Extracted, the LLM's answer and reason, the value kept, method, agrees (yes / no / rejected / failed), error, image yes / no, engine, model, tokens (on the page's first row). A SUMMARY row: pages flagged, sent of limit, over the limit, switched off, values changed, answered |
| `staging/llm_usage.csv` | Token rows, module `llm`, step `llm_assist` (and `rotation`) |
| `page_usage` / `run_usage` | One usage row per call, with its modules and case codes |
| `outputs/llm_cache/` | The answer cache (section 3) |

**Downstream.**

- `get_blank_junk_final` gives every later stage the LLM's blank / junk verdict where `llm_method` is
  `llm`.
- **Continuity** reads the post-LLM DOS and provider signature (`values.apply_to_dos`,
  `apply_to_signatures`).
- **imaging_final** starts Final from Extracted (LLM assist): DOS, page type (with codability and
  axes), member name / DOB, provider signature, and readability.
- Each value is applied only where the Extracted value the LLM checked (`llm_detail.based_on`) is
  still the row's, so a page re-extracted since keeps its new value.

**review-ui.**

- **"Extracted" in the chart view is the LLM-assist value.** DOS and member name / DOB read `llm_*`
  whenever `llm_method` is set. Blank / junk and page type read it only for `llm`. The DOS confidence
  reads it for `llm`, `not_found` and `rejected`.
- **Admins' Page Details** show Extracted (raw), Extracted (LLM) and Final side by side. Fields sent to
  the LLM on this run are highlighted; the rest are light gray.
- **The Accuracy page** has a **No LLM | LLM | Final** toggle that opens on Final. No LLM sends
  `X-Extracted: raw`.
- The profile menu's No LLM | LLM switch was removed on 2026-12-09. Its code remains, but it is not
  wired.

**Surprises in the code:**

- `llm_method = 'non_codable'` is still read by `values.apply_to_signatures` and review-ui's
  `row_confidence`, but nothing writes it any more (`NON_CODABLE_METHOD` in `stage.py` is unused).
- The member `ambiguous` confidence (at most 0.60) is stored. However, Final and review-ui read the
  member `llm_confidence` only for `llm`, so the cap is never shown or used.
- The member check accepts the **requested member's** name even when it is not printed on the page.
  The prompt says never to give the requested member unless the page names them.

---

## 8. Settings and how to switch things off

**Environment** (`core-pipeline/.env`):

| Variable | Default | Effect |
|---|---|---|
| `LLM_ENABLED` | true | Master switch: off means no LLM anywhere, rotation included |
| `LLM_READABILITY` / `LLM_DOS` / `LLM_MEMBER` / `LLM_PROVIDER` / `LLM_PAGE_TYPE` | true | One question each |
| `BLANK_JUNK_LLM` | **false** | The blank / junk question (B1, B3) |
| `LLM_ROTATION` | true | R1 in the rotation stage |
| `LLM_BUDGET_PCT` | 25 | Share of a chart's pages that compete for a place (0 to 100). With 0, no flagged page is sent by rank, but the always-sent pages of section 2.3 still go |
| `AZURE_OPENAI_ENDPOINT` / `_KEY` / `_DEPLOYMENT` | none | Without all three every question is "not ready" and keeps Extracted |
| `AZURE_OPENAI_API_VERSION` / `_REASONING_EFFORT` | 2025-04-01-preview / minimal | Request settings (reasoning effort for GPT-5 / o-series deployments) |

`/health` lists each question as enabled / ready, with the reason when it is not.

**Canon** (`resources/canon/llm_canon.json`, reloaded on change): the `flags` thresholds (and
`enabled` for B2 / B3), the `confidence` caps (`agreed_max`, `agreed_low_max`, `raise_max`,
`changed_max`, `missing_confidence`, `readability_no_without_cause`, `member_unclear_max`),
`low_confidence_always_at_or_below` (0.50), `dos_rejected_keep_above` (0.80), `image_side` (2048),
`workers` (2), `attempts` (6), `max_candidates` (8), `sentence_chars` (240) and `cache_answers` (true).
The prompts are in `resources/canon/llm_prompts.json`.

**To switch off:**

- **One question:** set its variable to false.
- **One flag:** raise or lower its threshold in the canon. B2 and B3 have an `enabled` key; the other
  flags have none.
- **Everything:** `LLM_ENABLED=false`.

A switched-off question changes no value: the page keeps Extracted and appears in `llm_assist.csv`
with the reason.

> Comments that lag the code: `common/config.py` and `common/llm_flags.py` still say "B1–B2" and
> "D1–D5". The code also has B3 and D6.
