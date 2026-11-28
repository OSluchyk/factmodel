-- The two disclosure flags of a row: disclosure_code for the levels of the period and
-- oty_disclosure_code for the over-the-year changes. Per table and pair of flags: rows, and
-- rows that hold a change other than 0 in employment (third month, or the annual average),
-- in total wages and in the establishment count.
SELECT 'qtrly' AS source_table, coalesce(disclosure_code, 'blank') AS disclosure_code,
  coalesce(oty_disclosure_code, 'blank') AS oty_disclosure_code,
  count(*) AS row_count,
  sum(CASE WHEN oty_month3_emplvl_chg <> 0 THEN 1 ELSE 0 END) AS employment_change_not_zero,
  sum(CASE WHEN oty_total_qtrly_wages_chg <> 0 THEN 1 ELSE 0 END) AS wage_change_not_zero,
  sum(CASE WHEN oty_qtrly_estabs_chg <> 0 THEN 1 ELSE 0 END) AS establishment_change_not_zero,
  sum(CASE WHEN oty_month3_emplvl_chg IS NULL OR oty_total_qtrly_wages_chg IS NULL
    THEN 1 ELSE 0 END) AS change_is_null
FROM qtrly
GROUP BY 2, 3
UNION ALL
SELECT 'annual', coalesce(disclosure_code, 'blank'), coalesce(oty_disclosure_code, 'blank'),
  count(*),
  sum(CASE WHEN oty_annual_avg_emplvl_chg <> 0 THEN 1 ELSE 0 END),
  sum(CASE WHEN oty_total_annual_wages_chg <> 0 THEN 1 ELSE 0 END),
  sum(CASE WHEN oty_annual_avg_estabs_chg <> 0 THEN 1 ELSE 0 END),
  sum(CASE WHEN oty_annual_avg_emplvl_chg IS NULL OR oty_total_annual_wages_chg IS NULL
    THEN 1 ELSE 0 END)
FROM annual
GROUP BY 2, 3
ORDER BY 1 DESC, 2, 3
