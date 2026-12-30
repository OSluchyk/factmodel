- **The SQL forms on which a change failed before are one shared set, and it runs for every change.** Such a form was a regression test of the change it was found in only, so the next change could fail on the same form. `tests/sql_forms/cases.yaml` now holds each form as one entry, and one test takes it through the paths its kind can take, on the engines that have the form (SQLite, PostgreSQL, DuckDB): the statement that `fact equivalence` renders, and its script beside a local run. `CONTRIBUTING.md` says how to add a form.

  What changes for a model that exists: nothing. The set is a test.
