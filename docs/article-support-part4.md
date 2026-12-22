# Article support: Part 4 on the QCEW example

The commands and outputs Part 4 of the article shows, copied from `examples/qcew` so that the
article and the repository cannot drift. One block per article section; each section ends with
the files it was taken from. The rows are the BLS QCEW open data slices read on 2026-11-28, the
same read as on the Part 3 page (`examples/qcew/sources/SOURCES.md` lists every URL with its
checksum): Delaware, Maryland, their counties, the metropolitan and micropolitan areas around
them and the U.S. total, 2024 and 2025. The queries and the requests of this page were run on
those rows on 2026-12-22. Every measurement is a query file under
`examples/qcew/measurements/` with its output beside it. The requests are the lines of
`examples/qcew/scripts/part4.sh`; its output is kept as
`examples/qcew/measurements/run-part4.log`, and the output of the same requests on the
consumer of tag `v0.3.2` as `examples/qcew/measurements/run-part4-before.log`.
`tests/docs/test_article_support_part4.py` checks every block against its file, compiles
every request again and compares the SQL with the kept run, and runs every measurement command
of this page on the seeded tables. Numbers in the text of this page are written with a
thousands separator; each is in a committed file of the example.

This page describes the repository after decision D-038 (schemas 2.6.0). Where it says
"before", the output is that of tag `v0.3.2`, the tag of the Part 3 page. The page is not in
the site navigation and nothing links to it.

The words of the page. A **cell** is one key of the quarterly file: an area, an ownership, an
industry and a quarter. `disclosure_code` is the code of the row: blank for a published
record, `N` for a record BLS withheld, `-` for a row that is no record. The **consumer** is
`examples/qcew/consumers/measure-sql/compile.py`: plain code that turns a request into SQL or
refuses it. It is not an agent, and nothing on this page tests one.

## 1. Three zeros

One cell of the file, New Castle County, Delaware, private, NAICS 99 (unclassified), in 2025.
Three of its four rows hold 0 in employment, and each 0 means something else:

```bash
uv run python examples/qcew/scripts/measure.py three-zero-rows
```

```sql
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
```

```text
area_fips | own_code | industry_code | agglvl_code | year | qtr | disclosure_code | qtrly_estabs | month1_emplvl | month2_emplvl | month3_emplvl | total_qtrly_wages | the_zero_is
----------+----------+---------------+-------------+------+-----+-----------------+--------------+---------------+---------------+---------------+-------------------+--------------------------
10003     | 5        | 99            | 74          | 2025 | 1   | -               |            0 |             0 |             0 |             0 |                 0 | no record for the quarter
10003     | 5        | 99            | 74          | 2025 | 2   | blank           |            1 |             0 |             0 |             0 |                 0 | a published 0
10003     | 5        | 99            | 74          | 2025 | 4   | N               |            4 |             0 |             0 |             0 |                 0 | withheld
```

The whole file, by the same split. A row that holds 0 in all three months and in wages is a
`-` row, an `N` row or a blank row:

```bash
uv run python examples/qcew/scripts/measure.py zero-by-code
```

```sql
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
```

```text
disclosure_code | establishments     | row_count | establishments_min | establishments_max
----------------+--------------------+-----------+--------------------+-------------------
-               | establishments = 0 |     27924 |                  0 |                  0
N               | establishments > 0 |    250155 |                  1 |              51867
blank           | establishments = 0 |        30 |                  0 |                  0
blank           | establishments > 0 |       860 |                  1 |                 14
```

All 27,924 `-` rows hold 0 establishments. All 250,155 `N` rows hold a count of establishments,
from 1 to 51,867: BLS withholds employment and wages and publishes the count. 890 blank rows
hold the zeros too: 860 of them with 1 to 14 establishments, which is a published 0, and 30
with none.

The 30 rows carry every number of a `-` row and a blank code. The same keys in the other
quarters:

```bash
uv run python examples/qcew/scripts/measure.py zero-blank-without-establishments
```

```sql
-- The blank rows of zero-by-code that report no establishment: every number on them is 0, as
-- on a '-' row, and the code is blank. Where they are, and what the same keys carry in every
-- quarter of the two years: a row per period and code, with the rows that report an
-- establishment.
WITH odd AS (
  SELECT area_fips, own_code, industry_code, size_code, year, qtr
  FROM qtrly
  WHERE disclosure_code IS NULL AND qtrly_estabs = 0 AND month1_emplvl = 0
    AND month2_emplvl = 0 AND month3_emplvl = 0 AND total_qtrly_wages = 0
)
SELECT q.year, q.qtr, coalesce(q.disclosure_code, 'blank') AS disclosure_code,
  count(*) AS rows_of_these_keys,
  sum(CASE WHEN o.qtr IS NOT NULL THEN 1 ELSE 0 END) AS blank_and_all_zero,
  sum(CASE WHEN q.qtrly_estabs > 0 THEN 1 ELSE 0 END) AS with_establishments,
  min(q.agglvl_code) AS agglvl_code_min, max(q.agglvl_code) AS agglvl_code_max,
  count(DISTINCT q.area_fips) AS areas
FROM qtrly AS q
JOIN (SELECT DISTINCT area_fips, own_code, industry_code, size_code FROM odd) AS k
  ON q.area_fips = k.area_fips AND q.own_code = k.own_code
  AND q.industry_code = k.industry_code AND q.size_code = k.size_code
LEFT JOIN odd AS o
  ON q.area_fips = o.area_fips AND q.own_code = o.own_code
  AND q.industry_code = o.industry_code AND q.size_code = o.size_code
  AND q.year = o.year AND q.qtr = o.qtr
GROUP BY 1, 2, 3
ORDER BY 1, 2, 3
```

