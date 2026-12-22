-- The '-' rows by cause: the MSA levels 41 to 48 in 2025 Q3 and Q4, which BLS no longer
-- publishes below the total (F-0012), and every other '-' row, a key padded to four quarters
-- (F-0006). With the rows that report an establishment, and the levels and areas they are at.
SELECT
  CASE WHEN agglvl_code BETWEEN '41' AND '48' AND year = '2025' AND qtr IN ('3', '4')
    THEN '1 MSA levels 41 to 48, 2025 Q3 and Q4' ELSE '2 every other level and quarter' END
    AS cause,
  count(*) AS row_count,
  sum(CASE WHEN qtrly_estabs > 0 THEN 1 ELSE 0 END) AS with_establishments,
  count(DISTINCT agglvl_code) AS levels, count(DISTINCT area_fips) AS areas
FROM qtrly
WHERE disclosure_code = '-'
GROUP BY 1
ORDER BY 1
