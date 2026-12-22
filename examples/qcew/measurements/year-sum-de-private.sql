-- Delaware, private, all industries, 2025: what a year of employment is, and what a year of
-- wages is. The third-month levels of the four quarters added up count the jobs four times;
-- the level of the year is the mean of the 12 monthly levels, which BLS publishes as
-- annual_avg_emplvl. Wages are a flow: the four quarters add up to the annual wages.
WITH q AS (
  SELECT * FROM qtrly
  WHERE area_fips = '10000' AND own_code = '5' AND industry_code = '10' AND agglvl_code = '51'
    AND year = '2025'
), a AS (
  SELECT * FROM annual
  WHERE area_fips = '10000' AND own_code = '5' AND industry_code = '10' AND agglvl_code = '51'
    AND year = '2025'
)
SELECT 1 AS n, 'sum of month3_emplvl over the four quarters' AS what,
  CAST(sum(month3_emplvl) AS DOUBLE) AS value
FROM q
UNION ALL
SELECT 2, 'mean of the 12 monthly levels',
  sum(month1_emplvl + month2_emplvl + month3_emplvl) / 12.0
FROM q
UNION ALL
SELECT 3, 'December alone (month3_emplvl of Q4)', month3_emplvl FROM q WHERE qtr = '4'
UNION ALL
SELECT 4, 'published annual_avg_emplvl', annual_avg_emplvl FROM a
UNION ALL
SELECT 5, 'sum of total_qtrly_wages over the four quarters', sum(total_qtrly_wages) FROM q
UNION ALL
SELECT 6, 'published total_annual_wages', total_annual_wages FROM a
ORDER BY n
