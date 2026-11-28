-- County to state in 2025: the parents of county-state-2025 by what their county rows show.
-- A parent with no disclosed county has a sum of 0, so its gap is the whole state row. A
-- parent that equals the sum of its disclosed counties and still has a withheld county
-- leaves nothing for that county: employment is not negative, so the withheld cells hold 0.
-- withheld_establishments is what the withheld county rows report (the count stays filled).
WITH parents AS (
  SELECT p.area_fips, p.own_code, p.industry_code, p.qtr, max(p.month3_emplvl) AS parent,
    sum(CASE WHEN c.disclosure_code IS NULL THEN c.month3_emplvl ELSE 0 END) AS children,
    sum(CASE WHEN c.disclosure_code IS NULL THEN 1 ELSE 0 END) AS disclosed_counties,
    sum(CASE WHEN c.disclosure_code = 'N' THEN 1 ELSE 0 END) AS withheld_counties,
    sum(CASE WHEN c.disclosure_code = 'N' THEN c.qtrly_estabs ELSE 0 END)
      AS withheld_establishments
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
SELECT
  CASE
    WHEN parent = children AND withheld_counties = 0 THEN '1 exact, no county withheld'
    WHEN parent = children THEN '2 exact, a county withheld'
    WHEN disclosed_counties > 0 THEN '3 mismatch, some county disclosed'
    ELSE '4 mismatch, no county disclosed'
  END AS kind,
  count(*) AS parents,
  sum(CASE WHEN withheld_counties > 0 THEN 1 ELSE 0 END) AS parents_with_withheld_county,
  sum(withheld_counties) AS withheld_counties,
  sum(withheld_establishments) AS withheld_establishments,
  sum(CASE WHEN parent = 0 THEN 1 ELSE 0 END) AS parent_is_zero,
  min(CASE WHEN parent > 0 THEN round(100.0 * (parent - children) / parent, 1) END)
    AS gap_pct_min,
  max(CASE WHEN parent > 0 THEN round(100.0 * (parent - children) / parent, 1) END)
    AS gap_pct_max
FROM parents
GROUP BY 1
ORDER BY 1