```text
year | qtr | disclosure_code | rows_of_these_keys | blank_and_all_zero | with_establishments | agglvl_code_min | agglvl_code_max | areas
-----+-----+-----------------+--------------------+--------------------+---------------------+-----------------+-----------------+------
2024 | 1   | N               |                 10 |                  0 |                  10 | 46              | 48              |     4
2024 | 2   | -               |                  3 |                  0 |                   0 | 48              | 48              |     2
2024 | 2   | N               |                  7 |                  0 |                   7 | 46              | 48              |     3
2024 | 3   | -               |                  3 |                  0 |                   0 | 48              | 48              |     2
2024 | 3   | N               |                  7 |                  0 |                   7 | 46              | 48              |     3
2024 | 4   | -               |                  7 |                  0 |                   0 | 46              | 48              |     3
2024 | 4   | N               |                  3 |                  0 |                   3 | 46              | 48              |     1
2025 | 1   | blank           |                 30 |                 30 |                   0 | 45              | 48              |     7
2025 | 2   | N               |                 30 |                  0 |                  30 | 45              | 48              |     7
2025 | 3   | -               |                 30 |                  0 |                   0 | 45              | 48              |     7
2025 | 4   | -               |                 30 |                  0 |                   0 | 45              | 48              |     7
```

All 30 are rows of 2025 Q1 at the MSA levels 45 to 48, in 7 areas. The same 30 keys are
withheld in 2025 Q2 and `-` rows in 2025 Q3 and Q4. They read as rows without a record that
lack the mark. That is an inference from the rows: the cause is not known, and no BLS page
read says it (finding F-0014).

From: `examples/qcew/measurements/three-zero-rows.sql`, `examples/qcew/measurements/three-zero-rows.txt`, `examples/qcew/measurements/zero-by-code.sql`, `examples/qcew/measurements/zero-by-code.txt`, `examples/qcew/measurements/zero-blank-without-establishments.sql`, `examples/qcew/measurements/zero-blank-without-establishments.txt`, `examples/qcew/registers/findings/F-0014.yaml`.

## 2. The code list

The model holds the code list as its own object: the values of the field, with the documents
they were read from. The BLS file layouts list blank and `N`. The dash is defined on the BLS
Questions and Answers page, question 13; that record has the status `inferred`, read by an
agent and not yet opened by the owner.

```yaml
- name: disclosure_code
  type: VARCHAR
  nullable: true
  meaning: Blank (NULL when loaded) when disclosed, N when not disclosed, '-' when the cell does not exist in this quarter (a placeholder row, no record). The file layouts list blank and N; the BLS Questions and Answers page, question 13, defines the dash (F-0002).
  values:
  - N
  - '-'
```

A list on a field is a claim a probe can compare with the rows. The generated `value_set`
probe counts the values outside the list:

```yaml
probe_kind: value_set
entity: qtrly
fact: qtrly.disclosure_code
expected:
  outside_values:
    max: 0
  outside_rows:
    max: 0
```

Its result on the published rows, two values and none outside the list:

```text
{"probe": "value-set-qtrly-disclosure-code", "measurement": {"distinct_values": 2, "outside_values": 0, "outside_rows": 0}}
```

The list says which codes exist. It does not say why a row carries one. The `-` rows have two
causes:

```bash
uv run python examples/qcew/scripts/measure.py dash-by-cause
```

```sql
-- The '-' rows by cause: the MSA levels 41 to 48 in 2025 Q3 and Q4, which BLS no longer
-- publishes below the total (F-0012), and every other '-' row, a key padded to four quarters
-- (F-0006). With the rows that report an establishment, and the levels and areas they are at.
SELECT
  CASE WHEN agglvl_code BETWEEN '41' AND '48' AND year = '2025' AND qtr IN ('3', '4')
    THEN '1 MSA levels 41 to 48, 2025 Q3 and Q4' ELSE '2 every other level and quarter' END
    AS cause,
  count(*) AS row_count,
  sum(CASE WHEN qtrly_estabs > 0 THEN 1 ELSE 0 END) AS with_establishments,
  count(DISTINCT agglvl_code) AS levels, count(DISTINCT area_fips) AS areas
FROM qtrly
WHERE disclosure_code = '-'
GROUP BY 1
ORDER BY 1
```

```text
cause                                 | row_count | with_establishments | levels | areas
--------------------------------------+-----------+---------------------+--------+------
1 MSA levels 41 to 48, 2025 Q3 and Q4 |     22318 |                   0 |      8 |     7
2 every other level and quarter       |      5606 |                   0 |     22 |    39
```

22,318 of the 27,924 `-` rows are the MSA levels 41 to 48 in 2025 Q3 and Q4, which BLS no
longer publishes below the total (F-0012). The other 5,606 are keys padded to four quarters
at levels that still hold records (F-0006). No `-` row holds an establishment.

The layer names each code as a concept with a predicate, so that a measure can refer to it:

