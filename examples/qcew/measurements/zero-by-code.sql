-- Quarterly rows that hold 0 in all three monthly levels and in wages, by disclosure code and
-- by whether the row reports an establishment, with the range of that count. A 0 in the file
-- is a published 0 on a blank row with an establishment, a withheld value on an N row, and no
-- record on a '-' row. See zero-blank-without-establishments for the blank rows without one.
SELECT coalesce(disclosure_code, 'blank') AS disclosure_code,
  CASE WHEN qtrly_estabs > 0 THEN 'establishments > 0' ELSE 'establishments = 0' END
    AS establishments,
  count(*) AS row_count, min(qtrly_estabs) AS establishments_min,
  max(qtrly_estabs) AS establishments_max
FROM qtrly
WHERE month1_emplvl = 0 AND month2_emplvl = 0 AND month3_emplvl = 0 AND total_qtrly_wages = 0
GROUP BY 1, 2
ORDER BY 1, 2
