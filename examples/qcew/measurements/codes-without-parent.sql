-- Industry codes with no code one character shorter in the industry list: what the probe on
-- industry_titles.parent counts and the relationship states as its bound. And how many of
-- them the quarterly rows use.
WITH orphans AS (
  SELECT s.industry_code FROM industry_titles AS s
  WHERE length(s.industry_code) > 2 AND NOT EXISTS (
    SELECT 1 FROM industry_titles AS t
    WHERE t.industry_code = substr(s.industry_code, 1, length(s.industry_code) - 1))
), used AS (
  SELECT DISTINCT industry_code FROM qtrly
)
SELECT 1 AS n, 'in the code list' AS codes_without_a_parent, count(*) AS codes,
  coalesce(sum(CASE WHEN industry_code LIKE '%-%' THEN 1 ELSE 0 END), 0) AS sector_ranges,
  coalesce(sum(CASE WHEN industry_code NOT LIKE '%-%' THEN 1 ELSE 0 END), 0) AS three_digit_codes
FROM orphans
UNION ALL
SELECT 2 AS n, 'of them in the quarterly rows' AS codes_without_a_parent, count(*) AS codes,
  coalesce(sum(CASE WHEN industry_code LIKE '%-%' THEN 1 ELSE 0 END), 0) AS sector_ranges,
  coalesce(sum(CASE WHEN industry_code NOT LIKE '%-%' THEN 1 ELSE 0 END), 0) AS three_digit_codes
FROM orphans WHERE industry_code IN (SELECT industry_code FROM used)
UNION ALL
SELECT 3 AS n, 'of them in no quarterly row' AS codes_without_a_parent, count(*) AS codes,
  coalesce(sum(CASE WHEN industry_code LIKE '%-%' THEN 1 ELSE 0 END), 0) AS sector_ranges,
  coalesce(sum(CASE WHEN industry_code NOT LIKE '%-%' THEN 1 ELSE 0 END), 0) AS three_digit_codes
FROM orphans WHERE industry_code NOT IN (SELECT industry_code FROM used)
ORDER BY n
