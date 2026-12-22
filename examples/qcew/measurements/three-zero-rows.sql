-- Three published rows of one cell that hold 0 in employment, one per disclosure code: New
-- Castle County, Delaware, private, NAICS 99 (unclassified), 2025. The first is no record for
-- the quarter, the second is a record with 1 establishment and no employment, the third is a
-- record BLS withheld, with 4 establishments. The fourth row of the year, Q3, holds
-- employment above 0 and is left out.
SELECT area_fips, own_code, industry_code, agglvl_code, year, qtr,
  coalesce(disclosure_code, 'blank') AS disclosure_code, qtrly_estabs, month1_emplvl,
  month2_emplvl, month3_emplvl, total_qtrly_wages,
  CASE disclosure_code WHEN '-' THEN 'no record for the quarter' WHEN 'N' THEN 'withheld'
    ELSE 'a published 0' END AS the_zero_is
FROM qtrly
WHERE area_fips = '10003' AND own_code = '5' AND industry_code = '99' AND agglvl_code = '74'
  AND year = '2025' AND month1_emplvl + month2_emplvl + month3_emplvl = 0
ORDER BY qtr
