- **The documentation says how SQLite, PostgreSQL and DuckDB compute differently.** One SQL text gives another number, another order or an error on another engine, and that was found again each time after the code was written. `docs/engines/` now has a table that compares the three engines in division, rounding, casts, `NULL`, text, names, foreign keys and overflow, and a page for each engine with the SQL, its result and what factmodel does about it. A test runs the examples on their engines, so a result that is no longer true fails.

  What changes for a model that exists: nothing.
