-- The parents of county-state-2025 that equal the sum of their disclosed counties and still
-- have a withheld county: the rows behind kind 2 of county-state-2025-kinds. The state row
-- leaves no employment for the withheld counties, which report establishments.
WITH parents AS (
  SELECT p.area_fips, p.own_code, p.industry_code, p.qtr, max(p.month3_emplvl) AS parent,
    sum(CASE WHEN c.disclosure_code IS NULL THEN c.month3_emplvl ELSE 0 END) AS children,
    sum(CASE WHEN c.disclosure_code IS NULL THEN 1 ELSE 0 END) AS disclosed_counties,
    sum(CASE WHEN c.disclosure_code = 'N' THEN 1 ELSE 0 END) AS withheld_counties,
    sum(CASE WHEN c.disclosure_code = 'N' THEN c.qtrly_estabs ELSE 0 END)
      AS withheld_establishments,
    string_agg(CASE WHEN c.disclosure_code = 'N' THEN c.area_fips END, ' '
      ORDER BY c.area_fips) AS withheld_areas
  FROM qtrly AS p
  JOIN qtrly AS c
    ON substr(c.area_fips, 1, 2) || '000' = p.area_fips AND substr(c.area_fips, 3, 3) <> '000'
    AND substr(c.area_fips, 1, 1) <= '9' AND c.own_code = p.own_code
    AND c.industry_code = p.industry_code AND c.size_code = p.size_code
    AND c.year = p.year AND c.qtr = p.qtr
  WHERE p.disclosure_code IS NULL AND (c.disclosure_code IS NULL OR c.disclosure_code = 'N')
    AND p.year = '2025'
  GROUP BY p.area_fips, p.own_code, p.industry_code, p.qtr
)
SELECT area_fips, own_code, industry_code, qtr, parent AS state_row,
  children AS sum_disclosed_counties, disclosed_counties, withheld_counties, withheld_areas,
  withheld_establishments
FROM parents
WHERE parent = children AND withheld_counties > 0
ORDER BY area_fips, own_code, industry_code, qtr