```yaml
- id: suppressed
  meaning: Quarterly cells withheld by BLS; counted by suppressed_cells, never summed.
  predicate: qtrly.disclosure_code = 'N'
- id: no_record
  meaning: >-
    Quarterly rows that are no record: '-' marks a cell that does not exist for the quarter
    and pads its key to four quarters (F-0002, F-0006). Every number on the row holds 0, the
    count of establishments too; counted by no_record_cells, never read as a value. 30 rows
    of 2025 Q1 hold the same zeros under a blank code; this concept does not name them
    (F-0014).
  predicate: qtrly.disclosure_code = '-'
  evidence: [ev-doc-dash-qa, ev-measure-suppressed-zero-2026-11-28]
```

What a code means for a number is not in the list and not in the concept. It differs by
measure, and section 3 shows where it is written.

From: `examples/qcew/physical/entities/qtrly.yaml`, `examples/qcew/probes/value-set-qtrly-disclosure-code.yaml`, `examples/qcew/probes/results/qcew-duckdb-real@2026-11-28.jsonl`, `examples/qcew/measurements/dash-by-cause.sql`, `examples/qcew/measurements/dash-by-cause.txt`, `examples/qcew/semantic/employment-wages/layer.yaml`, `examples/qcew/evidence/documents.yaml`.

## 3. One code and two measures: before and after

Before, at tag `v0.3.2`. The layer had one required filter for the whole entity,
`disclosure_code IS NULL`, and a measure could switch it off. Employment kept the filter. The
count of establishments switched it off, because the count is published on an `N` row. The
cell of section 1 in its first quarter, a `-` row, asked for both measures:

```bash
python3 examples/qcew/scripts/ask_before.py v0.3.2 new-castle-unclassified-2025q1
```

```text
tag:       v0.3.2
request:   measure employment_month3, area 10003, industry 99, ownership 5, year 2025, qtr 1
sql:       SELECT (SELECT SUM(qtrly.month3_emplvl) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '74' AND qtrly.disclosure_code IS NULL) AS value, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '74') AS suppressed_cells
columns:   value, suppressed_cells
answer:    [(None, 0)]
```

```bash
python3 examples/qcew/scripts/ask_before.py v0.3.2 new-castle-unclassified-establishments-2025q1
```

```text
tag:       v0.3.2
request:   measure establishments, area 10003, industry 99, ownership 5, year 2025, qtr 1
sql:       SELECT (SELECT SUM(qtrly.qtrly_estabs) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '74') AS value
columns:   value
answer:    [(0,)]
```

Employment comes back as no value with 0 withheld cells, and nothing says why. The count of
establishments comes back as 0, a number, for a cell that has no record. The same cell in its
fourth quarter, an `N` row:

```bash
python3 examples/qcew/scripts/ask_before.py v0.3.2 new-castle-unclassified-2025q4
```

```text
tag:       v0.3.2
request:   measure employment_month3, area 10003, industry 99, ownership 5, year 2025, qtr 4
sql:       SELECT (SELECT SUM(qtrly.month3_emplvl) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '4' AND qtrly.agglvl_code = '74' AND qtrly.disclosure_code IS NULL) AS value, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '4' AND qtrly.agglvl_code = '74') AS suppressed_cells
columns:   value, suppressed_cells
answer:    [(None, 1)]
```

```bash
python3 examples/qcew/scripts/ask_before.py v0.3.2 new-castle-unclassified-establishments-2025q4
```

```text
tag:       v0.3.2
request:   measure establishments, area 10003, industry 99, ownership 5, year 2025, qtr 4
sql:       SELECT (SELECT SUM(qtrly.qtrly_estabs) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '4' AND qtrly.agglvl_code = '74') AS value
columns:   value
answer:    [(4,)]
```

Here both answers are right: no value and 1 withheld cell, and a count of 4. So one switch per
measure fits the `N` code and not the `-` code. A cell with no row at all gave no value and
no count. The request is written out, coal mining in Kent County, because the corpus holds no
item whose reference reads no row:

```bash
python3 examples/qcew/scripts/ask_before.py v0.3.2 --request measure=employment_month3 area=10001 industry=2121 ownership=5 year=2025 qtr=1
```

```text
tag:       v0.3.2
request:   measure employment_month3, area 10001, industry 2121, ownership 5, year 2025, qtr 1
sql:       SELECT (SELECT SUM(qtrly.month3_emplvl) FROM qtrly WHERE qtrly.area_fips = '10001' AND qtrly.industry_code = '2121' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '76' AND qtrly.disclosure_code IS NULL) AS value, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10001' AND qtrly.industry_code = '2121' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '76') AS suppressed_cells
columns:   value, suppressed_cells
answer:    [(None, None)]
```

After (decision D-038). The rule is on the measure: a list of concepts whose rows give the
measure no value, each with the measure that counts those rows. The count of establishments
names the `-` rows only:

```yaml
- id: establishments
  meaning: >-
    Establishments in the quarter; filled even on suppressed rows (F-0003), so every cell
    counts as stored, in a single cell and in a breakdown alike.
  expression: qtrly.qtrly_estabs
  aggregation: sum
  grain: {entity: qtrly, fields: [area_fips, own_code, industry_code, size_code, year, qtr]}
  time: {field: qtrly.qtr, granularity: quarter}
  suppressed: include
  non_additive_over: [year, qtr]
  no_value_when:
  - {concept: no_record, companion: no_record_cells}
```

```yaml
- id: no_record_cells
  meaning: >-
    Quarterly rows in the selection that are no record ('-'); reported next to every
    quarterly measure, so a cell that does not exist is never read as a 0.
  expression: CASE WHEN qtrly.disclosure_code = '-' THEN 1 ELSE 0 END
  aggregation: sum
  grain: {entity: qtrly, fields: [area_fips, own_code, industry_code, size_code, year, qtr]}
  suppressed: include
```

