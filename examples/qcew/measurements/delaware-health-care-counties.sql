-- The Delaware health care row of parent-child-examples, row by row: private, NAICS 62,
-- third month of 2025 Q1. The state row and the four rows at county level, with what each
-- discloses. A withheld row holds 0 in employment and keeps its establishment count.
SELECT q.area_fips,
  (SELECT min(t.area_title) FROM area_titles AS t WHERE t.area_fips = q.area_fips)
    AS area_title,
  q.agglvl_code,
  CASE WHEN q.disclosure_code IS NULL THEN 'disclosed' ELSE 'withheld (N)' END AS cell,
  q.month3_emplvl, q.qtrly_estabs
FROM qtrly AS q
WHERE substr(q.area_fips, 1, 2) = '10' AND q.own_code = '5' AND q.industry_code = '62'
  AND q.year = '2025' AND q.qtr = '1' AND q.agglvl_code IN ('54', '74')
ORDER BY q.agglvl_code, q.area_fips
