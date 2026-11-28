-- The counts of the two rollup probes on third-month employment against the counts for a
-- reader. A probe counts rows and knows withheld rows (N) only: parents_compared is every
-- parent row that is not withheld and has no withheld child, and a padding row (disclosure_code
-- '-') is among them, its value 0 equal to the sum 0 of its padding children. records and
-- padding_rows split that count; msa_padding_2025_q3_q4 are the padding parents at the MSA
-- levels 41 to 48 in 2025 Q3 and Q4 (F-0012). A reader's count takes records only:
-- exact_records are the disclosed parent records, with at least one child record, that equal
-- the sum of their disclosed children; exact_with_withheld_child are those among them that
-- have a withheld child all the same. exact_records = records + exact_with_withheld_child.
WITH pairs AS (
  SELECT 'county to state' AS hierarchy, p.area_fips, p.own_code, p.industry_code,
    p.size_code, p.year, p.qtr, p.agglvl_code, p.disclosure_code AS p_code,
    p.month3_emplvl AS p_emp, c.disclosure_code AS c_code, c.month3_emplvl AS c_emp
  FROM qtrly AS p
  JOIN qtrly AS c
    ON substr(c.area_fips, 1, 2) || '000' = p.area_fips AND substr(c.area_fips, 3, 3) <> '000'
    AND substr(c.area_fips, 1, 1) <= '9' AND c.own_code = p.own_code
    AND c.industry_code = p.industry_code AND c.size_code = p.size_code
    AND c.year = p.year AND c.qtr = p.qtr
  UNION ALL
  SELECT 'NAICS child to parent', p.area_fips, p.own_code, p.industry_code, p.size_code,
    p.year, p.qtr, p.agglvl_code, p.disclosure_code, p.month3_emplvl, c.disclosure_code,
    c.month3_emplvl
  FROM qtrly AS p
  JOIN qtrly AS c
    ON substr(c.industry_code, 1, length(c.industry_code) - 1) = p.industry_code
    AND length(c.industry_code) > 2 AND c.area_fips = p.area_fips AND c.own_code = p.own_code
    AND c.size_code = p.size_code AND c.year = p.year AND c.qtr = p.qtr
), parents AS (
  SELECT hierarchy, area_fips, own_code, industry_code, size_code, year, qtr,
    max(agglvl_code) AS agglvl_code, max(coalesce(p_code, '')) AS p_code,
    max(p_emp) AS p_emp,
    sum(CASE WHEN c_code = 'N' THEN 1 ELSE 0 END) AS withheld_children,
    sum(CASE WHEN c_code IS DISTINCT FROM '-' THEN 1 ELSE 0 END) AS child_records,
    sum(CASE WHEN c_code IS NULL THEN c_emp ELSE 0 END) AS s_emp
  FROM pairs
  GROUP BY hierarchy, area_fips, own_code, industry_code, size_code, year, qtr
)
SELECT hierarchy,
  sum(CASE WHEN p_code <> 'N' AND withheld_children = 0 THEN 1 ELSE 0 END)
    AS parents_compared,
  sum(CASE WHEN p_code = '' AND withheld_children = 0 THEN 1 ELSE 0 END) AS records,
  sum(CASE WHEN p_code = '-' AND withheld_children = 0 THEN 1 ELSE 0 END) AS padding_rows,
  sum(CASE WHEN p_code = '-' AND withheld_children = 0 AND agglvl_code BETWEEN '41' AND '48'
    AND year = '2025' AND qtr IN ('3', '4') THEN 1 ELSE 0 END) AS msa_padding_2025_q3_q4,
  sum(CASE WHEN p_code = '' AND child_records > 0 AND p_emp = s_emp AND withheld_children > 0
    THEN 1 ELSE 0 END) AS exact_with_withheld_child,
  sum(CASE WHEN p_code = '' AND child_records > 0 AND p_emp = s_emp THEN 1 ELSE 0 END)
    AS exact_records
FROM parents
GROUP BY hierarchy
ORDER BY hierarchy DESC
