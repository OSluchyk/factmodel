-- County to state in 2025: the disclosed state rows, and those county-state-2025 leaves out
-- because no county record has their key. Per aggregation level of the state row.
WITH state_rows AS (
  SELECT p.agglvl_code, p.own_code,
    CASE WHEN EXISTS (
      SELECT 1 FROM qtrly AS c
      WHERE substr(c.area_fips, 1, 2) || '000' = p.area_fips
        AND substr(c.area_fips, 3, 3) <> '000' AND substr(c.area_fips, 1, 1) <= '9'
        AND c.own_code = p.own_code AND c.industry_code = p.industry_code
        AND c.size_code = p.size_code AND c.year = p.year AND c.qtr = p.qtr
        AND (c.disclosure_code IS NULL OR c.disclosure_code = 'N')
    ) THEN 1 ELSE 0 END AS has_county_record
  FROM qtrly AS p
  WHERE p.disclosure_code IS NULL AND p.year = '2025'
    AND substr(p.area_fips, 3, 3) = '000' AND substr(p.area_fips, 1, 1) <= '9'
)
SELECT s.agglvl_code, t.agglvl_title,
  count(*) AS disclosed_state_rows,
  sum(has_county_record) AS with_a_county_record,
  count(*) - sum(has_county_record) AS left_out,
  CASE WHEN count(*) > sum(has_county_record)
    THEN string_agg(DISTINCT CASE WHEN has_county_record = 0 THEN s.own_code END, ' ')
    ELSE '' END AS own_codes_left_out
FROM state_rows AS s
JOIN agglevel_titles AS t ON s.agglvl_code = t.agglvl_code
GROUP BY ROLLUP ((s.agglvl_code, t.agglvl_title))
ORDER BY s.agglvl_code NULLS LAST