The same four requests. The answer is the value and one counter per rule, and no status
column:

```bash
python3 examples/qcew/scripts/ask.py new-castle-unclassified-2025q1
```

```text
request:   measure employment_month3, area 10003, industry 99, ownership 5, year 2025, qtr 1
sql:       SELECT (SELECT SUM(qtrly.month3_emplvl) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '74' AND CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 0 ELSE 1 END = 1) AS value, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '74') AS suppressed_cells, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '74') AS no_record_cells
columns:   value, suppressed_cells, no_record_cells
answer:    [(None, 0, 1)]
reference: [(None, 0, 1)]
same:      yes
```

```bash
python3 examples/qcew/scripts/ask.py new-castle-unclassified-establishments-2025q1
```

```text
request:   measure establishments, area 10003, industry 99, ownership 5, year 2025, qtr 1
sql:       SELECT (SELECT SUM(qtrly.qtrly_estabs) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '74' AND CASE WHEN qtrly.disclosure_code = '-' THEN 0 ELSE 1 END = 1) AS value, (SELECT SUM(CASE WHEN qtrly.disclosure_code = '-' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '74') AS no_record_cells
columns:   value, no_record_cells
answer:    [(None, 1)]
reference: [(None, 1)]
same:      yes
```

```bash
python3 examples/qcew/scripts/ask.py new-castle-unclassified-2025q4
```

```text
request:   measure employment_month3, area 10003, industry 99, ownership 5, year 2025, qtr 4
sql:       SELECT (SELECT SUM(qtrly.month3_emplvl) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '4' AND qtrly.agglvl_code = '74' AND CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 0 ELSE 1 END = 1) AS value, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '4' AND qtrly.agglvl_code = '74') AS suppressed_cells, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '4' AND qtrly.agglvl_code = '74') AS no_record_cells
columns:   value, suppressed_cells, no_record_cells
answer:    [(None, 1, 0)]
reference: [(None, 1, 0)]
same:      yes
```

```bash
python3 examples/qcew/scripts/ask.py new-castle-unclassified-establishments-2025q4
```

```text
request:   measure establishments, area 10003, industry 99, ownership 5, year 2025, qtr 4
sql:       SELECT (SELECT SUM(qtrly.qtrly_estabs) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '4' AND qtrly.agglvl_code = '74' AND CASE WHEN qtrly.disclosure_code = '-' THEN 0 ELSE 1 END = 1) AS value, (SELECT SUM(CASE WHEN qtrly.disclosure_code = '-' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '4' AND qtrly.agglvl_code = '74') AS no_record_cells
columns:   value, no_record_cells
answer:    [(4, 0)]
reference: [(4, 0)]
same:      yes
```

The `-` row gives no value for both measures and 1 in `no_record_cells`. The `N` row gives no
employment and 1 in `suppressed_cells`, and its count of establishments is 4. The second
quarter of the cell is a published 0, and the answer is a value:

```bash
python3 examples/qcew/scripts/ask.py new-castle-unclassified-2025q2
```

```text
request:   measure employment_month3, area 10003, industry 99, ownership 5, year 2025, qtr 2
sql:       SELECT (SELECT SUM(qtrly.month3_emplvl) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '2' AND qtrly.agglvl_code = '74' AND CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 0 ELSE 1 END = 1) AS value, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '2' AND qtrly.agglvl_code = '74') AS suppressed_cells, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '2' AND qtrly.agglvl_code = '74') AS no_record_cells
columns:   value, suppressed_cells, no_record_cells
answer:    [(0, 0, 0)]
reference: [(0, 0, 0)]
same:      yes
```

A cell with no row at all gives NULL in every column, the counters too. So no row differs from
a `-` row, which is counted:

```bash
python3 examples/qcew/scripts/ask.py --request measure=employment_month3 area=10001 industry=2121 ownership=5 year=2025 qtr=1
```

```text
request:   measure employment_month3, area 10001, industry 2121, ownership 5, year 2025, qtr 1
sql:       SELECT (SELECT SUM(qtrly.month3_emplvl) FROM qtrly WHERE qtrly.area_fips = '10001' AND qtrly.industry_code = '2121' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '76' AND CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 0 ELSE 1 END = 1) AS value, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10001' AND qtrly.industry_code = '2121' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '76') AS suppressed_cells, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10001' AND qtrly.industry_code = '2121' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '76') AS no_record_cells
columns:   value, suppressed_cells, no_record_cells
answer:    [(None, None, None)]
```

A measure can carry more than two rules. The change over the year has its own flag on the row,
so it has a third rule and a third counter:

```yaml
- id: oty_employment_change
  meaning: >-
    Change in third-month employment against the same quarter a year earlier. BLS withholds
    the change on more cells than the level (F-0013), so the measure applies disclosed_oty
    and reports suppressed_oty_cells; a withheld change is no value, never 0.
  expression: qtrly.oty_month3_emplvl_chg
  aggregation: sum
  grain: {entity: qtrly, fields: [area_fips, own_code, industry_code, size_code, year, qtr]}
  time: {field: qtrly.qtr, granularity: quarter}
  suppressed: exclude
  companion: suppressed_oty_cells
  non_additive_over: [year, qtr]
  no_value_when:
  - {concept: suppressed, companion: suppressed_cells}
  - {concept: no_record, companion: no_record_cells}
  - {concept: suppressed_oty, companion: suppressed_oty_cells}
```

