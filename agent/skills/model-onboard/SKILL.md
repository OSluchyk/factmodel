---
name: model-onboard
description: First pass on a new platform - register its sources, take metadata snapshots, and draft one entity per table. Use when the owner asks to onboard, start or bootstrap a model of a platform.
---

# model-onboard

## When to use

The owner wants a first model of a platform, or of one more source of it. You end with snapshots in `sources/snapshots/` and drafts in `drafts/`; nothing in `physical/` yet.

## Inputs

- The model repository (or a folder for a new one) and the profile to use.
- For each source: what it is, which adapter reads it, and how access works. Ask the owner if any of this is missing; never guess a connection string.

## Steps

1. **Create the repository** if there is none:
   `fact init <dir> --profile <profile> [--anchor <entity-id>]`
   The anchor defaults to the profile's subject. `fact adapters` lists the adapters you can use and their default dialects.
2. **Register each source**, recording how access works, never the secret:
   `fact source add --root <dir> --id <id> --title <title> --kind <kind> --access-mode <mode> --adapter <adapter> --engine <engine> [--location <location>] [--dsn-env <ENV_VAR>] [--revision <rev>] [--include <glob>]`
   An engine without a default dialect also needs `--dialect`.
3. **Take a snapshot** of each source, by the path its adapter allows:
   - The owner exports metadata: `fact export-sql --root <dir> --source <id>` prints the SQL; the owner runs it and gives you the folder; then `fact snapshot --root <dir> --source <id> --from-export <folder>`. Read the keys it lists under `extensions.keys_not_read` (a foreign key name used twice in one schema, a key whose columns or target are not in the export) and under `extensions.declared_keys_not_read` (a primary or unique key whose columns are not in the export), and say in a finding what they leave out. A column named with a space or a dot is listed under `extensions.read_in_part`: the model cannot hold it, so say in a finding which column and which keys are left out.
   - Live reflection, only where the owner has set the environment variable the source names: `fact snapshot --root <dir> --source <id>`. Read `extensions.keys_not_read`, `extensions.declared_keys_not_read` and `extensions.read_in_part` as for an export.
   - DDL in a repository: `fact snapshot --root <dir> --source <id>`. It reads tables, views and their keys, also keys added later by `ALTER TABLE ... ADD` or by a unique index, and descriptions, from any file. A source reads one schema: when the snapshot stops because two statements create one name, or lists schemas under `extensions.schemas_read_as_one`, narrow the source's `include` to the files of one schema. Read the lines it lists under `extensions.statements_not_read` (a table that gave no object, a change, a drop or a rename after the table, a key or a description that did not reach its table) and say in a finding what they leave out. A key the files declare unchecked is `enforced: false` and its draft evidence is `inferred`: propose a probe for it. Then read `extensions.read_in_part`: a table there was read as far as sqlglot reads it (a column cut to the type sqlglot reads, a table-level item such as an index or a hash key dropped), or takes columns from another table or a star, which are not copied; open the file at the object's pin, and say in a finding what the table or column lost. A column named with a space or a dot is listed there too: the model cannot hold it, so say in a finding which column and which keys are left out.
   Add `--date <YYYY-MM-DD>` when the date read must be fixed.
4. **Draft entities**: `fact draft --root <dir> --source <id>`. Drafts go to `drafts/<source>/entities/`. When it names drafts that hold no field (every column of the table was left out, or a view selects `*` only), do not copy them into the model: the schema refuses an entity with no field; say in a finding which table it is.
5. **Propose keys and joins from the rows**, only where the source has a `dsn_env` and the owner allows measuring it (counts only):
   `fact propose keys --root <dir> --source <id> --environment <env> --data-quality <quality>`
   `fact propose joins --root <dir> --source <id> --environment <env> --data-quality <quality>`
   Candidates go to `drafts/<source>/keys.yaml` and `drafts/<source>/joins.yaml` as `inferred` measurements. Both files list under `skipped_by_type` the columns that were not measured because of their type: when one of them should be a key, measure it with `--key`. A candidate is not a key or a relationship until a person accepts it in `entity-scaffold`; an inclusion between two columns is often a coincidence of value ranges, so read the coverage before you propose it. For each source column the target it covers best comes first. An inclusion that uses only the first values of the target key is listed under `low_in_target`: mostly coincidences, but look there when a reference you expect is not among the candidates, and measure its join with a probe. `joins.yaml` may also hold `targets_that_repeat` (columns included in a target column that repeats; not candidates, no cardinality is claimed) and `rows_per_version` (tables that may hold a row per version, because the next row of an identifier starts where the one before it ends): read both before you write a relationship to such a table, and say in a finding what the join needs (a filter, or a join by the date). `next_start` says whether the end belongs to the row: write the join with `<` against the end for `at_end`, with `<=` for `second_after_end`, and with `<=` between days for `day_after_end`. Months of a calendar and terms of an office follow each other too, so ask what the rows are. A table that is not listed there may still hold versions.
6. **Check**: `fact check --root <dir>` passes (drafts are not read by the gate).

## Acceptance

- One snapshot per source in `sources/snapshots/`, each source's `current_pin` set.
- One draft per object; every draft lists its placeholders under `extensions.draft`.
- Where a source was measured, `keys.yaml` and `joins.yaml` list candidates with their counts; nothing in `physical/` came from them.
- `fact check` passes. Running steps 3 to 5 again changes no file.

## Report

The sources registered (without secrets), the snapshot files, the number of drafts, the number of key and join candidates measured, the placeholders still open, and what the owner must provide next (exports, environment variables, reviews). Next skill: `entity-scaffold` for each draft.
