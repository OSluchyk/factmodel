-- The area code list in file order. load.sql loads area_titles.csv as it is, in one insert,
-- so rowid + 2 is the line of a row in the file (line 1 is the header). The list is two
-- copies: the second header line loads as a row, and the second copy is shorter. The last
-- three columns are about the area codes the quarterly rows use.
SELECT
  (SELECT min(rowid) + 2 FROM area_titles WHERE area_fips = 'area_fips') AS second_header_line,
  count(*) AS row_count,
  count(DISTINCT CASE WHEN area_fips <> 'area_fips' THEN area_fips END) AS distinct_codes,
  sum(CASE WHEN rowid < (SELECT min(rowid) FROM area_titles WHERE area_fips = 'area_fips')
    THEN 1 ELSE 0 END) AS rows_before_it,
  sum(CASE WHEN rowid > (SELECT min(rowid) FROM area_titles WHERE area_fips = 'area_fips')
    THEN 1 ELSE 0 END) AS rows_after_it,
  (SELECT count(DISTINCT area_fips) FROM qtrly) AS area_codes_in_qtrly,
  (SELECT count(*) FROM (
     SELECT q.area_fips FROM (SELECT DISTINCT area_fips FROM qtrly) AS q
     JOIN area_titles AS t ON q.area_fips = t.area_fips
     GROUP BY q.area_fips HAVING count(*) = 2 AND count(DISTINCT t.area_title) = 1
   )) AS of_them_with_two_equal_title_rows,
  (SELECT count(*) FROM (SELECT DISTINCT area_fips FROM qtrly) AS q
   WHERE NOT EXISTS (SELECT 1 FROM area_titles AS t WHERE t.area_fips = q.area_fips))
    AS of_them_not_in_the_list
FROM area_titles
