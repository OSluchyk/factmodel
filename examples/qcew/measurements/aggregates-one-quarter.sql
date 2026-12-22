-- One quarter, one level, one ownership (2025 Q1, counties by sector, private): what SUM, AVG,
-- MIN and COUNT of the third-month employment give on every row as stored, and on the rows
-- by disclosure code. The zeros of the withheld rows and of the rows without a record leave a
-- sum as it is, and move every other aggregate.
WITH cells AS (
  SELECT disclosure_code, month3_emplvl FROM qtrly
  WHERE year = '2025' AND qtr = '1' AND agglvl_code = '74' AND own_code = '5'
)
SELECT 1 AS n, 'every row as stored' AS rows_read, count(*) AS row_count,
  sum(month3_emplvl) AS sum_employment, round(avg(month3_emplvl), 1) AS avg_employment,
  min(month3_emplvl) AS min_employment
FROM cells
UNION ALL
SELECT 2, 'blank disclosure_code', count(*), sum(month3_emplvl),
  round(avg(month3_emplvl), 1), min(month3_emplvl)
FROM cells WHERE disclosure_code IS NULL
UNION ALL
SELECT 3, 'withheld (N)', count(*), sum(month3_emplvl), round(avg(month3_emplvl), 1),
  min(month3_emplvl)
FROM cells WHERE disclosure_code = 'N'
UNION ALL
SELECT 4, 'no record (-)', count(*), sum(month3_emplvl), round(avg(month3_emplvl), 1),
  min(month3_emplvl)
FROM cells WHERE disclosure_code = '-'
ORDER BY n
