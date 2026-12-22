-- Average weekly wage of a state cell of 2025 from its county rows, two ways: the plain
-- average of the county rows' published avg_wkly_wage, against the documented formula over
-- the same rows (summed wages over the summed mean of the three monthly levels, over 13).
-- A cell is a state, ownership, industry and quarter with a disclosed state row, at least two
-- county records, no withheld county, and employment and wages above 0; a '-' county row is
-- no record and is left out.
-- The error is the distance of the plain average from the formula, in percent of the formula.
WITH cells AS (
  SELECT c.own_code, c.industry_code, c.qtr, substr(c.area_fips, 1, 2) AS state,
    count(*) AS counties,
    sum(CASE WHEN c.disclosure_code = 'N' THEN 1 ELSE 0 END) AS withheld,
    avg(c.avg_wkly_wage) AS average_of_rows, sum(c.total_qtrly_wages) AS wages,
    sum(c.month1_emplvl + c.month2_emplvl + c.month3_emplvl) / 3.0 AS employment
  FROM qtrly AS c
  JOIN qtrly AS p
    ON p.area_fips = substr(c.area_fips, 1, 2) || '000' AND p.own_code = c.own_code
    AND p.industry_code = c.industry_code AND p.size_code = c.size_code
    AND p.year = c.year AND p.qtr = c.qtr
  WHERE c.year = '2025' AND substr(c.area_fips, 3, 3) <> '000'
    AND substr(c.area_fips, 1, 1) <= '9' AND c.disclosure_code IS DISTINCT FROM '-'
    AND p.disclosure_code IS NULL
  GROUP BY 1, 2, 3, 4
), errors AS (
  SELECT 100.0 * abs(average_of_rows - wages / employment / 13) / (wages / employment / 13)
    AS error_pct
  FROM cells
  WHERE withheld = 0 AND counties >= 2 AND employment > 0 AND wages > 0
)
SELECT count(*) AS cells, round(median(error_pct), 1) AS error_pct_median,
  round(max(error_pct), 1) AS error_pct_max,
  sum(CASE WHEN error_pct > 10 THEN 1 ELSE 0 END) AS cells_above_10_pct,
  round(100.0 * sum(CASE WHEN error_pct > 10 THEN 1 ELSE 0 END) / count(*), 1)
    AS share_above_10_pct
FROM errors
