# D-047 What a list of lists holds is read from its type text

Date: 2026-12-23 · Status: accepted
Platform that forced it: DuckDB (a nested list keeps its dimensions and its element)

## Context

D-040 writes a list of lists as `type_class: array` with `repeated: true`, and its item 3 says that a list of lists equals a list of lists. The class of the value at the bottom is in no neutral part of the snapshot. So a DuckDB column that turned from `VARCHAR[][]` into `INTEGER[][]` on a modelled entity was a `type_text_change`, `no_effect`: text became numbers and no evidence was asked to be renewed. The same for a list of lists that became a list of lists of lists.

The snapshot holds the answer already. Every adapter writes a list as the type of its element, so the `type` of such a field is the inner list as the engine writes it: `VARCHAR[]` for a column `VARCHAR[][]`.

## Decision

1. For a field with `type_class: array` and `repeated: true`, `fact sync` reads from `type` how deep the list goes and the class of the value at the bottom: each `[]` or `[n]` that ends the text is one more list, and the rest has the class its type name has (the table every adapter uses, D-013).
2. Two lists of lists say the same class when they go as deep and hold the same class at the bottom. A type text that does not end in brackets, or whose rest is itself a list (`ARRAY<...>`, `LIST`), does not say: such a read equals any list of lists.
3. `fact sync` writes such a field as `array of array of <class>`, one `array of` for each list. A read that does not say stays `array of array`.
4. This record narrows the last sentence of item 3 of D-040 for two lists of lists. The rest of D-040 stands: a list whose element is not known (`array` without `repeated`) equals a list of any class, a list of lists among them, and a list of lists differs from a list of one class.
5. No new key, no new value, no schema change. An adapter writes what it wrote.

## Consequences

- A change of the bottom class or of the depth of a list of lists is a `type_class_change`, `changed_fact` on a modelled object, and with `--against` a `type_class_differs`. Snapshots taken before this change show it too: the text was always there.
- The words for a list of lists change from `array of array` to `array of array of <class>`. A difference of `fact sync --against` on such a field has these words in its key, so its key changes once: a finding that recorded the old key as meant no longer covers it, and the difference counts again.
- A change that the class table does not tell apart stays unseen, as for a list of one class and for one value: `VARCHAR[][]` to `TEXT[][]`, or one `other` type to another.
- PostgreSQL is not concerned: it keeps no count of dimensions and both of its readers write a list of lists as a list of its base element (D-040, item 5).
- An engine that writes a nested list in another form than brackets is not told apart until its adapter writes brackets or a later record reads its form.

## Evidence

- `tests/sync/test_lists_of_lists.py`: the reproduction of the report through `fact sync` on a `git` source with the engine `duckdb`, the pairs that are the same and that differ, and the comparison of two sources.
- `tests/adapters/test_lists.py`: the words for a DuckDB list that becomes a list of lists.
- Maintainer decision, 2026-12-23.