```bash
python3 examples/qcew/scripts/ask.py de-private-unclassified-oty-2025q1
```

```text
request:   measure oty_employment_change, area 10000, industry 99, ownership 5, year 2025, qtr 1
sql:       SELECT (SELECT SUM(qtrly.oty_month3_emplvl_chg) FROM qtrly WHERE qtrly.area_fips = '10000' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '54' AND CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 0 WHEN qtrly.oty_disclosure_code = 'N' AND qtrly.disclosure_code IS NULL THEN 0 ELSE 1 END = 1) AS value, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10000' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '54') AS suppressed_cells, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10000' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '54') AS no_record_cells, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 0 WHEN qtrly.oty_disclosure_code = 'N' AND qtrly.disclosure_code IS NULL THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10000' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '54') AS suppressed_oty_cells
columns:   value, suppressed_cells, no_record_cells, suppressed_oty_cells
answer:    [(None, 0, 0, 1)]
reference: [(None, 0, 0, 1)]
same:      yes
```

From: `examples/qcew/measurements/run-part4-before.log`, `examples/qcew/measurements/run-part4.log`, `examples/qcew/semantic/employment-wages/layer.yaml`.

## 4. What may be added

A quarter of employment is a level, a count at a point in time. A quarter of wages is a flow.
Delaware, private, all industries, 2025:

```bash
uv run python examples/qcew/scripts/measure.py year-sum-de-private
```

```sql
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
```

```text
n | what                                            |       value
--+-------------------------------------------------+------------
1 | sum of month3_emplvl over the four quarters     |     1650890
2 | mean of the 12 monthly levels                   |      412488
3 | December alone (month3_emplvl of Q4)            |      412591
4 | published annual_avg_emplvl                     |      412488
5 | sum of total_qtrly_wages over the four quarters | 31275073069
6 | published total_annual_wages                    | 31275073069
```

The third-month levels of the four quarters add up to 1,650,890, which counts the same jobs
four times. The level of the year is the mean of the 12 monthly levels, 412,488, and BLS
publishes it as the annual average. December alone is 412,591. Wages do add up: the four
quarters give 31,275,073,069, the published annual wages.

Within one quarter the zeros change every aggregate except the sum. Counties by sector,
private, 2025 Q1:

```bash
uv run python examples/qcew/scripts/measure.py aggregates-one-quarter
```

```sql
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
```

```text
n | rows_read             | row_count | sum_employment | avg_employment | min_employment
--+-----------------------+-----------+----------------+----------------+---------------
1 | every row as stored   |       567 |        2470484 |         4357.1 |              0
2 | blank disclosure_code |       404 |        2470484 |         6115.1 |              0
3 | withheld (N)          |       156 |              0 |              0 |              0
4 | no record (-)         |         7 |              0 |              0 |              0
```

The sum is 2,470,484 with or without the 156 withheld rows and the 7 rows without a record,
because they hold 0. The average is 4357.1 over the 567 rows as stored and 6115.1 over the 404
blank rows, and the minimum is 0 either way, because a published 0 exists too.

The layer says which measures are not summed over time. The key is on the level and not on
the flow:

```yaml
- id: employment_avg
  meaning: Average employment over the three months of the quarter.
  expression: (qtrly.month1_emplvl + qtrly.month2_emplvl + qtrly.month3_emplvl) / 3.0
  aggregation: sum
  grain: {entity: qtrly, fields: [area_fips, own_code, industry_code, size_code, year, qtr]}
  time: {field: qtrly.qtr, granularity: quarter}
  suppressed: exclude
  companion: suppressed_cells
  non_additive_over: [year, qtr]
  no_value_when:
  - {concept: suppressed, companion: suppressed_cells}
  - {concept: no_record, companion: no_record_cells}
```

```yaml
- id: total_wages
  meaning: >-
    Total wages paid in the quarter. Wages are a flow: they add up over quarters, and the four
    quarters of a year give the annual wages.
  expression: qtrly.total_qtrly_wages
  aggregation: sum
  grain: {entity: qtrly, fields: [area_fips, own_code, industry_code, size_code, year, qtr]}
  time: {field: qtrly.qtr, granularity: quarter}
  suppressed: exclude
  companion: suppressed_cells
  no_value_when:
  - {concept: suppressed, companion: suppressed_cells}
  - {concept: no_record, companion: no_record_cells}
```

A request may name several quarters of one year. Wages are summed:

```bash
python3 examples/qcew/scripts/ask.py de-private-wages-2025
```

```text
request:   measure total_wages, area 10000, industry 10, ownership 5, year 2025, qtrs ['1', '2', '3', '4']
sql:       SELECT (SELECT SUM(qtrly.total_qtrly_wages) FROM qtrly WHERE qtrly.area_fips = '10000' AND qtrly.industry_code = '10' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr IN ('1', '2', '3', '4') AND qtrly.agglvl_code = '51' AND CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 0 ELSE 1 END = 1) AS value, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10000' AND qtrly.industry_code = '10' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr IN ('1', '2', '3', '4') AND qtrly.agglvl_code = '51') AS suppressed_cells, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10000' AND qtrly.industry_code = '10' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr IN ('1', '2', '3', '4') AND qtrly.agglvl_code = '51') AS no_record_cells
columns:   value, suppressed_cells, no_record_cells
answer:    [(31275073069, 0, 0)]
reference: [(31275073069, 0, 0)]
same:      yes
```

