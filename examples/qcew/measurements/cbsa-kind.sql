-- Every C area of the quarterly rows: its title in the area list, the kind the title names,
-- and the aggregation levels its rows have. The code has the same shape for both kinds.
SELECT q.area_fips, min(t.area_title) AS area_title,
  CASE WHEN min(t.area_title) LIKE '% MicroSA' THEN 'micro'
       WHEN min(t.area_title) LIKE '% MSA' THEN 'msa' ELSE 'other' END AS kind_from_title,
  string_agg(DISTINCT q.agglvl_code, ' ' ORDER BY q.agglvl_code) AS levels,
  count(*) AS row_count
FROM qtrly AS q
JOIN (SELECT DISTINCT area_fips, area_title FROM area_titles) AS t ON q.area_fips = t.area_fips
WHERE q.area_fips LIKE 'C%'
GROUP BY q.area_fips
ORDER BY q.area_fips
