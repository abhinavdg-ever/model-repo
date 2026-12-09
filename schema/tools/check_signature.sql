-- Provider Signature check for one chart. Read-only, plain SQL (DBeaver: Execute script, Alt+X).
-- Change the chart name in each query (search for 52759708_47675146).

-- 1. Does imaging_final have the provider columns? (expect 6 rows)
SELECT table_schema, column_name
  FROM information_schema.columns
 WHERE table_name = 'imaging_final'
   AND column_name IN ('signature_present','provider_name','provider_credentials','signers','provider_version','provider_confidence')
 ORDER BY table_schema, column_name;

-- 2. Is imaging_final in more than one schema? (expect 1 row)
SELECT table_schema, table_name, current_schema() AS app_schema
  FROM information_schema.tables
 WHERE table_name = 'imaging_final';

-- 3. Per page: Final vs Extracted vs LLM signature
SELECT pl.page_name,
       f.signature_present                      AS final_signed,
       f.provider_credentials                   AS final_creds,
       s.signature_present                      AS extracted_signed,
       s.provider_credentials                   AS extracted_creds,
       to_jsonb(s) ->> 'llm_method'             AS llm_method,
       to_jsonb(s) ->> 'llm_signature_present'  AS llm_signed,
       f.updated_at                             AS final_written
  FROM chart_list c
  JOIN page_list pl ON pl.chart_id = c.id
  LEFT JOIN imaging_final f ON f.page_id = pl.id
  LEFT JOIN provider_signature_results s ON s.page_id = pl.id
 WHERE c.chart_name = '52759708_47675146'
 ORDER BY pl.id;

-- 4. Totals for the chart
SELECT count(*)                                              AS pages,
       count(f.page_id)                                      AS final_rows,
       count(*) FILTER (WHERE f.signature_present IS NULL)   AS final_signed_empty,
       count(*) FILTER (WHERE f.signature_present)           AS final_signed_yes,
       count(*) FILTER (WHERE s.signature_present)           AS extracted_signed_yes
  FROM chart_list c
  JOIN page_list pl ON pl.chart_id = c.id
  LEFT JOIN imaging_final f ON f.page_id = pl.id
  LEFT JOIN provider_signature_results s ON s.page_id = pl.id
 WHERE c.chart_name = '52759708_47675146';

-- 5. What the Accuracy report reads
SELECT page_number, page_name,
       provider_signature         AS gt_signed,
       gt_provider_credentials    AS gt_creds,
       final_signature_present    AS algo_signed,
       final_provider_credentials AS algo_creds
  FROM v_accuracy_page
 WHERE chart_name = '52759708_47675146'
 ORDER BY page_number;

-- 6. When the signature stages last ran on the chart (imaging_final should be after llm_assist)
SELECT s.stage_name, s.status, max(s.updated_at) AS last_run
  FROM page_stage_status s
  JOIN chart_list c ON c.id = s.chart_id
 WHERE c.chart_name = '52759708_47675146'
   AND s.stage_name IN ('kv_extract','llm_assist','imaging_final')
 GROUP BY s.stage_name, s.status
 ORDER BY last_run;

-- 7. Ground-truth charts whose Final signature is empty
SELECT c.chart_name,
       count(*)                                             AS gt_pages,
       count(*) FILTER (WHERE f.signature_present IS NULL)  AS final_signed_empty
  FROM page_ground_truth g
  JOIN chart_list c ON c.chart_name = g.chart_name
  JOIN page_list pl ON pl.chart_id = c.id AND split_part(pl.page_name, '.', 1) = g.page_number::text
  LEFT JOIN imaging_final f ON f.page_id = pl.id
 GROUP BY c.chart_name
 ORDER BY final_signed_empty DESC
 LIMIT 20;