A formula of aggregates is computed again from its summed parts, so the weekly wage of the
year needs no ban:

```yaml
- id: avg_weekly_wage
  meaning: >-
    Average weekly wage by the documented formula: wages over the mean of the three monthly
    levels, over 13, from summed levels; never an average of avg_wkly_wage (H-0002). Over
    several quarters the formula is computed again from the summed wages and the summed
    quarterly averages, so it carries no non_additive_over.
  expression: >-
    SUM(qtrly.total_qtrly_wages) / SUM((qtrly.month1_emplvl + qtrly.month2_emplvl +
    qtrly.month3_emplvl) / 3.0) / 13
  aggregation: none
  grain: {entity: qtrly, fields: [area_fips, own_code, industry_code, size_code, year, qtr]}
  time: {field: qtrly.qtr, granularity: quarter}
  formula_source: ev-doc-m1
  hazards: [H-0002]
  suppressed: exclude
  companion: suppressed_cells
  no_value_when:
  - {concept: suppressed, companion: suppressed_cells}
  - {concept: no_record, companion: no_record_cells}
```

```bash
python3 examples/qcew/scripts/ask.py de-private-weekly-wage-2025
```

```text
request:   measure avg_weekly_wage, area 10000, industry 10, ownership 5, year 2025, qtrs ['1', '2', '3', '4']
sql:       SELECT (SELECT SUM(qtrly.total_qtrly_wages) / SUM((qtrly.month1_emplvl + qtrly.month2_emplvl + qtrly.month3_emplvl) / 3.0) / 13 FROM qtrly WHERE qtrly.area_fips = '10000' AND qtrly.industry_code = '10' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr IN ('1', '2', '3', '4') AND qtrly.agglvl_code = '51' AND CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 0 ELSE 1 END = 1) AS value, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10000' AND qtrly.industry_code = '10' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr IN ('1', '2', '3', '4') AND qtrly.agglvl_code = '51') AS suppressed_cells, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10000' AND qtrly.industry_code = '10' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr IN ('1', '2', '3', '4') AND qtrly.agglvl_code = '51') AS no_record_cells
columns:   value, suppressed_cells, no_record_cells
answer:    [(1458.0877816212462, 0, 0)]
reference: [(1458.0877816212462, 0, 0)]
same:      yes
```

The value beside a counter above 0 is the aggregate of the rows that have a value, not of the
selection. The cell of section 1 over its four quarters has one withheld row and one row
without a record:

```bash
python3 examples/qcew/scripts/ask.py new-castle-unclassified-wages-2025
```

```text
request:   measure total_wages, area 10003, industry 99, ownership 5, year 2025, qtrs ['1', '2', '3', '4']
sql:       SELECT (SELECT SUM(qtrly.total_qtrly_wages) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr IN ('1', '2', '3', '4') AND qtrly.agglvl_code = '74' AND CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 0 ELSE 1 END = 1) AS value, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr IN ('1', '2', '3', '4') AND qtrly.agglvl_code = '74') AS suppressed_cells, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10003' AND qtrly.industry_code = '99' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr IN ('1', '2', '3', '4') AND qtrly.agglvl_code = '74') AS no_record_cells
columns:   value, suppressed_cells, no_record_cells
answer:    [(47500, 1, 1)]
reference: [(47500, 1, 1)]
same:      yes
```

A plain average of the published weekly wage is not that formula. For the state cells of
2025 with no withheld county, the plain average of the county rows against the formula over
the same rows:

```bash
uv run python examples/qcew/scripts/measure.py weekly-wage-average-vs-formula
```

```sql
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
```

```text
cells | error_pct_median | error_pct_max | cells_above_10_pct | share_above_10_pct
------+------------------+---------------+--------------------+-------------------
 2017 |              6.6 |         157.4 |                715 |               35.4
```

Of 2,017 cells the median error is 6.6 percent and the largest 157.4 percent; 715 cells, 35.4
percent, are off by more than 10 percent.

From: `examples/qcew/measurements/year-sum-de-private.sql`, `examples/qcew/measurements/year-sum-de-private.txt`, `examples/qcew/measurements/aggregates-one-quarter.sql`, `examples/qcew/measurements/aggregates-one-quarter.txt`, `examples/qcew/measurements/weekly-wage-average-vs-formula.sql`, `examples/qcew/measurements/weekly-wage-average-vs-formula.txt`, `examples/qcew/measurements/run-part4.log`, `examples/qcew/semantic/employment-wages/layer.yaml`.

## 5. One full measure with three requests

Employment in the third month of the quarter, with both keys of D-038. The keys `suppressed`
and `companion` are the older ones and stay valid; where a measure has rules, the rules are
what the consumer applies.

```yaml
- id: employment_month3
  meaning: Employment in the third month of the quarter.
  expression: qtrly.month3_emplvl
  aggregation: sum
  grain: {entity: qtrly, fields: [area_fips, own_code, industry_code, size_code, year, qtr]}
  time: {field: qtrly.qtr, granularity: quarter}
  suppressed: exclude
  companion: suppressed_cells
  rollups:
  - {hierarchy: area_titles.in-state, field: area_fips, suppressed: suppressed}
  - {hierarchy: industry_titles.parent, field: industry_code, suppressed: suppressed}
  non_additive_over: [year, qtr]
  no_value_when:
  - {concept: suppressed, companion: suppressed_cells}
  - {concept: no_record, companion: no_record_cells}
```

