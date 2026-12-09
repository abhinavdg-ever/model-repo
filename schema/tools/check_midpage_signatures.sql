-- Read-only (2026-12-09): how the mid-page signature rule does against ground truth.
-- A signature read partway down a page is kept in Final only on its encounter's last page or
-- note-end page (encounter_signature.py). Run after a rerun through imaging_final; compare the
-- "kept" rows' ground truth (should be mostly Yes) with the "dropped" rows' (should be mostly No).
SELECT CASE WHEN COALESCE((to_jsonb(f) ->> 'signature_present')::boolean, false) THEN 'kept' ELSE 'dropped' END AS final,
       k.position IN ('last', 'single') OR COALESCE((to_jsonb(k) ->> 'is_note_end')::boolean, false) AS closes_encounter,
       lower(g.provider_signature) AS ground_truth,
       count(*) AS pages
  FROM provider_signature_results s
  JOIN page_list p ON p.id = s.page_id
  JOIN chart_list c ON c.id = p.chart_id
  JOIN imaging_final f ON f.page_id = s.page_id
  LEFT JOIN page_continuity_results k ON k.page_id = s.page_id
  JOIN page_ground_truth g ON g.chart_name = c.chart_name AND g.page_number = p.page_number
 WHERE s.signature_present
   AND (to_jsonb(s) -> 'signers')::text LIKE '%"mid_page": true%'
   AND COALESCE(g.provider_signature, '') <> ''
 GROUP BY 1, 2, 3
 ORDER BY 1, 2, 3;
