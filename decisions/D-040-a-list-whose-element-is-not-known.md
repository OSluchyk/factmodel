# D-040 A list whose element is not known equals a list of any class

Date: 2026-12-23 · Status: accepted
Platform that forced it: PostgreSQL (array columns read from DDL and from the catalog)

## Context

D-013 gives a snapshot field a `type_class` and says that drift treats a change of it as a type change. A snapshot held a list of values in two ways. The `git` and `export` adapters wrote the type and the class of the element with `repeated: true`. The `sql` adapter wrote `type: ARRAY`, `type_class: array` and no `repeated` for a PostgreSQL array column, so the element was lost and two reads of one column differed. `fact sync` did not read `repeated` at all.

Every adapter now writes the element with `repeated: true`. Snapshots taken before that hold `array`. Compared by D-013 as written, the first `fact sync` after the change would show a `changed_fact` on every array column, though no column changed.

## Decision

1. A list of values is written as the type and the class of its element, with `repeated: true`.
2. `type_class: array` without `repeated` says: a list whose element this read does not know. `type_class: array` with `repeated: true` says: a list of lists.
3. Two reads of a field say the same class when both hold one value or both hold a list, and the class is the same. A list whose element is not known (item 2, first form) equals a list of any class. A list of lists equals a list of lists and an unknown list, and no other list.
4. `fact sync` uses this rule for `type_class_change` and, with `--against`, for `type_class_differs`. A field that turns from one value into a list, or back, is a `type_class_change`.
5. PostgreSQL keeps no count of dimensions: its catalog reads `INT[][]` as a list of `integer`. The DDL reader writes a PostgreSQL list of lists the same way, so the two reads agree. An engine that keeps the dimensions (DuckDB) keeps a list of lists.
6. This record narrows the fourth line of the Decision of D-013. The rest of D-013 stands.

## Consequences

- A snapshot taken before this change (`array`) against one taken after it (`text`, `repeated`) gives a `type_text_change`, `no_effect`, once.
- A change of the element of such a column between those two snapshots is not seen: the older snapshot does not hold the element.
- An engine whose adapter cannot tell the element keeps `array`; a change of its element is never seen.
- A snapshot of a `git` source with the engine `postgres` taken before this change holds a list of lists as `array` with `repeated`. Against the next snapshot, which holds the base element, it gives one `type_class_change` for such a column.
- No schema change, no new key, no new vocabulary value.

## Evidence

- `tests/adapters/test_lists.py`: one PostgreSQL table read from DDL and from the catalog, and a DuckDB column that turns from `INTEGER[]` into `INTEGER[][]`, a `type_class_change`.
- `tests/sync/test_sync.py`, `tests/sync/test_alignment.py`, `tests/sync/test_schema_in_physical_name.py`.
- Maintainer decision, 2026-12-23.
