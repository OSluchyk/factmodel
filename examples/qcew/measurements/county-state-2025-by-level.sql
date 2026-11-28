-- County to state in 2025 by aggregation level of the state row: the parents of
-- county-state-2025, split by agglvl_code 50 to 58. Same rule: third-month employment of a
-- disclosed state row against the sum of its disclosed county rows, records only, the four
-- quarters of 2025. gap is the state row less the sum, in percent of the state row, over the
-- parents that differ.
WITH parents AS (
  SELECT p.area_fips, p.own_code, p.industry_code, p.qtr, p.agglvl_code,
    max(p.month3_emplvl) AS parent,
    sum(CASE WHEN c.disclosure_code IS NULL THEN c.month3_emplvl ELSE 0 END) AS children
  FROM qtrly AS p
  JOIN qtrly AS c
    ON substr(c.area_fips, 1, 2) || '000' = p.area_fips AND substr(c.area_fips, 3, 3) <> '000'
    AND substr(c.area_fips, 1, 1) <= '9' AND c.own_code = p.own_code
    AND c.industry_code = p.industry_code AND c.size_code = p.size_code
    AND c.year = p.year AND c.qtr = p.qtr
  WHERE p.disclosure_code IS NULL AND (c.disclosure_code IS NULL OR c.disclosure_code = 'N')
    AND p.year = '2025'
  GROUP BY p.area_fips, p.own_code, p.industry_code, p.qtr, p.agglvl_code
)
SELECT parents.agglvl_code, t.agglvl_title,
  count(*) AS parents,
  sum(CASE WHEN parent = children THEN 1 ELSE 0 END) AS exact,
  sum(CASE WHEN parent <> children THEN 1 ELSE 0 END) AS mismatch,
  round(100.0 * sum(CASE WHEN parent <> children THEN 1 ELSE 0 END) / count(*), 1)
    AS differ_pct,
  round(median(CASE WHEN parent <> children AND parent > 0
    THEN 100.0 * (parent - children) / parent END), 1) AS gap_pct_median
FROM parents
JOIN agglevel_titles AS t ON parents.agglvl_code = t.agglvl_code
GROUP BY parents.agglvl_code, t.agglvl_title
ORDER BY parents.agglvl_code
