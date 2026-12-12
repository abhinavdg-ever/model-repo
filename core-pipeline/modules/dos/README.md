# DOS extraction

One row per page, in the DB and in `imaging/<chart>_dos.csv`. Only the dates the
key/value extractor read count (its `extract.py` and key lists are the Extraction drop's,
2026-12-12): there is no label search in a page's first / last words, no keyword pass, no
dictated / transcribed date and no print-date rule.

**Old dates (2026-11-23, user).** A date before 2020 (`old_dates.before_year` in
`dos_canon.json`) is deprioritised: the chain below runs without such dates first; an
old date is taken only when nothing recent was found, or only a recent one under 0.50
(`old_dates.strong_at`) and the old one is stronger. `before_year: 0` switches it off.

1. **Key/value.** Among the dates the extractor accepted, grouped by the tier it
   gave them (`staging/extraction.json`), the first group in the page kind's
   order (`kv_priority` in `dos_canon.json`). The kind is the page
   classification L1 (`page_kinds`):
   - **discharge** (Discharge Summary): Admit + Discharge pair → service → weak
     → dt/dd → header/footer
   - **lab** (Lab Report): service (Collection Date, Date of Service ...) → Report Date →
     weak (Received ...) → dt/dd → header/footer → Admit + Discharge pair
   - **other**: service → weak → dt/dd → header/footer → Admit + Discharge pair

   Within a group the highest score (model, else rules). Only weak keys have a
   floor: score above 0.3 (`weak_min_score`). Its confidence is that score.
   Exception (2026-12-02, `weak_edge`): a weak date under the floor still counts when
   KV Extract accepted and selected it and the rules scored it 0.8+, at any model
   score; its confidence is rule score x model score, capped at 30% (`max_confidence`).
2. **Signature date**, when 1 has no date or one under 0.50 (`signature_fallback_below`):
   the page's last electronic signature's date.

Otherwise the page has no date of service. On a Demographics page a date at 0.80 or
below is dropped (`min_confidence_by_family`).

The Admit + Discharge pair: From = admit, To = the discharge on or after it,
one alone is both; `source` `admit_discharge`.

Each page keeps its own date here (the Extracted DOS). The Final DOS is set by
`imaging_final/final_dos.py`.

Settings live in `../../resources/canon/dos_canon.json` and reload on change.

## CSV columns

```csv
chart_name,page_name,page_number,dos_from,dos_to,dos_from_iso,dos_to_iso,doc_dos_from,doc_dos_to,doc_dos_from_iso,doc_dos_to_iso,match_type,final_dos,keyword,confidence,extraction_method,source
```

`source` is `kv`, `admit_discharge`, `signature` or `none` (runs before 2026-12-12 also
`edge`, `edge_tesseract`, `dictation`, `keyword_pass`). `match_type` is `kv`,
`admit_discharge_pair`, `signature_date` or `no_date_found`. `extraction_method` is `kv` for a key/value date, else `rules`.
The `doc_dos_*` columns are the page's own date, or `DOS_DEFAULT_DATE` when it
has none.
