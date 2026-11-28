-- Quarterly rows whose cell is disclosed and whose over-the-year change is withheld
-- (disclosure_code blank, oty_disclosure_code N), by year and by what the row of the same key
-- a year earlier says, with a line per year and one for both. The year before 2024 is not
-- loaded, so for 2024 nothing can be said.
WITH flagged AS (
  SELECT q.year,
    CASE
      WHEN q.year = (SELECT min(year) FROM qtrly) THEN '0 year earlier not loaded'
      WHEN p.area_fips IS NULL THEN '1 no row a year earlier'
      WHEN p.disclosure_code = 'N' THEN '2 withheld a year earlier (N)'
      WHEN p.disclosure_code = '-' THEN '3 no record a year earlier (-)'
      ELSE '4 disclosed a year earlier'
    END AS year_earlier
  FROM qtrly AS q
  LEFT JOIN qtrly AS p
    ON p.area_fips = q.area_fips AND p.own_code = q.own_code
    AND p.industry_code = q.industry_code AND p.size_code = q.size_code AND p.qtr = q.qtr
    AND CAST(p.year AS INTEGER) = CAST(q.year AS INTEGER) - 1
  WHERE q.disclosure_code IS NULL AND q.oty_disclosure_code = 'N'
)
SELECT coalesce(year, 'both') AS year, coalesce(year_earlier, 'all') AS year_earlier,
  count(*) AS row_count
FROM flagged
GROUP BY ROLLUP (year, year_earlier)
ORDER BY 1, 2
