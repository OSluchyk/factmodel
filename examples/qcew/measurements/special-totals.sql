-- The rows at the special levels 94, 95 and 96: own_code 8 (total government) and own_code 9
-- (total U.I. covered), all industries. Each is checked against the sum of the ownership
-- rows of the same area and quarter at level 11 or 51: 1, 2 and 3 for own_code 8, and 2, 3
-- and 5 for own_code 9. Third-month employment.
WITH special AS (
  SELECT s.agglvl_code, s.own_code, s.area_fips, s.year, s.qtr, s.disclosure_code,
    s.month3_emplvl,
    (SELECT sum(o.month3_emplvl) FROM qtrly AS o
     WHERE o.area_fips = s.area_fips AND o.year = s.year AND o.qtr = s.qtr
       AND o.industry_code = '10' AND o.agglvl_code IN ('11', '51')
       AND o.disclosure_code IS NULL
       AND ((s.own_code = '8' AND o.own_code IN ('1', '2', '3'))
         OR (s.own_code = '9' AND o.own_code IN ('2', '3', '5')))) AS sum_of_parts
  FROM qtrly AS s
  WHERE s.agglvl_code >= '90'
)
SELECT special.agglvl_code, t.agglvl_title, special.own_code,
  count(DISTINCT special.area_fips) AS areas, count(*) AS row_count,
  sum(CASE WHEN special.disclosure_code IS NULL THEN 1 ELSE 0 END) AS disclosed,
  sum(CASE WHEN special.month3_emplvl = special.sum_of_parts THEN 1 ELSE 0 END)
    AS equal_to_sum_of_parts
FROM special
JOIN agglevel_titles AS t ON special.agglvl_code = t.agglvl_code
GROUP BY special.agglvl_code, t.agglvl_title, special.own_code
ORDER BY special.agglvl_code, special.own_code