What `fact lookup --layer employment-wages` prints for it:

```bash
fact lookup --root examples/qcew --layer employment-wages
```

```text
  employment_month3: sum(qtrly.month3_emplvl) at qtrly(area_fips, own_code, industry_code, size_code, year, qtr)
    time qtrly.qtr by quarter
    suppressed exclude
    companion suppressed_cells
    not aggregated over year, qtr
    no value when suppressed: counted by suppressed_cells
    no value when no_record: counted by no_record_cells
    repeated by annual.to-area, qtrly.to-area: make the rows of qtrly distinct before this aggregate
```

A request for one cell with a value:

```bash
python3 examples/qcew/scripts/ask.py de-private-total-2025q1
```

```text
request:   measure employment_month3, area 10000, industry 10, ownership 5, year 2025, qtr 1
sql:       SELECT (SELECT SUM(qtrly.month3_emplvl) FROM qtrly WHERE qtrly.area_fips = '10000' AND qtrly.industry_code = '10' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '51' AND CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 0 ELSE 1 END = 1) AS value, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10000' AND qtrly.industry_code = '10' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '51') AS suppressed_cells, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = '10000' AND qtrly.industry_code = '10' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '51') AS no_record_cells
columns:   value, suppressed_cells, no_record_cells
answer:    [(405199, 0, 0)]
reference: [(405199, 0, 0)]
same:      yes
```

A request for a group with mixed codes, the counties of Delaware for one industry. Kent County
is withheld, the row of the unknown county is no record, and each row keeps its own counters:

```bash
python3 examples/qcew/scripts/ask.py de-counties-petroleum-2025q3
```

```text
request:   measure employment_month3, areas {'kind': 'county', 'state': '10'}, industry 4247, ownership 5, year 2025, qtr 3
sql:       SELECT area_titles.area_fips, area_titles.area_title, SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN NULL WHEN qtrly.disclosure_code = '-' THEN NULL ELSE qtrly.month3_emplvl END) AS value, SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 1 ELSE 0 END) AS suppressed_cells, SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 1 ELSE 0 END) AS no_record_cells FROM qtrly JOIN (SELECT DISTINCT area_titles.area_fips, area_titles.area_title FROM area_titles) AS area_titles ON qtrly.area_fips = area_titles.area_fips WHERE SUBSTRING(qtrly.area_fips, 3, 3) <> '000' AND SUBSTRING(qtrly.area_fips, 1, 1) <= '9' AND SUBSTRING(qtrly.area_fips, 1, 2) = '10' AND qtrly.industry_code = '4247' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '3' AND qtrly.agglvl_code = '76' GROUP BY area_titles.area_fips, area_titles.area_title
columns:   area_fips, area_title, value, suppressed_cells, no_record_cells
answer:    [('10001', 'Kent County, Delaware', None, 1, 0), ('10003', 'New Castle County, Delaware', 26, 0, 0), ('10005', 'Sussex County, Delaware', 15, 0, 0), ('10999', 'Unknown Or Undefined, Delaware', None, 0, 1)]
reference: [('10001', 'Kent County, Delaware', None, 1, 0), ('10003', 'New Castle County, Delaware', 26, 0, 0), ('10005', 'Sussex County, Delaware', 15, 0, 0), ('10999', 'Unknown Or Undefined, Delaware', None, 0, 1)]
same:      yes
```

A request for the four quarters of a year. The measure is a level, so the consumer gives no
SQL, names the rule and points to the measure that holds the level of the year:

```bash
python3 examples/qcew/scripts/ask.py de-private-employment-2025
```

```text
request:   measure employment_month3, area 10000, industry 10, ownership 5, year 2025, qtrs ['1', '2', '3', '4']
refused:   employment_month3 is not aggregated over qtr (non_additive_over in the layer, D-038) and the request names 4 quarters of 2025: a level of several quarters is not their sum. annual_employment holds the level of the year
```

The refusal is a `known_gap` item of the corpus, as every refusal is: the layer contract has
no mode for an expected refusal yet.

From: `examples/qcew/semantic/employment-wages/layer.yaml`, `examples/qcew/measurements/run-part4.log`.

## 6. What stays outside the model

The rule needs a code. The 30 rows of section 1 have none, so the model reads them as a
published 0. One of them, coal mining in the Philadelphia MSA in 2025 Q1:

```bash
python3 examples/qcew/scripts/ask.py msa-coal-mining-2025q1
```

```text
request:   measure employment_month3, area C3798, industry 2121, ownership 5, year 2025, qtr 1
sql:       SELECT (SELECT SUM(qtrly.month3_emplvl) FROM qtrly WHERE qtrly.area_fips = 'C3798' AND qtrly.industry_code = '2121' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '46' AND CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 0 ELSE 1 END = 1) AS value, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = 'C3798' AND qtrly.industry_code = '2121' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '46') AS suppressed_cells, (SELECT SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN 0 WHEN qtrly.disclosure_code = '-' THEN 1 ELSE 0 END) FROM qtrly WHERE qtrly.area_fips = 'C3798' AND qtrly.industry_code = '2121' AND qtrly.own_code = '5' AND qtrly.year = '2025' AND qtrly.qtr = '1' AND qtrly.agglvl_code = '46') AS no_record_cells
columns:   value, suppressed_cells, no_record_cells
answer:    [(0, 0, 0)]
reference: [(0, 0, 0)]
same:      yes
```

