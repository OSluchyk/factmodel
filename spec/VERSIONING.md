# Versioning

FactModel has two version numbers that move separately.

| Number | Where | What it versions |
| --- | --- | --- |
| Schema version | `$id` of every file in `schemas/` (`urn:factmodel:schema:<kind>:<version>`); `SCHEMA_VERSION` in `factmodel.schemas.build` | The contract: the file kinds, their keys and the vocabulary blocks the schemas read |
| Framework version | `version` in `pyproject.toml`; `fact --version` | The package: commands, gate stages, probes, adapters, documentation |

All schemas share one version. A framework release may leave the schema version as it is (a bug fix, a new command, a new adapter), and a schema change always comes with a framework release.

## Schema version rules

Semantic versioning, applied to the contract:

- **Major**: removing or renaming a key, a file kind or a vocabulary value; making an optional key required; narrowing what a key accepts. A model valid before may be invalid after.
- **Minor**: adding an optional key, a file kind or a vocabulary value; relaxing a rule. Every model valid before stays valid.
- **Patch**: fixing a description or an example. Validation does not change.

Since schema 1.0.0, D-018 says what a change needs:

- A **decision record** naming the platform that forced it, when a contract change removes or renames a key, changes the meaning of an existing key or value, or changes an algorithm's result.
- A **`CHANGELOG.md` entry and a line in `spec/CORE-CHANGES.md`**, when it adds an optional key, a vocabulary value or a probe kind.
- A **`CHANGELOG.md` entry** only, for a defect fix: code made to obey the existing schema.

Current schema version: **2.8.0**. 2.8.0 adds the optional key `generator` of a probe, in which `fact probe generate` names the generator of a file it writes (D-085); a 2.7.0 model validates. 2.7.0 added the optional key `applies` of a measure, the predicate concept it applies on top of the default filters of its entity (D-071); a 2.6.0 model validates. 2.6.0 added the optional key `repeated_rows` of `expected` on a relationship, the number of source rows known to meet more than one target row, and let `expected` hold it without `orphans_left` (D-056), the optional key `rows` of a layer entity with the vocabulary block `layer_rows`, and the optional key `role` of a layer entity with a join of a layer as `{join, from, to}` (D-053, D-063); a 2.5.0 model validates. 2.5.0 (D-033) added the optional key `probe_fingerprint` on an evidence record and on a probe result, and the optional key `unmodelled_objects` of `factmodel.yaml` with the vocabulary block `alignment_kind` (`fact sync --against`), and the optional keys `keys.versions` and `keys.version_of` of an entity with the vocabulary block `entity_versions`. It also lets the keys of an entity (`keys.primary`, `keys.unique`, `keys.version_of`) and `first_period` and `discriminator` of a relationship name a nested field by its path (D-050). A 2.4.0 model validates; a probe record without the key keeps its standing, `fact migrate` counts such records, and `fact migrate --stamp-probe-fingerprints` writes the key into them. 2.4.0 (D-025, D-026) added the optional keys `expected` on a relationship and on `keys`, and `first_period` on a relationship. 2.0.0 (D-019) was the semantic layer contract v1, which removes and renames layer keys; 2.1.0 (D-020) added the optional measure key `rollups` and the probe kind `rollup`; 2.2.0 adds the concept form `values_table`; 2.3.0 adds the optional layer key `untested` and the vocabulary block `layer_element_kind` (D-023). A 2.2.0 model validates against 2.3.0, but a reviewed layer whose accepted equivalence run predates coverage fails the gate until it is run and accepted again; `fact migrate` names those layers. Framework 0.4.0 (D-027) changes no schema, but a reviewed layer whose accepted run holds no fingerprint of the files it read, or another one, fails the gate until it is run and accepted again; `fact migrate` names the layers without one. Framework 0.7.0 (D-029) changes no schema either, but a reviewed layer whose accepted run counts as passed a reference that repeats rows, and a layer whose joins reach one entity twice, fail the gate; `fact migrate` names them. The next removal or rename of a key is **3.0.0**.

## `framework_version` in a model

`factmodel.yaml` carries `framework_version`, the framework release that created the model or last migrated it, and since 1.0.0 the optional `schema_version`, the schema version its files were last checked against. `fact init` writes both from the installed framework.

- The loader does not reject a model whose `framework_version` differs from the installed one; it validates the files against the installed schemas, and that verdict is what counts.
- `fact check` passes with a warning when a model's `schema_version` differs from the installed schemas and every file validates; nothing rewrites `schema_version` (only a future `fact migrate --apply` will).
- `fact migrate --root <dir>` reports the model's `framework_version` and `schema_version`, the installed framework and schema versions, the difference between the two schema versions (or that the model records none), and whether every model file validates against the installed schemas (`compatible`) or not (`not compatible`, with the files that fail). A model at 0.1.0 whose files validate is compatible. It changes nothing unless `--stamp-probe-fingerprints` is given (D-033); it lists the registered steps between the two versions (`factmodel.migrate.MIGRATIONS`, one documented slot for 1.0.0 to 2.0.0 with no automatic step), and the first real migration goes there.
- Update `framework_version` and `schema_version` by hand, or with a future `fact migrate --apply`, only when the model has been checked with the newer framework.
