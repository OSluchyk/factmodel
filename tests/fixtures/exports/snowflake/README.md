# Snowflake export (CSV)

Made by hand from the columns that documents of Snowflake, and the public Snowflake dialect of SQLAlchemy, give for the views and the three `SHOW` commands. Some columns of `UNIQUE_KEYS` and `IMPORTED_KEYS` are in neither and follow general knowledge: those that name the schema and the database of a key's own table, and those the reader does not use, such as `created_on`, `rely` and `comment`. These rows were never exported from Snowflake, so they prove the reader and nothing about Snowflake. Metadata only, no rows.

The schema is `S` of the database `DB`. The rows of `PK_PP` and `FK_OO` stand against their `key_sequence`. `FK_OUT` points at another schema, `FK_GONE` at a table that `TABLES` does not list. `PK_Z`, `UQ_Z` and `FK_ZZ` are keys of the schema `S2`, and `PK_GONE` is a key of a table that is not listed.
