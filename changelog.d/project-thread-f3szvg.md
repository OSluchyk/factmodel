- **A probe written by hand with `||` before a bitwise operator and no parentheses keeps the reading of its own engine when it runs on another one.** DuckDB binds `&`, `|`, `<<` and `>>` tighter than `||` and reads `a || b & c` as `a || (b & c)`; PostgreSQL and SQLite read it as `(a || b) & c`. The text for another engine had no parentheses, so that engine read it its own way: a `duckdb` probe was refused on PostgreSQL and counted other rows on SQLite, a `postgres` probe was counted on DuckDB though PostgreSQL refuses it, and so was a `sqlite` probe with `<<` or `>>`. Now `fact probe run` and `fact probe render` write the parentheses that the engine of the probe's `dialect` reads.

  What changes for a model that exists: no probe file and no fingerprint changes. For a probe whose `dialect` is `duckdb`, `postgres` or `sqlite` and whose SQL holds this form:

  - A `duckdb` probe is read on PostgreSQL and on SQLite as on DuckDB, so it counts there what it counts on DuckDB.
  - A `postgres` or `sqlite` probe is refused on DuckDB from now on where the reading of its own engine has no value there. Write the parentheses that say which reading is meant, for example `a || (b & c)`.
  - A `postgres` probe with arithmetic or a further `||` beside the form (`n + 1 || a & 3`) can count other rows on SQLite than before: SQLite now reads it as PostgreSQL does.
  - On its own engine a probe keeps its count, but for a `duckdb` probe with `<<` or `>>` followed by another bitwise operator (`a || n << 1 | 1`): its text for DuckDB had parentheses in the wrong place, so DuckDB refused it, and it is counted now.

  This also holds for a stored probe that `fact probe generate` wrote with this form, for example from a current-row rule. A prefix `~` before arithmetic is still read in another order on SQLite. A probe of another dialect keeps its text. New vocabulary block `dialect_text_join_order`: how the engine of a dialect reads this form.