The answer is 0 with every counter at 0, for a cell that is withheld in the next quarter and
a `-` row in the two after it. The item is in the corpus to record what the consumer returns
(finding F-0014).

A level that holds no record after a quarter is refused before any row is read. That rule was
in the layer before this round and stays:

```bash
python3 examples/qcew/scripts/ask.py msa-private-2025q3
```

```text
request:   measure employment_month3, area C3798, industry 10, ownership 5, year 2025, qtr 3
refused:   level 41 (msa, total, by_ownership) holds records through 2025q2 and the request is for 2025q3: level_matrix in the layer, F-0012
```

The gate reads names, not rows. For the two keys it checks that each field of
`non_additive_over` is a field of the measure's grain, that the concept of each rule is a
predicate concept of the layer, and that the companion is another measure at the same entity.
It does not check that a consumer refuses a sum, that it counts a row once, or that the
expression of a companion counts the rows of its concept. The corpus tests these on the
consumer: 56 items, each compared with the row BLS published, read from the raw slice by
rules written from the BLS documentation
(`examples/qcew/measurements/corpus-published.txt`: 52 equal, 4 refused, none different).

Another format does not hold the rules as they are. The dbt export writes a rule as the
metric's filter and notes what is lost; the ban on a sum is not written, because the
documented `non_additive_dimension` takes the value of the first or last period:

```bash
fact export --target dbt --root examples/qcew --layer employment-wages --out /tmp/qcew-export/dbt
grep employment_month3 /tmp/qcew-export/dbt/EXPORT_NOTES.md
```

```text
- measure employment_month3: non_additive_over (year, qtr) is a ban on aggregating over these fields. MetricFlow's non_additive_dimension takes the value of the first or last period instead (window_choice), so it is not written and a query that does not group by them aggregates over them; the list is in meta (https://docs.getdbt.com/docs/build/measures, read 2026-12-22)
- metric employment_month3: no value on the rows of no_record (no_value_when) is written as the metric's filter, which leaves those rows out. MetricFlow has no key that returns their count with the value: query the metric no_record_cells beside it
- metric employment_month3: no value on the rows of suppressed (no_value_when) is written as the metric's filter, which leaves those rows out. MetricFlow has no key that returns their count with the value: query the metric suppressed_cells beside it
- metric employment_month3: required concept level has no fixed value; the query must set it
```

The Ossie export carries both keys as an extension and as text for a reader:

```bash
fact export --target ossie --root examples/qcew --layer employment-wages --out /tmp/qcew-export/ossie
grep employment_month3 /tmp/qcew-export/ossie/EXPORT_NOTES.md
```

```text
- Ossie metrics have no filter; suppressed-cell handling is in custom_extensions for employment_month3, employment_avg, total_wages, avg_weekly_wage, establishments, oty_employment_change, suppressed_cells, no_record_cells, suppressed_oty_cells, annual_employment, suppressed_cells_annual
- metric employment_month3: no value on the rows of suppressed, counted by suppressed_cells (no_value_when): an Ossie metric has no such rule and no filter, so a tool that reads the expression aggregates the stored value of those rows. The rule is in custom_extensions and in ai_context
- metric employment_month3: no value on the rows of no_record, counted by no_record_cells (no_value_when): an Ossie metric has no such rule and no filter, so a tool that reads the expression aggregates the stored value of those rows. The rule is in custom_extensions and in ai_context
- metric employment_month3: not aggregated over year, qtr (non_additive_over): the pinned document has no key for it, so a tool that reads the expression aggregates over them. The list is in custom_extensions and in ai_context
```

Also outside: the seeded rows of CI are synthetic. They hold a withheld county and a county
without a record in the group of counties above, so the rules are run there. The cell of New
Castle County is disclosed in every quarter of the seed, so its answers on this page are
reproduced on the published rows only. And three meanings in the layer are kept
word for word, because the Part 3 page quotes them: the measures `establishments` and
`oty_employment_change` and the concept `disclosed_oty`. They hold in effect and do not name
the rules of this round.

From: `examples/qcew/measurements/run-part4.log`, `examples/qcew/measurements/corpus-published.txt`, `examples/qcew/registers/findings/F-0014.yaml`, `docs/exporters/round-trip-notes.md`.

## 7. Commands

The setup is that of the Part 3 page:

```bash
git clone https://github.com/OSluchyk/factmodel
cd factmodel
uv sync
source .venv/bin/activate
bash examples/qcew/scripts/fetch.sh
uv run examples/qcew/scripts/load.sh
export FACT_DSN_QCEW_REAL="duckdb:///$PWD/examples/qcew/qcew.duckdb"
```

Every request of this page, as it is now and on the consumer of tag `v0.3.2`, and every
corpus item against the raw slices:

```bash
uv run examples/qcew/scripts/part4.sh
uv run examples/qcew/scripts/part4.sh before
uv run python examples/qcew/scripts/check_corpus.py
```

`part4.sh` changes no file of the repository. `part4.sh before` extracts the tag with
`git archive` into a temporary folder and runs its consumer, its layer and its framework code
there; nothing is checked out. A measurement is run by name, as in the sections above, and
`measure.py --write` writes every output again.

From: `examples/qcew/scripts/part4.sh`, `examples/qcew/scripts/ask.py`, `examples/qcew/scripts/ask_before.py`, `examples/qcew/scripts/check_corpus.py`.
