# D-031 A query keeps every row of its measure's grain

Date: 2026-12-20 · Status: accepted
Platform that forced it: the Chinook example (SQLite, seeded rows)

## Context

A layer says which entities join. It did not say which rows a join keeps, so a consumer chose between a left and an inner join, and the corpus was the only check. When the consumer and the references make one choice, the corpus agrees with itself whatever the choice is.

The Chinook layer did this. Four tracks have no genre. The consumer joined `invoice_line`, `invoice`, `track` and `genre` with inner joins for every request, and so did the references of the corpus: asked what customers paid in 2024, both gave 2,130.33 and dropped the 26 lines of tracks with no genre, while the lines add up to 2,156.07. The layer was proven 31 of 31. `fact demo` showed 2,156.07 as "SQL from the layer", the opposite of what the layer's own consumer gave. 8 of the 31 references changed when the joins to `track` and `genre` kept every line.

D-029 holds the same case for rows a join repeats. This record holds it for rows a join drops.

## Decision

1. A query keeps every row of the grain of its measure. Rows are removed only by a filter the request asks for, or by a concept the layer marks `required: true` (for example `disclosed` or `distinct_areas` of QCEW).
2. A join, a filter or a grouping the request did not ask for removes no row. A consumer joins an entity the request does not need only by a join that keeps every row (a `LEFT JOIN` from the grain), or it does not join it.
3. A request that names a value of a concept, or asks for rows by a concept, asks for that filter or that grouping. A row with no value for the concept belongs to no value: revenue by genre leaves out a line of a track with no genre, as the concept `genre` says.
4. The rule holds for the consumer and for the references of a corpus alike. The gate does not check it: it does not run a consumer. The suite of this repository checks it on the examples.

So one convention for every layer says which rows a join keeps; no key on a join says it.

## Consequences

- The Chinook consumer joins `track` and `genre` only when the request names a genre or asks by genre. The 11 references whose request names no genre no longer join them; 8 of them give other rows than before. The layer was run and accepted again (D-027): 31 of 31, revenue of 2024 is 2,156.07 overall and by country, and revenue by genre still sums to 2,130.33.
- `fact demo` and the layer's consumer give one answer, and a test binds them.
- A test of the suite runs each corpus item of the examples whose request needs no genre with its other joins made `LEFT JOIN`: the rows must not change. For QCEW every join is made `LEFT JOIN`; the 5 items that join `area_titles` give the same rows, on the seeded rows and on the published BLS rows.
- A model whose consumer or references drop rows by a join the request did not ask for is not caught by the gate. Its accepted run stays valid until a file it read changes; the CHANGELOG says how to find such an item and what to correct.
- No schema change, no key, no gate code.

## Evidence

- Chinook on the seeded SQLite rows, before: the consumer and the references give 2,130.33 for revenue of 2024; with `LEFT JOIN track` and `LEFT JOIN genre`, 8 of 31 references change (`revenue-by-country-2024q1` to `q4`, `customers-active-by-country-2024`, `customers-active-country-a-2024q3`, `tracks-by-country-2024q3`, `predicate-revenue-country-b-2024`). After: no reference changes, the consumer gives 2,156.07, by country 2,156.07, by genre 2,130.33.
- QCEW: no item changes with every join made `LEFT JOIN`, on the seeded rows and on `qcew.duckdb` built from the published BLS files; the consumer neither.
- Maintainer decision, 2026-12-20: keep every row of the grain, as a rule for every layer.
