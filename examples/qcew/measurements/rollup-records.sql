-- Rollups for a reader, records only: third-month employment, a published parent against the
-- sum of its children, per year and for both years. A record is a row that is not padding
-- (disclosure_code '-'). A parent is a disclosed record with at least one child record; a
-- padding parent or a padding child is left out. The sum takes the disclosed children. gap
-- is the parent less the sum, in percent of the parent, over the parents that differ.
WITH pairs AS (
  SELECT 'county to state' AS hierarchy, p.area_fips, p.own_code, p.industry_code, p.year,
    p.qtr, p.month3_emplvl AS p_emp, c.disclosure_code AS c_code, c.month3_emplvl AS c_emp
  FROM qtrly AS p
  JOIN qtrly AS c
    ON substr(c.area_fips, 1, 2) || '000' = p.area_fips AND substr(c.area_fips, 3, 3) <> '000'
    AND substr(c.area_fips, 1, 1) <= '9' AND c.own_code = p.own_code
    AND c.industry_code = p.industry_code AND c.size_code = p.size_code
    AND c.year = p.year AND c.qtr = p.qtr
  WHERE p.disclosure_code IS NULL AND (c.disclosure_code IS NULL OR c.disclosure_code = 'N')
  UNION ALL
  SELECT 'NAICS child to parent', p.area_fips, p.own_code, p.industry_code, p.year, p.qtr,
    p.month3_emplvl, c.disclosure_code, c.month3_emplvl
  FROM qtrly AS p
  JOIN qtrly AS c
    ON substr(c.industry_code, 1, length(c.industry_code) - 1) = p.industry_code
    AND length(c.industry_code) > 2 AND c.area_fips = p.area_fips AND c.own_code = p.own_code
    AND c.size_code = p.size_code AND c.year = p.year AND c.qtr = p.qtr
  WHERE p.disclosure_code IS NULL AND (c.disclosure_code IS NULL OR c.disclosure_code = 'N')
), parents AS (
  SELECT hierarchy, area_fips, own_code, industry_code, year, qtr, max(p_emp) AS parent,
    sum(CASE WHEN c_code IS NULL THEN c_emp ELSE 0 END) AS children,
    sum(CASE WHEN c_code = 'N' THEN 1 ELSE 0 END) AS withheld_children
  FROM pairs
  GROUP BY hierarchy, area_fips, own_code, industry_code, year, qtr
), periods AS (
  SELECT hierarchy, year AS period, parent, children, withheld_children FROM parents
  UNION ALL
  SELECT hierarchy, 'both', parent, children, withheld_children FROM parents
)
SELECT hierarchy, period, count(*) AS parents,
  sum(CASE WHEN parent = children THEN 1 ELSE 0 END) AS exact,
  sum(CASE WHEN parent <> children THEN 1 ELSE 0 END) AS mismatch,
  sum(CASE WHEN parent <> children AND withheld_children > 0 THEN 1 ELSE 0 END)
    AS mismatch_withheld_child,
  round(100.0 * sum(CASE WHEN parent <> children THEN 1 ELSE 0 END) / count(*), 1)
    AS differ_pct,
  round(median(CASE WHEN parent <> children AND parent > 0
    THEN 100.0 * (parent - children) / parent END), 1) AS gap_pct_median,
  round(quantile_cont(CASE WHEN parent <> children AND parent > 0
    THEN 100.0 * (parent - children) / parent END, 0.9), 1) AS gap_pct_p90
FROM periods
GROUP BY hierarchy, period
ORDER BY hierarchy DESC, period
