-- Chart names by tag (2026-12-17, user). chart_list.tags is a JSON array of strings.
-- Read only. Run with:
--   psql "$DATABASE_URL" -v tags="{Run7,Batch3}" -f utilities/sql/charts_by_tag.sql
--   psql "$DATABASE_URL" -v tags="{Run7,Batch3}" -A -t -f utilities/sql/charts_by_tag.sql > charts.txt
-- (-A -t: bare names, one per line -- ready for utilities/spanish_check.py --chart-list charts.txt)

-- 1. Charts carrying ANY of the tags.
SELECT chart_name
  FROM chart_list
 WHERE source <> 'manifest'
   AND tags ?| :'tags'::text[]
 ORDER BY chart_name;

-- 2. Charts carrying ALL of the tags: swap the condition above for
--      AND tags ?& :'tags'::text[]
--
-- 3. One tag, typed in:
--      SELECT chart_name FROM chart_list WHERE tags ? 'Run7' ORDER BY chart_name;
--
-- 4. Every tag with its chart count:
--      SELECT t.tag, count(*) AS charts
--        FROM chart_list c, jsonb_array_elements_text(c.tags) AS t(tag)
--       WHERE c.source <> 'manifest'
--       GROUP BY t.tag ORDER BY t.tag;
