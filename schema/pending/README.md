# schema/pending: database changes kept apart

Postgres is being retired, so new database changes are no longer added to `schema.sql`, `migrations/` or
`migrate.sql`. They sit here instead, one file per change, and are applied by hand only where wanted. The code works
with or without them: every new column is written only when it exists.

Each file is re-runnable. Apply one:

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f schema/pending/2026-12-27_chart_spanish_share.sql
```

| File | Change |
|---|---|
| `2026-12-27_chart_spanish_share.sql` | `chart_list.spanish_share`: the chart's Spanish share, every page word-weighted (Cosmos writes it on the chart document already) |
| `2026-12-27_pipeline_stage_cleanup.sql` | Deletes the `pipeline_stage` rows the chain no longer runs (old blank / junk pass 1, encounter type, llm_assist ...) and their `page_stage_status` rows |
| `2026-12-27_drop_part2.sql` | Drops the Part 2 proposal tables and views and the `rejection_logic` stage (removed from `schema.sql`) |
| `2026-12-27_drop_unused_columns.sql` | Drops the columns nothing reads (column audit 2026-12-27) and the `page_usage` table; the code no longer writes them |
| `2026-12-27_drop_confidence_calibration.sql` | Drops `confidence_calibration`: review-ui no longer applies curves (High / Medium / Low from the fixed cut-offs) |
