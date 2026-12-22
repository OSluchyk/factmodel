-- The blank rows of zero-by-code that report no establishment: every number on them is 0, as
-- on a '-' row, and the code is blank. Where they are, and what the same keys carry in every
-- quarter of the two years: a row per period and code, with the rows that report an
-- establishment.
WITH odd AS (
  SELECT area_fips, own_code, industry_code, size_code, year, qtr
  FROM qtrly
  WHERE disclosure_code IS NULL AND qtrly_estabs = 0 AND month1_emplvl = 0
    AND month2_emplvl = 0 AND month3_emplvl = 0 AND total_qtrly_wages = 0
)
SELECT q.year, q.qtr, coalesce(q.disclosure_code, 'blank') AS disclosure_code,
  count(*) AS rows_of_these_keys,
  sum(CASE WHEN o.qtr IS NOT NULL THEN 1 ELSE 0 END) AS blank_and_all_zero,
  sum(CASE WHEN q.qtrly_estabs > 0 THEN 1 ELSE 0 END) AS with_establishments,
  min(q.agglvl_code) AS agglvl_code_min, max(q.agglvl_code) AS agglvl_code_max,
  count(DISTINCT q.area_fips) AS areas
FROM qtrly AS q
JOIN (SELECT DISTINCT area_fips, own_code, industry_code, size_code FROM odd) AS k
  ON q.area_fips = k.area_fips AND q.own_code = k.own_code
  AND q.industry_code = k.industry_code AND q.size_code = k.size_code
LEFT JOIN odd AS o
  ON q.area_fips = o.area_fips AND q.own_code = o.own_code
  AND q.industry_code = o.industry_code AND q.size_code = o.size_code
  AND q.year = o.year AND q.qtr = o.qtr
GROUP BY 1, 2, 3
ORDER BY 1, 2, 3
