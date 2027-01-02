# FactModel - Vocabulary

Author: Oleksandr Sluchyk · Version 0.1 · 2026-10-23
Companion to `spec/SPEC.md`. Every term the schemas use is defined here once.

## How to read this file

- Each term has a one-sentence meaning, its allowed values when it is an enumeration, and one example.
- Every enumeration is also given as a fenced block that opens with `yaml vocabulary:<name>`. The code loads these blocks (`src/factmodel/vocabulary.py`), and later schemas import them, so the list here is the only source. Change a value here, and the code follows.
- All values are slugs (see Identifiers). Where the spec used two words for one thing, one is chosen and the other is listed under "Not used".
- Examples use a small shop schema (`users`, `orders`, `order_items`, `products`); the reference example of the framework is Chinook on SQLite and PostgreSQL (D-011).

## General terms

| Term | Meaning |
| --- | --- |
| platform | The data system being modelled: its engines, pipelines, configuration and documents together. |
| engine | One database or warehouse product that stores data on a platform, for example BigQuery or PostgreSQL. |
| model | The set of YAML and Markdown files in a model repository that describe one platform. |
| model repository | A git repository that holds one model (`<platform>-model/`). |
| core | The framework schemas and code; it holds no domain word. |
| owner | The person who approves decisions, runs probes, commits and publishes releases. |
| agent | An AI agent that gathers evidence, drafts model changes and probes, and reports. |
| authored | Written by a person or an agent, and therefore needing evidence. |
| derived | Computed by deterministic code from authored facts, and never authored (see Derived values). |
| gate | The set of checks run by `fact check`; one command, one verdict. |
| round | One unit of agent work: one brief in, one report out, the owner commits. |

Not used: "neutral core" as a name for the physical layer (the core is the framework; the physical layer is model content), "readable copy" (use release), "model owner" outside the users table (use owner).

## 1. File kinds

Every model file declares its kind in a top-level `kind:` key. One kind, one schema.

| Kind | Meaning | Lives in (model repository) |
| --- | --- | --- |
| `model-config` | The root file: framework version, profile, adapters, consumers. `framework_version` is the release that created or last migrated the model; the schema version is separate (`spec/VERSIONING.md`, `fact migrate`). | `factmodel.yaml` |
| `source` | One entry in the source registry. | `sources/` |
| `entity` | One table, view or object on the platform, with its fields and outgoing relationships. | `physical/entities/` |
| `service` | One process that reads or writes entities. | `physical/services/` |
| `tenants` | Tenants and environments, with ingest and presence per pair. | `physical/tenants.yaml` |
| `evidence` | A standalone evidence record (quotes, probe measurements) referenced by ID. | `evidence/` |
| `finding` | A register entry for a problem to fix. | `registers/` |
| `escalation` | A register entry for a question to people. | `registers/` |
| `hazard` | A register entry for permanent behaviour a reader must know. | `registers/` |
| `decision` | A register entry for why the model is the way it is. | `registers/` |
| `profile` | The domain layer: anchor entity, label vocabulary, ordered rules. | framework `profiles/<name>/` |
| `layer` | One semantic layer for one use case. | `semantic/<layer>/` |
| `consumer` | The agent, SQL generator or knowledge base that proves a layer. | `semantic/<layer>/` |
| `release-allowlist` | The per-kind key allowlist and file dispositions for a release. | `release/` |
| `probe` | One generated data check: the fact it tests, its expected range, its SQL. | `probes/` |
| `probe-result` | The counts a probe returned, with its pin; it becomes evidence. | `evidence/probes/` |
| `trigger` | An event and the follow-up it requires. | `maintenance/` |

Example: `kind: entity` at the top of `physical/entities/orders.yaml`.

```yaml vocabulary:file_kind
- model-config
- source
- entity
- service
- tenants
- evidence
- finding
- escalation
- hazard
- decision
- profile
- layer
- consumer
- release-allowlist
- probe
- probe-result
- trigger
```

## 2. Identifiers

**Slug.** Every authored ID is a slug: lowercase letters, digits, hyphen and underscore, starting with a letter or digit, at most 64 characters. Pattern: `^[a-z0-9][a-z0-9_-]{0,63}$`. Example: `order-items`.

**Entity `id` and `physical_name`.** The `id` is the slug the model uses everywhere; `physical_name` is the name the engine uses, kept exactly as the engine writes it. Example: `id: orders`, `physical_name: sales.orders`; for Chinook, `id: invoice_line`, `physical_name: InvoiceLine`.

**Relationship key.** A slug the author sets, unique within its source entity (D-002). The position of a relationship in a list is never its identity, because lists get reordered. Example: `key: placed-by`.

**Relationship reference.** The full reference is `<entity-id>.<relationship-key>`. Example: `orders.placed-by`.

**Register IDs.** Register entries use a prefix and a four-digit number: `F-0001` (finding), `E-0001` (escalation), `H-0001` (hazard), `D-0001` (decision). They are never reused and never deleted; a mistaken entry is closed or superseded, not removed. Example: `H-0003`.

Register IDs are not slugs (they use uppercase), so the slug rule does not apply to them. Model register IDs (`D-0001`) are distinct from the framework's own decision records (`D-001` in `decisions/`).

Not used: positional relationship identity such as `orders#1`.

## 3. Evidence

**Evidence** is the record that proves an authored fact. Every authored fact names at least one evidence ID, unless its status is explicitly `unresolved`.

| Field | Meaning | Example |
| --- | --- | --- |
| `id` | Slug, unique within the model. | `ev-orders-ddl` |
| `source` | ID of a registered source. | `bq-public` |
| `pin` | The exact version read, in the pin format of the source kind (see Sources). | `postgres:chinook@2026-10-23` |
| `quote` | A verbatim quote from the source, at most 40 words. | `INFORMATION_SCHEMA.COLUMNS for orders` |
| `measurement` | A map of counts or rates, never values or identifiers. | `{match_rate: 1.0, orphans_left: 0}` |
| `status` | See below. | `confirmed` |
| `read_on` | The date the source was read, `YYYY-MM-DD`. | `2026-11-01` |
| `probe` | For evidence from a probe only: the ID of the probe that produced it. | `join-orders-users` |
| `environment` | Required with `probe`: the environment the probe ran in. | `prod` |
| `data_quality` | Required with `probe`: what kind of data the probe ran on (see below). | `representative` |
| `named_error` | Required when `retracted`: one sentence on what was wrong. | `The join used users.email, which is not unique.` |
| `superseded_by` | Required when `retracted`: the ID of the record that replaces it. | `ev-orders-users-match-2` |

An evidence record has a `quote` or a `measurement`, not both.

**Where evidence lives.** Evidence records have one schema. A record sits inline in the file of the fact it proves (under the top-level key `records:`), or standalone in `evidence/` (file kind `evidence`, also under `records:`) when several files share it. Evidence IDs are unique across the whole model; the loader checks it. A fact points to records by ID with an `evidence:` list. The key `evidence` always holds IDs; the key `records` always holds evidence records.

**Probe evidence.** A `probe-result` file is the raw output of one probe run. Intake turns it into an evidence record that carries `probe: <probe-id>`, the warehouse source and pin, `environment` and `data_quality`, and `probe_fingerprint` when the result names the version of the probe that made it (D-033, section 10).

### Evidence status

| Status | Meaning | Who may set it |
| --- | --- | --- |
| `confirmed` | The fact is proven by a source that can prove it. | An adapter reading engine metadata; a probe whose result on representative data is in its expected range (D-014); the owner, for evidence the owner read. |
| `inferred` | The fact is believed, with a cited reason, but not proven. | Anyone. Every agent-authored fact starts here. |
| `unresolved` | The fact is not known; the record says what is missing. | Anyone. A fact with this status needs no evidence ID. |
| `retracted` | The fact was wrong. The record stays, names the error and points to its replacement. | The owner, or an agent with owner approval in the round report. |

```yaml vocabulary:evidence_status
- confirmed
- inferred
- unresolved
- retracted
```

**Retraction.** A `retracted` record requires `named_error` (one sentence that says what was wrong) and `superseded_by` (the ID of the record that replaces it). Example: `named_error: The join used users.email, which is not unique.`, `superseded_by: ev-orders-users-match-2`.

**Data quality.** What kind of data a probe ran on (D-006). Only a result on `representative` data confirms a fact (D-014); a result on `synthetic` or `unknown` data is recorded as `inferred` evidence and cited, so the probe stays attached and the fact stays `inferred`. Such a record, whatever its date, does not speak for its probe while the probe has a record on `representative` data (D-039, section 10). Superseded by D-014: "a zero-violation result carries over to production". A model whose platform is itself synthetic (an example or test model) may set `treat_synthetic_as_representative: true` in `factmodel.yaml`; intake then treats its results as representative.

| Value | Meaning |
| --- | --- |
| `representative` | Real data that stands for production use. |
| `synthetic` | Generated or seeded test data. |
| `unknown` | Not known; treated like `synthetic` for shares. |

```yaml vocabulary:data_quality
- representative
- synthetic
- unknown
```

**Inheritance.** A field without its own `evidence` inherits the entity's `evidence` (the metadata evidence: the DDL or catalog snapshot).

Not used: "date read" (use `read_on`), "probe output" for the stored result (use probe result).

## 4. Sources

A **source** is one place facts come from. The source registry records how to obtain access, never the secret.

### Source kinds

| Kind | Meaning | Pin format | Example pin |
| --- | --- | --- | --- |
| `git` | A git repository: DDL, configuration, pipeline code. | `<repo>@<sha>:<path>[:<line>]`; the sha is a commit, or the file's blob hash for a read of the working tree; in the path a percent sign, a space and a tab are written `%25`, `%20` and `%09` | `etl-config@<commit>:loaders/orders.yaml:12` |
| `warehouse` | An engine's catalog or data, read through an adapter or a probe. | `<engine>:<target>@<YYYY-MM-DD>`, where the target is what was read (a database, a schema, `<project>.<dataset>`); a second, different snapshot of the same day gets `_2` after the date, the third `_3`, and so on, so that two reads never share a pin | `postgres:chinook@2026-10-23`, `bigquery:my-project.sales@2026-10-23`, `duckdb:tpch@2026-11-02_2` |
| `api` | An HTTP API that describes or serves platform objects. | `<host><path>@<YYYY-MM-DD>` | `api.example.com/v2/objects@2026-11-01` |
| `document` | A vendor or internal document with a version or date. | `<title>@<version or YYYY-MM-DD>` | `Loader guide@4.2` |
| `ticket` | An issue or change ticket. | `<system>:<key>@<YYYY-MM-DD>` | `tracker:DATA-12@2026-11-01` |
| `person` | A verbal or written answer from a person, recorded by role. | `<role>@<YYYY-MM-DD>` | `data-platform-lead@2026-11-01` |

A person pin names a role, never a person's name.

```yaml vocabulary:source_kind
- git
- warehouse
- api
- document
- ticket
- person
```

### Access modes

| Mode | Meaning |
| --- | --- |
| `agent_read` | The agent reads the source directly with the access it is given. |
| `owner_read` | Only the owner reads the source; the agent works from what the owner quotes or measures. |
| `export_file` | The owner exports the source to a file (for example a metadata snapshot), and the agent reads the file. |

Example: a production warehouse is `owner_read`; its metadata snapshot in `sources/snapshots/` is read as `export_file`.

**Adapter and access fields.** A source that an adapter reads names it:

| Field | Meaning | Example |
| --- | --- | --- |
| `adapter` | The adapter that reads the source (an entry point in the group `factmodel.adapters`). | `sql` |
| `engine` | A free slug for the engine. Engines in `engine_dialect` below have a default SQL dialect. | `postgres` |
| `dialect` | The sqlglot dialect, required when the engine is not in `engine_dialect`. | `tsql` |
| `dsn_env` | The name of the environment variable that holds the connection string. The string itself is never written in a model file; the `privacy` gate stage fails on one. | `FACT_PG_DSN` |
| `location` | Where the source is: a schema or `<project>.<dataset>` for a warehouse, the repository path (absolute or relative to the model root) for git. | `../schema-repo` |
| `revision` | For git: the commit, branch or tag to read (default `HEAD`); `worktree` reads the files as they are. | `main` |
| `include` | For git: path globs of the DDL files to parse. | `[ddl/*.sql]` |

```yaml vocabulary-map:engine_dialect
bigquery: bigquery
postgres: postgres
sqlite: sqlite
mysql: mysql
mssql: tsql
snowflake: snowflake
databricks: databricks
duckdb: duckdb
trino: trino
redshift: redshift
oracle: oracle
```

**Engines that enforce foreign keys.** A declared foreign key read from one of these engines is `enforced: true` and its draft evidence is `confirmed`, unless the DDL read by the `git` adapter says that a row may have escaped the check (`NOT VALID`, `NOT ENFORCED`, `WITH NOCHECK`, `DISABLE`, `NOVALIDATE`), or an export of Oracle that holds the state of its keys does not say that the key is both enabled and validated (D-091), or it is MySQL `REFERENCES` on a column, which MySQL before 9.0 ignores: then it is `enforced: false` and `inferred` (D-028). From any other engine (SQLite by default, BigQuery, Snowflake, Databricks) it is `enforced: false` and `inferred` until a probe confirms it.

```yaml vocabulary:engine_enforces_foreign_keys
- postgres
- mysql
- mssql
- oracle
- duckdb
```

DuckDB is in the list because it was measured, not assumed: `tests/adapters/test_duckdb.py::test_duckdb_enforces_foreign_keys` inserts a row that violates a declared foreign key and the engine rejects it.

**Current pin.** A source may record `current_pin`, the version of the source as last read (`fact snapshot` sets it; for a source no adapter reads, such as a document, a person does). Evidence from that source pinned to another version is stale: `fact status` lists it, and the gate does not fail on it.

```yaml vocabulary:access_mode
- agent_read
- owner_read
- export_file
```

### Rank

**Rank** is an integer; when two sources disagree, the lower rank wins. A model may set its own ranks in `factmodel.yaml`; these are the defaults.

| Kind | Default rank | Reason |
| --- | --- | --- |
| `git` | 10 | Configuration and DDL state what the platform is set up to do. |
| `warehouse` | 20 | The catalog and data state what exists, but not what was meant. |
| `api` | 30 | A live interface, but often a view over configuration. |
| `document` | 40 | Written intent that may lag the configuration. |
| `ticket` | 50 | A record of a change request, not of what shipped. |
| `person` | 60 | A verbal answer is the weakest form of evidence. |

Example: a loader configuration in git (rank 10) beats a vendor document (rank 40).

## 5. Physical layer

The **physical layer** describes what exists on the platform: entities, fields, relationships, services, tenants and environments.

### Entity class

What kind of rows an entity holds.

| Class | Meaning | Example |
| --- | --- | --- |
| `data` | Rows that record events or things the platform is about. | `orders` |
| `configuration` | Rows that control how the platform behaves. | a loader settings table |
| `administrative` | Rows about operating the platform: users of the tool, audit, jobs. | a job run log |
| `reference` | Shared lookup rows that are not about any one subject. | `products` |

```yaml vocabulary:entity_class
- data
- configuration
- administrative
- reference
```

### Review status

Entities and layers both carry `status` from this block (D-009).

| Status | Meaning |
| --- | --- |
| `draft` | Written, not yet reviewed by the owner. |
| `reviewed` | The owner reviewed it in a round report. |
| `deprecated` | Still on the platform, but no longer to be used; kept so references resolve. |

Example: `status: draft` on an entity an agent just scaffolded.

```yaml vocabulary:review_status
- draft
- reviewed
- deprecated
```

### Subject scope

The **anchor entity** is the entity whose rows are the subjects of the domain (customers, patients, accounts); the model binds it (D-012). A domain may have no subject (statistics, where every row is an aggregate): its profile names none, the model binds no anchor, every entity is `none`, and `anchor_reference` and `scope_admission` are errors (D-015). **Subject scope** says how an entity's rows reach the anchor. It is derived, never authored (D-007): `fact project` computes it from two authored facts and writes it to `generated/scope.tsv`.

- **`anchor_reference`** on an entity: `{field: <field name or nested path>, evidence: [...]}` when that field holds the anchor's key. It makes the entity `direct`. Example: `anchor_reference: {field: user_id, evidence: [ev-orders-users-match]}` on `orders`.
- **`scope_admission`** on a relationship: `{basis: <scope basis>, evidence: [...]}`. It lets scope pass from the target to the source entity. Example: `scope_admission: {basis: unique_target, evidence: [ev-orders-pk]}` on `order_items.part-of`.

| Scope | Meaning | Example |
| --- | --- | --- |
| `direct` | Each row references the anchor key itself (the entity has `anchor_reference`). The anchor entity is `direct` by definition. | `orders` (has `user_id`) |
| `transitive` | Each row reaches exactly one anchor through admitted relationships. | `order_items` through `orders` |
| `none` | Rows are not about a subject. | `products` |

```yaml vocabulary:subject_scope
- direct
- transitive
- none
```

### Scope basis

Why a relationship may carry scope, given in its `scope_admission`. Every `transitive` scope is reached through admitted relationships, and the computed basis is the basis of the first step. A `direct` scope has no basis; `anchor_reference` expresses it.

| Basis | Meaning |
| --- | --- |
| `unique_target` | Each step of the path joins to a unique key, so a row reaches at most one anchor. |
| `current_row_rule` | The target key repeats, and the target's current-row rule picks one row. |
| `measured_fanout` | A probe measured that no source row reaches more than one anchor. |

Example: `order_items` is `transitive` with basis `unique_target` (`order_id` is unique in `orders`).

```yaml vocabulary:scope_basis
- unique_target
- current_row_rule
- measured_fanout
```

### Relationship

A **relationship** is an authored link from one entity (the one whose file holds it) to a target.

| Attribute | Meaning | Example |
| --- | --- | --- |
| `key` | Slug, unique within the source entity (D-002). | `placed-by` |
| `to` | One target entity, or a **target set**: a list of at least two targets, chosen per row by a discriminator or per tenant. | `users` |
| `discriminator` | A field of the source. With a target set, it selects the target per row; without it, the target is chosen per tenant. With a single target, it names the source field the target's meaning depends on (QCEW: `agglvl_code` gives the level of `industry_code`). The loader checks that the field exists on the source. A nested field is named by its path (D-050). | `owner_type`, `agglvl_code` |
| `expected` | Optional. A bound that is not zero for a probe of the relationship, with a required `reason` (D-025). At least one of: `orphans_left`, the number of source rows known to have no target row (`join_match`); `repeated_rows`, the number of source rows known to meet more than one target row (`fan_out`). With `repeated_rows` the `fan_out` probe is counted from the source whatever the form of the join (D-051), and its bound is that number in place of one target row per source row. It is read only on a `many_to_one` or `one_to_one` relationship whose join holds no nested field; elsewhere `fact probe generate` names it among the facts skipped. A layer reads `repeated_rows` too: such a join repeats the rows of its source (D-056). `keys` may carry the same for `duplicate_keys`. | `{orphans_left: 53, reason: ...}` |
| `first_period` | Optional, for a self-reference to the row one period earlier: the field that holds the period. Rows of the first period in the source are left out of the probes (D-026). A nested field is named by its path (D-050). | `year` |
| `join` | The join condition, in `<entity>.<field> = <entity>.<field>` form (`AND` for composite keys), or a boolean SQL expression in sqlglot's neutral dialect whose columns are all `<entity>.<field>` of the source and the target (D-017); for a self-reference, the left operand of each top-level comparison is the source row. At least one condition compares the two ends (D-067). For a target set, a map from each target to its join. Required, except on an `unresolved` relationship, which may omit it when the join is not known. | `orders.user_id = users.id`; `substr(industry.industry_code, 1, 2) = sector.industry_code` |
| `meaning` | One sentence on what the link means. | `The customer who placed the order.` |
| `mechanism` | How the link exists (see below). | `inferred_join` |
| `cardinality` | Rows on each side (see below). | `many_to_one` |
| `scope_admission` | Optional: lets scope pass through this relationship (see Subject scope). | `{basis: unique_target, evidence: [ev-orders-pk]}` |
| `status` | Optional, only `unresolved`: the link is not known yet. Then `evidence` may be absent. | `unresolved` |
| `evidence` | Evidence IDs; required unless `status: unresolved`. | `[ev-orders-users-match]` |

**Mechanism.**

| Mechanism | Meaning |
| --- | --- |
| `declared_fk` | The engine or DDL declares a foreign key. Some engines do not enforce it; a probe confirms it. |
| `inferred_join` | No declaration; names, types or documents suggest the join, and a probe confirms it. |
| `derivation` | The target is computed from the source (lineage), not joined to it. |
| `representation` | The target is another representation of the same thing (a copy, an export, a view). |

```yaml vocabulary:mechanism
- declared_fk
- inferred_join
- derivation
- representation
```

**Cardinality.** Written from the source entity to the target: `many_to_one` means many source rows per target row. `many_to_one` and `one_to_one` promise at most one target row for a source row, but for the rows the relationship states under `expected.repeated_rows` (D-056). `one_to_one` also promises at most one source row for a target row; `expected.repeated_rows` is no exception to that. The second promise is held against the counts of the `join_match` record that speaks for the relationship (D-074): more matched source rows (`source_rows - orphans_left`) than matched target rows (`target_rows - orphans_right`) contradict it. The gate then fails each `reviewed` layer that joins by the relationship (code `contradicted_one_to_one` of the `layers` stage), and `fact status` names it with both numbers, for a `draft` layer and a relationship no layer reads too. Counts that cannot be compared stop nothing: no record that speaks, a missing count, counts that contradict each other (D-049), or a target of which no row was read (D-037). For a relationship a layer reads, `fact status` then says `source side not compared` and why. `fact migrate` names the layers the code stops.

```yaml vocabulary:cardinality
- one_to_one
- many_to_one
- one_to_many
- many_to_many
- unknown
```

Example: `orders.placed-by` is `many_to_one`.

Not used: "declared key" for a mechanism (use `declared_fk`; "declared key" means a primary or unique key the engine or DDL declares).

### Field

| Attribute | Meaning | Example |
| --- | --- | --- |
| `name` | The engine's column name. | `user_id` |
| `path` | Dotted path for a nested field; absent for a top-level field. | `processing.request_id` |
| `type` | The engine's type name. | `INT64` |
| `nullable` | Whether the engine allows null. | `true` |
| `repeated` | `true` for an array field. | `false` |
| `meaning` | One sentence on what the value means. | `The customer who placed the order.` |
| `values` | Optional declared value domain (codes or categories, never personal data); a `value_set` probe counts values outside it. | `[open, shipped, returned]` |
| `hazards` | Register IDs of hazards that apply to this field. | `[H-0002]` |
| `evidence` | Optional evidence IDs; without them the field inherits the entity's `evidence`. | `[ev-orders-ddl]` |

A nested field has both `name` (its last segment) and `path` (the full dotted path). Example: `name: request_id`, `path: processing.request_id`.

**A field that is an array (D-057).** A row holds many values of a field with `repeated: true`, and of a field whose path goes through one (`items.sku`, when `items` is an array of records). Such a field is refused where one value per row is meant: in `keys.primary`, a key of `keys.unique` and `keys.version_of`, on both ends of a `join`, in `anchor_reference.field`, and in `first_period` and `discriminator` of a relationship. The finding is `repeated_field`. To state a key or a join of the elements, write an entity of their own, on a view or table with one row per element. One exception: in a `join` that is an expression, the array may be an argument of a function, as in `ARRAY_CONTAINS(web_events.tags, users.id)`; the gate does not check that the function takes an array.

**A join that compares nothing (D-067).** A join in which no condition reads a field of both ends (`track.GenreId > 0 AND genre.GenreId > 0`) says nothing of which rows belong together: every source row that passes meets every target row that passes. For a self-reference it is one in which no condition holds the source row against the target row (`areas.level = 2`). It is refused for every relationship, in a layer or not, also when only one of the joins of a target set is such a join; the finding is `nothing_compared`. A condition that reads both ends in any form is enough: a range, an equality inside `OR`, a function of both. When each source row belongs to one fixed target row (`genre.GenreId = 1`), keep the conditions and let the source name the value: `track.GenreId > 0 AND genre.GenreId = 1 AND CASE WHEN track.GenreId > 0 THEN 1 END = genre.GenreId`. Without the filter of the target the `fan_out` probe counts the rows of every value of the field, not of the fixed one. The gate does not check that the comparison is the right one; the probes count it.

**Drafts.** `fact draft` writes engine-neutral drafts: relationship keys are `to-<target>`, and the engine's own constraint names are kept under `extensions.draft.constraint_name` (key to name). A comment or description the source declares (`COMMENT ON`, an inline column comment, a description option) becomes the proposed meaning, cited by an `inferred` record that quotes it: a comment is a claim, not proof.

### Entity keys

An entity file has `id`, `physical_name`, `grain`, `class`, `status`, `keys` (`primary`, optional `unique`, `current_row_rule`, optional `versions` and `version_of`, optional `expected`), optional `anchor_reference`, `fields`, `relationships`, `evidence` (the IDs of the metadata evidence - the DDL or catalog read - for the entity itself and for every field without its own evidence) and optional inline `records`.

Keys that hold a vocabulary kind are named after the block, because `kind` is the file kind: a source has `source_kind`, a service `service_kind`, a probe `probe_kind`.

### Grain and current-row rule

**Grain.** One sentence that says what one row is. Example: `one row per order`.

**Current-row rule.** A condition that picks the one current row per key when an entity keeps history, versions or soft-deleted rows. It is required when the key repeats (history, soft delete) and the entity is a target of a transitive admission or is read by a consumer. Every consumer applies it, but for an entity whose rows a join picks (`rows: picked_by_join`, section 9, D-053) or of which the layer reads every version (`rows: all_versions`, D-063); a layer lists it so nothing is applied from memory. Example: `deleted_at IS NULL`. An entity that holds one row per thing and leaves no row out has the rule `null`. A table with soft-deleted rows holds one row per thing and has a rule: it leaves the deleted rows out (D-042).

### Entity versions

Whether the table holds more than one row for the same thing. `keys.versions` on an entity states it. It is optional: an entity without it does not say. It is an authored fact and needs evidence like any other: a documented load pattern, or a `key_duplicates` measurement on the key of the thing.

| Value | The table holds | A reader must |
| --- | --- | --- |
| `none` | one row per thing | apply the entity's current-row rule when it has one: it leaves rows out, it does not pick a version |
| `per_change` | a row for each change of a thing | apply the entity's current-row rule to read the state now |
| `per_snapshot` | a copy of every thing for each load | apply the entity's current-row rule, which picks one load |

Example: `versions: per_change` with `current_row_rule: valid_to IS NULL` on a price list that keeps every past price.

```yaml vocabulary:entity_versions
- none
- per_change
- per_snapshot
```

**The fields of a key.** `keys.primary`, each key of `keys.unique` and `keys.version_of` name fields of the entity: a top-level field by its `name`, a nested field by its `path` (`context.user_id`), never by its bare name (D-050). A name that is no field of the entity is a `missing_field` finding. The probes of a key that holds a path are written only for a dialect that reads nested paths; for any other, `fact probe generate` lists the key as skipped.

**The key of the thing.** `keys.version_of` lists the fields that name one thing, whatever its version. It is optional, names fields of the entity, and is allowed only with `versions` of `per_change` or `per_snapshot`. The primary key of such a table often holds the version field too (`product_id, valid_from`), so it can never tie after the rule. With `version_of: [product_id]`, `fact probe generate` groups the `current_row_ties` probe by these fields; without it, by the first `unique` key, or by the primary key when there is none.

An entity with `versions` of `per_change` or `per_snapshot` needs a current-row rule, unless every layer reads it with `rows: all_versions` (section 9, D-063). `fact status` lists, per layer, the entities that have none and are read without that value. The gate does not fail on them. An entity that states `versions: none` may have a rule, as a table with soft-deleted rows does, and is not listed (D-042).

The current-row rule is one fixed condition: it can pick the current version or the newest load, and it cannot pick the version as of a date. A layer that reads the version as of a date says so on the entity, and the join picks it (`rows: picked_by_join`, section 9, D-053).

A rule writes a column bare, with the ID of its entity or with the name of its table, and gives one name throughout. A subquery that compares a row with the current one has to name it: `valid_from = (SELECT MAX(v.valid_from) FROM price v WHERE v.product_id = price_history.product_id)`. The `current_row_ties` probe reads the table under the name the rule gives it. A field that holds fields may have the name of an entity: `genre.closed` is a path of the field `genre` when the entity lists that path, or lists `genre` and has no column `closed`; otherwise `genre` is the table. For a rule that gives two names, or that reads a row of another entity outside a subquery, there is no such query: `fact probe generate` lists it as skipped and says why.

### Service

A **service** is a process that reads or writes entities, with when it runs. Services are authored by hand in 1.0, with evidence from code.

| Kind | Meaning | Example |
| --- | --- | --- |
| `pipeline` | A data pipeline or loader that moves data in or between entities. | a nightly load of orders |
| `scheduled_job` | A job that runs on a schedule and changes data in place. | a cleanup of expired sessions |
| `application` | An application that writes rows as users act. | a web shop backend |
| `manual` | A person who loads or edits data by hand. | a monthly price upload |

```yaml vocabulary:service_kind
- pipeline
- scheduled_job
- application
- manual
```

## 5a. Tenants and environments

**Environment.** A slug that names one copy of the platform, for example `dev`, `test`, `prod`. Any slug is allowed.

**Tenant.** A slug that names one customer, brand or partition of the platform that shares the same structure. Example: `brand-a`.

For each tenant and environment pair the model records two separate facts:

- **`ingest`**: what the configuration accepts - which streams or objects the loader takes in. Evidence comes from configuration (git, api, document).
- **`presence`**: what the data shows - which objects hold rows. Evidence comes from a probe in that environment.

These two facts are never merged into one value. Configuration that accepts an object does not prove rows exist, and rows that exist do not prove the configuration still accepts them.

Example: tenant `brand-a` in `prod` has `ingest` for `orders` (from the loader configuration) and `presence` for `orders` (row count above zero, from a probe).

## 6. Derived values

Derived values are computed by `fact project` and written to `generated/`; for every layer it also writes `semantic/<layer-id>/generated/joins.tsv` (each relationship key the layer lists with source, target, resolved join, cardinality and status, then the rows of each side that find no row on the other side: `source_rows_without_target`, `target_rows_without_source` and `measured_on`, the pin they were read on), which a release carries so a consumer never needs the physical model. Every generated file starts with the header line `# generated by fact project - do not edit`; the `derived-not-authored` stage fails when a layer's join table differs from what `fact project` derives. The schema rejects derived keys in authored files. The counts come from the newest record (section 10) of the relationship's `join_match` probe. A source row finds no partner when its key is null, when a conjunct of the join that reads the source alone leaves it out, or when no target row matches: the source's rows, from the newest `row_count` record of the source entity on the same source and pin, less the probe's `source_rows`, plus its `orphans_left`. A target row finds none when no source row points to it (`orphans_right`); a join with a conjunct that reads the target alone (D-017) leaves the target side `not measured`, since the probe counts only the target rows that conjunct keeps. A count the evidence does not hold is `not measured`; a join with no `join_match` record is `not measured` in all three columns. A count of 0 over no rows shows nothing (D-032), so a side of which the record read no row is `not measured` too (D-037): the source side when the `row_count` of the source is 0, the target side when `target_rows` is 0, or when the record holds no `target_rows` and counts no target row without a source. A count of rows is a whole number that is not negative, and the counts of a record agree: `orphans_left` is at most `source_rows`, `source_rows` is at most the `row_count` of the source, and `orphans_right` is at most `target_rows`. A side whose counts say otherwise is `not measured`: a record that contradicts itself counts nothing. A whole number is read as the record writes it, at any size; a number written with a fraction or an exponent says no exact count from 2^53 (9,007,199,254,740,992) on, and that side is `not measured`. `measured_on` still names the pin of that record. An older result that read rows is not shown in its place. These are the rows an inner join drops; which rows a query keeps is D-031's rule. The counts are not part of an equivalence run's fingerprint (D-027): a new read of the data changes no answer of the layer. `fact lookup --layer` prints the same counts under each join: from the evidence when the folder has `evidence/`, and from the layer's shipped `generated/joins.tsv` when it has none (a release that does not export the evidence).

| Value | Meaning | Written to |
| --- | --- | --- |
| `label` | The domain label the profile assigns to a relationship. | `generated/labels.tsv` |
| `subject_scope` | `direct`, `transitive` or `none` per entity, with its via-path (D-007). | `generated/scope.tsv` |
| `subject_scoped` | Whether an entity's subject scope is not `none`. | `generated/scope.tsv` |
| `scope_basis` | The basis of the first admitted step of a transitive scope. | `generated/scope.tsv` |
| `reachable` | Whether an entity a consumer declares is reachable from the anchor. | `generated/scope.tsv` |
| `residue` | The relationships no profile rule matched. The gate fails when it is not empty. | `generated/residue.tsv` |
| `withheld` | The label given to a target-set relationship whose targets do not agree. | `generated/labels.tsv` |

```yaml vocabulary:derived_value
- label
- subject_scope
- subject_scoped
- scope_basis
- reachable
- residue
- withheld
```

The exact columns of each generated file are in `spec/ALGORITHMS.md`.

**Admission rejection.** Why a `scope_admission` cannot carry scope; written to `generated/scope-rejections.tsv` (`spec/ALGORITHMS.md`, algorithm 2). Any row fails the gate's `scope` stage.

| Reason | Meaning |
| --- | --- |
| `target_set` | The relationship has several targets; scope never passes through a target set. |
| `wrong_mechanism` | The mechanism is not `declared_fk` or `inferred_join`. |
| `reference_end` | One end is a `reference` entity (also used for `anchor_reference` on a reference entity). |
| `weak_evidence` | The relationship or its admission is `unresolved` or `retracted`. |
| `no_current_row_rule` | The basis is `current_row_rule`, but the target has no rule. |
| `non_unique_target` | The basis is `unique_target`, but the cardinality is not `many_to_one` or `one_to_one`, or the relationship states source rows known to meet more than one target row (D-056). |

```yaml vocabulary:admission_rejection
- target_set
- wrong_mechanism
- reference_end
- weak_evidence
- no_current_row_rule
- non_unique_target
```

Example: `orders.placed-by	customer_scoped` is a row in `generated/labels.tsv`.

## 7. Profiles

A **profile** is the domain layer over the core.

- **Subject**: the role of the rows the domain is about, in plain words. Example: `subject: customer`. Optional: a profile without a subject (for example `statistics`) labels from class and mechanism alone and may not use the facets `any_end_subject_scoped`, `all_ends_subject_scoped` or `subject_scoped` (D-015).
- **Anchor entity**: the entity that holds the subjects. A model binds it in `factmodel.yaml`, not in the profile, so one profile fits many platforms (D-012). Example: `anchor_entity: customer`. Required when the profile names a subject, absent when it names none (D-015).
- **Label vocabulary**: the labels the profile may assign. Example: `[customer_scoped, configuration, administrative, lineage, representation, unresolved]`. `withheld` is reserved by the core and is never in a label vocabulary.
- **Facet**: a property of a relationship or its ends that a rule can test: evidence status, mechanism, the class of each end, whether each end is subject-scoped.
- **Rules**: an ordered list of `when` (facets) and `label`. Rules are evaluated in order; the first match wins.
- **Target set**: each target is projected on its own. If all targets get the same label, the relationship keeps it; if not, it is `withheld`.
- **Residue**: a relationship that no rule matches. Residue must be 0 for the gate to pass.

Example: `- when: {mechanism: derivation}` then `label: lineage`.

## 8. Registers

Registers keep the model's history of problems, questions, permanent behaviour and reasons. Entries are never deleted.

| Register | For | Statuses | What closes it |
| --- | --- | --- | --- |
| finding (`F-`) | A problem in the model or the platform to fix. | `open`, `resolved`, `wont_fix` | A change with evidence (`resolved`), or an owner decision (`wont_fix`). |
| escalation (`E-`) | A question for people that the evidence cannot answer. | `open`, `answered`, `withdrawn` | An answer with a named answer source and evidence (`answered`), or an owner note that the question no longer matters (`withdrawn`). |
| hazard (`H-`) | Permanent behaviour of the platform a reader must know. | `active`, `retired` | Evidence that the behaviour no longer exists (`retired`). |
| decision (`D-`) | Why the model is the way it is, including retractions. | `accepted`, `superseded` | A later decision that replaces it (`superseded`). |

**Hazards are not issues.** A hazard is permanent semantics, not a defect. Hazards are never counted as open issues, in `fact status` or anywhere else.

```yaml vocabulary:register_kind
- finding
- escalation
- hazard
- decision
```

```yaml vocabulary:finding_status
- open
- resolved
- wont_fix
```

```yaml vocabulary:escalation_status
- open
- answered
- withdrawn
```

```yaml vocabulary:hazard_status
- active
- retired
```

```yaml vocabulary:decision_status
- accepted
- superseded
```

Example: `H-0001` "Order status `Returned` is set after refund, so a returned order still counts in revenue for that day."

## 9. Semantic layers and consumers

A **semantic layer** is a named set of concepts and measures for one use case, built only on physical facts referenced by ID (D-019). It lives in `semantic/<layer-id>/layer.yaml`, next to its consumer.

| Key | Meaning | Example |
| --- | --- | --- |
| `entities` | The physical entities the layer reads, each with its `current_row_rule` (copied; the gate checks it equals the entity's), optional `role` (the name the layer reads the entity by; below), `rows` (which rows of it the layer reads, from `layer_rows`; below) and `default_filters` (concept ids applied by default). | `{entity: qtrly, current_row_rule: null, default_filters: [disclosed]}` |
| `joins` | Relationship keys only, never SQL; never an `unresolved` relationship; both ends among `entities`. A join of an entity in a role is `{join: <relationship>, from: <role>, to: <role>}` (below). | `qtrly.to-industry` |
| `concepts` | Named filters. One of: `field` with `values` (a value vocabulary); `predicate` (a D-017 expression over the layer's entities); `distinct` (fields on which an entity's rows are made distinct before the layer joins to it); `values_table` (a lookup table: `columns`, and either `rows` written in the layer or the `entity` whose fields the columns are; for example QCEW's `level_matrix`). `required: true`: every query applies it. | `{id: disclosed, predicate: "qtrly.disclosure_code IS NULL", required: true}` |
| `measures` | `expression` over `<entity>.<field>` columns (sqlglot, neutral dialect), `aggregation`, `grain` (`entity`, `fields`), `time` (`field`, `granularity`), `formula_source` (evidence id), `hazards`, `suppressed`, `companion` and `applies` (the predicate concept the measure applies on top of the default filters; below); `rollups` (D-020): the hierarchy relationships the measure must add up over, each with the grain field that holds the code and the concept that marks a suppressed row. | `{id: total_wages, expression: qtrly.total_qtrly_wages, aggregation: sum}` |
| `untested` | Elements of the layer that no passing corpus item uses, each `{kind, id, reason}` (D-023): `kind` from `layer_element_kind`; `id` the entity id or its role, the join ref, the concept id or the measure id; `reason` what needs the element and what would test it (it may cite a probe or an evidence id). Each entry names an element of the layer, once. | `{kind: entity, id: industry_titles, reason: "..."}` |
| `hazards` | Every active hazard the layer inherits: one that applies to an entity or relationship the layer reads, or is listed on a field it uses. | `[H-0001, H-0002]` |

**A side with no space in it (D-017).** A predicate whose every side is written with no space, as `<entity>.<field> = <entity>.<field>`, is read as an equality of two fields, also when a side holds an operator such as `/` or `-`: in `qtrly.total_qtrly_wages/2 = qtrly.taxable_qtrly_wages` the first field is `total_qtrly_wages/2`. A space on each side of the operator makes the text an expression: `qtrly.total_qtrly_wages / 2 = qtrly.taxable_qtrly_wages`. A text with a quote, a parenthesis, a semicolon or a number with a point can be an expression without those spaces, and the `expression` of a measure is read in the same way.

**Which rows of an entity a layer reads (D-053, D-063).** `rows` on an entity of a layer says it. A table with a row for each version of a thing is read in three ways, and each layer says which one it means.

| Value | The layer reads | `current_row_rule` of the item | A consumer must |
| --- | --- | --- | --- |
| `current` | the rows the entity's current-row rule leaves; the default, the same as no `rows` | the entity's, copied | apply the rule the layer lists |
| `picked_by_join` | the row that the one join of the layer to the entity finds: a visit finds the version of a person that held on the day of the visit | `null` | read the entity through that join and apply no current-row rule to it |
| `all_versions` | every row of the table: how many versions it holds, how many persons it has ever held | `null` | apply no current-row rule to it |

```yaml
entities:
- {entity: visit, current_row_rule: null}
- {entity: person_version, rows: picked_by_join, current_row_rule: null}
joins:
- visit.to-version-of-the-day   # person_id is equal, and day lies between valid_from and valid_to
```

```yaml vocabulary:layer_rows
- current
- picked_by_join
- all_versions
```

With `picked_by_join` the item's `current_row_rule` is `null`, though the entity has a rule. The gate allows it when the entity has a rule and exactly one join of the layer reaches it as its target: a relationship from another entity, `many_to_one` or `one_to_one`, with a single target. For any other the stage `layers` fails with `rows_not_picked`, and with `current_row_rule` when the item still lists a rule. The rule is left out whole: a part of it that leaves out deleted rows goes too, so a join that must not find them says so in its own condition. That the join finds one row is the promise of its cardinality, and its `fan_out` and `join_match` probes measure it: `fact status` judges such an entity by the join and lists no `current row rule` for it. A join that states source rows known to meet more than one target row (`expected.repeated_rows`, D-056) is allowed and repeats those rows: a measure at that grain needs an answer of the layer, as over any such join (below). A query that reads the entity without the join reads every version, and so does a measure whose grain is that entity. The reference of a corpus item that does so is an `error` (D-062, below); no check sees it in the consumer's own SQL or in the measure.

With `all_versions` the layer reads every version on purpose, and a question about every version is asked of such a layer. The item's `current_row_rule` is `null` too (code `current_row_rule`). The gate allows the value when the entity has a current-row rule or states `versions` of `per_change` or `per_snapshot`; for any other the stage `layers` fails with `rows_not_versions`. A measure whose grain is that entity names a version: `grain.fields` holds every field of `keys.primary`, or of one key of `keys.unique`; otherwise the stage fails with `version_grain`. A grain of `[person_id]` names a person, and the measure runs over versions. A grain names no nested field, so for an entity whose every declared key holds one the stage does not ask and prints a `not checked` line. The joins to the entity are not limited: one by the identifier alone finds every version and repeats the fact, and the layer answers for it as for any such join (D-060, below). `fact status` names each entity of which a layer reads every version, and lists no `current row rule` for it.

```yaml
entities:
- {entity: person_version, rows: all_versions, current_row_rule: null}
measures:
- id: versions_kept
  meaning: Versions of persons the table holds.
  expression: person_version.state
  aggregation: count
  grain: {entity: person_version, fields: [person_id, valid_from]}
```

**An entity in more than one role (D-053, D-063).** A layer that reads an entity in two ways lists it twice, each time with a `role`: the version of a person on the day of a visit beside the current one, or an employee beside the manager of that employee.

```yaml
entities:
- {entity: visit, current_row_rule: null}
- {entity: person_version, role: person_at_visit, rows: picked_by_join, current_row_rule: null}
- {entity: person_version, role: current_person, current_row_rule: valid_to IS NULL}
- {entity: person_version, role: every_person, rows: all_versions, current_row_rule: null}
joins:
- {join: visit.to-version-of-the-day, to: person_at_visit}
- {join: visit.to-person, to: current_person}
concepts:
- {id: state_on_the_day, field: person_at_visit.state}
- {id: state_now, field: current_person.state}
measures:
- id: versions_kept
  meaning: Versions of persons the table holds.
  expression: every_person.state
  aggregation: count
  grain: {entity: every_person, fields: [person_id, valid_from]}
```

A role is the name the layer reads the entity by, and the entity id is the name of an item without one. It stands for the entity in each field, predicate, expression and grain of the layer (`current_person.state`), under `untested` and in the coverage. `from` and `to` of a join name the role of its source and of its target; an end that is left out is the entity id. A join from a role is named with the role in place of the entity id: `patient.to-manager` for `person.to-manager` from the role `patient`. A role is a plain SQL name, a lower-case letter and then lower-case letters, digits and `_`, at most 64 characters, because it is the alias of its table in SQL.

Each rule of this section holds for each role as for an entity of its own: which rows it reads, the joins that reach it, the grain of a measure, the answers for a join that repeats rows. A hazard and a probe stay on the entity or the relationship, so each role inherits the hazards, and a role adds no probe. A hierarchy under `rollups` is a relationship key. The stage `layers` fails with `role_conflict` when a role is given twice, when it is the id of another entity of the model, when an entity stands more than once and an item of it has no role, or when a relationship joins twice from one role; and with `unknown_role` when `from` or `to` names a role that no item has or that reads another entity, or when `to` stands on a relationship with a set of targets. The other checks of the layer wait until its names are clear. A role that no join of the layer reaches is allowed: a count of versions needs none. `fact lookup --layer` names the entity of each role. Both exports write a role as a table of its own (`docs/exporters/round-trip-notes.md`).

```yaml vocabulary:layer_element_kind
- entity
- join
- concept
- measure
```

```yaml vocabulary:measure_aggregation
- sum
- count
- count_distinct
- avg
- min
- max
- none
```

`none`: the expression is already an aggregate or a ratio of aggregates (for example a weekly wage computed from summed wages and summed employment).

```yaml vocabulary:time_granularity
- day
- month
- quarter
- year
```

**Suppressed cells.** What a measure does with rows the platform withheld (QCEW `disclosure_code = 'N'`): `exclude` (the measure applies a concept that leaves them out; `companion` names the measure that counts them), `include` (they count as stored), `not_applicable` (the platform withholds nothing).

**The predicate a measure applies (D-071).** With `suppressed: exclude` a measure applies the predicate concepts among the default filters of the entity of its grain. A measure that needs one more names it under `applies`, the id of one predicate concept of the layer. In QCEW the change over the year has a disclosure flag of its own, so the measure of the change leaves out more rows than the measure of the level:

```yaml
concepts:
- {id: disclosed, predicate: "qtrly.disclosure_code IS NULL", required: true}   # a default filter of qtrly
- {id: disclosed_oty, predicate: "qtrly.oty_disclosure_code IS NULL"}
measures:
- id: oty_employment_change
  expression: qtrly.oty_month3_emplvl_chg
  aggregation: sum
  grain: {entity: qtrly, fields: [area_fips, own_code, industry_code, size_code, year, qtr]}
  suppressed: exclude
  companion: suppressed_oty_cells
  applies: disclosed_oty
```

The key adds to the default filters and replaces none; a measure without it applies the default filters alone. The companion is read without the predicate, because it counts rows the predicate leaves out. The stage `layers` fails with `bad_applies` when the concept is not in the layer, has no `predicate`, or reads a field of another entity than the one of the measure's grain (in a layer with roles, of another role); when the measure's `suppressed` is not `exclude`; and when its `companion` is a measure at another entity. It does not ask that the companion counts every row the predicate leaves out: in QCEW the rows with `-` are no record, so they are left out and not counted.

```yaml vocabulary:suppressed_handling
- exclude
- include
- not_applicable
```

A **consumer** is the agent, SQL generator or knowledge base that reads a layer or a release (`semantic/<layer-id>/consumer.yaml`): `layers`, `corpus` (`location` relative to the layer folder, or a `pin` for a corpus kept outside the repository), `threshold` (default 0.9, D-021) and `interface` (`<path>:<function>`, the `compile(request, layer) -> sql` entry point, path relative to the model root). The layer is correct when the consumer gives the same answers as the platform at its threshold.

**Rows a query keeps (D-031).** A query keeps every row of the grain of its measure. A row is removed only by a filter the request asks for, or by a concept the layer marks `required: true`. A join, a filter or a grouping the request did not ask for removes no row: a consumer joins an entity the request does not need only by a join that keeps every row of the grain, or not at all. A request that names a value of a concept, or asks rows by a concept, asks for that filter or that grouping; a row with no value for the concept belongs to no value. The rule holds for the consumer and for the references of a corpus alike. The gate runs no consumer and reads no request; it reads the references for a join that may drop rows (D-034, below). When the consumer and a reference remove the same rows in a way that check does not see, the item passes.

The gate stage `layers` checks every rule in this section; a layer at `status: reviewed` needs an accepted equivalence run that proves it (D-021) and holds coverage; the stage computes the counts, the share, the unexplained items and the verdict of that run again from its items, for the items of the corpus and the threshold of the consumer, and its coverage again from the references of the corpus, and a run that says another thing proves nothing (`inconsistent_accepted`; a corpus named by a pin is not opened, so the run is compared with its own items only and its coverage is taken as written, and regressions are not computed again), and every enforced element that no passing corpus item uses needs an `untested` entry (D-023). Enforced elements are entities, joins the trace evaluates, concepts in the `field` form and measures; predicate concepts and elements the trace does not evaluate never need one, and an entry for them is allowed. An entry that names an enforced element a passing item uses is stale and fails. A pass by `expect: empty` is no passing item here (D-043), and a reviewed layer's accepted run says of each passing item in `same_rows` or `same_count` whether its reference read a row (`no_reference_read`).

**Equivalence corpus.** One YAML file per item in the layer's corpus folder (`semantic/<layer-id>/corpus/`, never read as a model file): `id`, `request` (the consumer's input, a map), `reference` (the platform's own answer: SQL in the neutral dialect that names tables by entity id), `mode`, `note`, `tags`, and for an item the consumer may fail, `known_gap` (the reason) or `finding` (the finding that records it, D-021). An item whose right answer holds no value says so with `expect: empty` (block `corpus_expectation`, D-043; below). `fact equivalence run` compiles each request with the consumer, binds entity ids to physical names, runs both sides and compares; it writes `generated/equivalence-<layer>.md` and `equivalence/last-run.json`, outcomes and counts only. `fact equivalence accept` copies the last run into `equivalence/accepted.json`; an item that passed there and does not pass now is a regression. Each run also traces the reference SQL of every item: the **trace** of a query is what it uses of the layer, read from the SQL text by sqlglot (entities, `entity.field` references with aliases resolved and lineage followed through derived tables and CTEs, joins, concepts, measures), with model identifiers only; a column it cannot attribute is counted as unresolved, never guessed. Only what the query reads counts: a CTE or derived table that no read query names, and the tables in it, are not used. A table may be named by its entity id or, where no entity id has that name, by the last part of an entity's physical name. **Coverage** counts, for every entity, join, concept and measure of the layer, the items whose reference uses it and how many of those pass. A join counts in one of two classes: **as declared** (the relationship's own condition between the two base tables) or **otherwise** (both entities occur but are not joined by that condition, for example through a de-duplicated subquery or in two unrelated subqueries); `otherwise` is a weak match, shown apart in every output, and still counts as used. A join whose relationship is a target set or whose condition the trace cannot read is **not evaluated**. Concepts are evaluated in the `field` form, and in the `predicate` form **as written**: the predicate is found only when the query writes the same condition, so an equivalent condition written otherwise (QCEW's references write a county as `LIKE '10%'`, the concept as `substr`) is not found. A predicate concept that no item uses is therefore listed as **not found as written**, never as not exercised. A concept in another form is not evaluated, never counted as zero. The measure match is weak: every field of the expression and its aggregate function occur. An element no item uses is **not exercised**; an element that some item uses and no passing item uses has **no passing item**; both lists name any rollup or other layer key that refers to the element. For an item that does not pass, the report says what only the consumer's query or only the reference uses. Coverage goes to the report and to the `coverage` key of the layer's entry in `last-run.json` (`elements`, `exercised`, `not_exercised`, `not_found_as_written`, `no_passing_item`, `tested`, `tested_by_no_row_only`, `not_evaluated`, `unresolved_items`); `fact equivalence accept` copies it into `accepted.json`, where the gate reads it (D-023). An item id is an authored name that appears in every output, so it must not carry a value from a real platform; the examples' ids carry synthetic values only.

**Accepted run (D-027).** An accepted run proves the layer, the consumer and the corpus as they were when the run was made. Every run records a `fingerprint` of the files it read, a `scheme` number (1) and four SHA-256 hashes over canonical JSON (sorted keys, UTF-8; text read with LF line ends): `layer`, the parsed layer file without `status` and `untested`; `physical`, each layer entity's id and `physical_name` and the rows of the layer's join table; `consumer`, the parsed `consumer.yaml` and every file in the interface's folder and below (without dot files and `__pycache__`; the interface file alone when that folder is the model root); `corpus`, each item's `id`, `request`, `reference`, `mode`, whether `known_gap` is set, and `finding` (`note` and `tags` are left out). A comment, the key order or the layout of a file changes no hash. A change to what a part covers raises the scheme, and a fingerprint of another scheme counts as none. Beside it, a run lists the consumer's files with their hashes (`consumer_files`), so a message can name the file that changed. A corpus kept outside the repository is named by its `pin` in `consumer.yaml`: a new pin changes the `consumer` part, and the `corpus` part is recorded but not compared. `fact equivalence accept` refuses a consumer that names no corpus, and a last run whose fingerprint differs from the files now; the script of `fact equivalence script` prints the fingerprint as its first output line, and `fact equivalence run --results` refuses results without it or with another one; both take `--corpus`, and then compare all four parts on that folder. A reviewed layer fails the gate's `layers` stage when its accepted run holds no fingerprint (`no_fingerprint`) or one that differs from the files now (`stale_accepted`, naming the parts, the consumer's files added, removed or changed, tracked by git or not, and the corpus item ids added or removed); the coverage checks of D-023 are then skipped for that layer. The fingerprint covers files, not the rows a run read or the framework version that ran it.

```yaml vocabulary:equivalence_mode
- same_rows
- same_count
- same_predicate
```

```yaml vocabulary:corpus_expectation
- empty
```

**An item whose reference read no row (D-043).** A run gives each item one of four outcomes: `pass`, `fail`, `error`, `empty`. In `same_rows` and `same_count`, an item whose comparison holds and whose reference read no row (below) is `empty`: it compared no value. `empty` is not a pass: it does not count towards the share and stays among the items the share is taken over; without a `known_gap` or a `finding` it is unexplained; and an item that passed in the accepted run and is `empty` now is a regression. In these two modes an item passes only when the run knows that its reference read a row; when the run cannot tell, the item is an `error` with the detail `the run could not tell whether the reference read a row` (results of a script whose count of values is missing or failed, for a reference that returned a row). An item marked `expect: empty` says that no value is the right answer: it passes when its reference read no row and the comparison holds, and is an `error` when its reference read a row, whatever the consumer gave (`the item expects an empty answer and the reference read a row`). Such a pass counts towards the share and tests no element: coverage does not count it among the passing items of an element. `expect` is refused on a `same_predicate` item, which compares no result and whose outcome no row changes. A run records `expect` beside the outcome of an item that carries it, and `counts` holds `empty` only in a run that has such an item, so a run without one is written as before. The `corpus` part of the fingerprint covers `expect`; an item without it hashes as before (D-027). The gate computes the outcome again from the accepted run: a `pass` in these modes on `reference_read: false` without the mark, a `pass` by the mark without `reference_read: false`, an `empty` that is not an unmarked item of these modes with `reference_read: false`, or a recorded `expect` that differs from the corpus item, fails with `inconsistent_accepted`. A reviewed layer whose accepted run holds a passing item in these modes that does not say whether its reference read a row fails with `no_reference_read`: a run accepted before the record is run and accepted again, and `fact migrate` names the layer.

**The cause of a query that failed.** On a local run (`fact equivalence run` without `--results`), the consumer's query or the reference of an item of `same_rows` or `same_count` can fail, also because the database does not answer. Unless the item is already an `error` for another reason (the consumer gave no SQL, SQL that does not parse, a reference that is refused for how it is written), it is then an `error` with the detail `<side> query failed: <code>` or `<side> query failed: <code> (<explanation>)`. `<side>` is `consumer` or `reference`; when both fail, the consumer is named, with its cause. A query with a `JSON_EXTRACT` of several paths that cannot be written for DuckDB in full is not run: in place of the code the detail says so, and it can name the function, the kind of query or the kind of path where that was found: a function by the name that sqlglot has for it, and sometimes the one around it. The text of the engine is never printed, since it can hold a value of a table or a part of the address. `<code>` is read from the error that SQLAlchemy wraps, which is that of the driver when the driver refused the query, or from the raised error when it wraps none. It is the first of these that the error has in its proper form: `SQLSTATE` and five characters, each a digit or a capital letter; the error name of SQLite, such as `SQLITE_CANTOPEN`, of capital letters, digits and underscores; the name of the class of the error, such as `OperationalError`, of letters, digits and underscores, the first no digit; otherwise the word `error`. Letters and digits are those of ASCII. The explanation comes from this table, by the code, on any engine; a code that is not in it is printed alone. It names the common causes of its code, not every one. Only for `SQLITE_ERROR`, which SQLite gives for many causes, is the text of the engine read too: it is compared with five patterns to choose the explanation, and is not printed. When the wrapped error, or a code or a text that has to be read to choose the detail, is there and cannot be read, the detail is `<side> query failed` alone.

| Code | Explanation |
| --- | --- |
| `SQLSTATE 42883` | no function or operator of this name takes arguments of these types |
| `SQLSTATE 42P01` | no table or view of this name |
| `SQLSTATE 42703` | no column of this name |
| `SQLSTATE 42702` | a column name that more than one table of the query has |
| `SQLSTATE 42601` | SQL that the engine does not accept as written |
| `SQLSTATE 42803` | a column that is neither grouped nor aggregated, or an aggregate where none is allowed |
| `SQLSTATE 22P02` | a value that cannot be read as the type asked for |
| `SQLSTATE 22012` | a division by zero |
| `SQLSTATE 22003` | a number out of the range of its type |
| `SQLSTATE 21000` | a subquery gave more than one row where one value is asked for |
| `SQLITE_ERROR`, text begins `no such function:` | no function of this name |
| `SQLITE_ERROR`, text begins `no such table:` | no table or view of this name |
| `SQLITE_ERROR`, text begins `no such column:` | no column of this name |
| `SQLITE_ERROR`, text begins `ambiguous column name:` | a column name that more than one table of the query has |
| `SQLITE_ERROR`, text begins `near ` and ends `: syntax error` | SQL that the engine does not accept as written |
| `SQLITE_ERROR`, any other text | none |
| `SQLITE_CANTOPEN` | a database file that could not be opened |
| `CatalogException` | no table, view, function, type or schema of this name |
| `BinderException` | the engine read the SQL and cannot resolve a part of it: a name, a type, a grouping or a position |
| `ParserException` | SQL that the engine does not accept as written |
| `ConversionException` | a value that cannot be converted to the type asked for |
| `IOException` | a file that the engine could not open or read |
| `NoSuchModuleError` | an engine that no installed driver serves |

**Threshold (D-021).** A consumer proves its layer when the share of items that pass in `same_rows` or `same_predicate`, over items not marked `known_gap`, is at least its `threshold` (0.9 by default); no item regresses against `equivalence/accepted.json`; and every item that does not pass has a `known_gap` or a `finding`. A layer may be `status: reviewed` only when its accepted run proved it.

`same_rows`: equal result sets as multisets (order ignored, duplicates kept). Two numbers are the same when a whole number is equal, when numbers of size 1 or more are equal to six decimal places, and when smaller numbers are equal to 7 significant digits; a number below 1e-12 is 0, and NaN is the same as NaN, as `EXCEPT` has it on DuckDB, SQLite and PostgreSQL (D-030). A column that one side returns as floats is compared as floats, as `EXCEPT` does on DuckDB and PostgreSQL, so an integer or a decimal number is the same there as the float it becomes. A number and a text are never the same; `1.0` and `true` are. `same_count`: equal row counts. `same_predicate`: equal normalised ASTs (lower-case identifiers, no quoting, sorted conjunctions, literals kept); no result is compared. On a local run the reference alone runs, to record whether it read a row (below), and a reference that does not run changes no outcome.

**A reference that read no row.** The consumer and the reference return the same rows when both return none, and a consumer that reads the wrong table passes such a comparison too. Every run therefore records, for each item, whether its reference read a row: the optional key `reference_read` (`true` or `false`) beside `mode` and `outcome` in `last-run.json` and `accepted.json`; a fact, never a row or a count. A reference **read no row** when it returned no row, or only rows that hold no value: NULL in every column, or 0 in a column that is a plain `COUNT` (with or without `FILTER`). That is the one row an aggregate over no row returns. The key is left out when the run could not tell: the reference did not run or does not parse. It is recorded in every mode and for every outcome, for an item that is an `error` or a known gap too. On a local run the rows the comparison read are judged, and the reference of an item that compared no result (`same_predicate`, a consumer that gave no SQL) runs once for the record. The script of `fact equivalence script` asks one more count per reference, on a line of its own (`run_reference`; the output line names the item under `reference` and holds the measurement key `reference_values`, the distinct rows of the reference that hold a value, 0 when it read no row); when the count fails, a reference that returned no row at all is still told (`reference_rows` is 0), and an item whose reference returned a row is an `error` (D-043). Results of a script written before the count are read the same way. Coverage lists the elements whose every passing item read no row (`tested_by_no_row_only`), and the report has the section **Tested only by items whose reference read no row**. The report names the items (`Items whose reference read no row: <n> of <items>`) and the items the run could not tell; `fact equivalence run` prints the count when it is above 0. `fact status` prints the block `accepted equivalence runs`: for each layer with an accepted run, the number of its items, of those whose reference read no row, of those that do not say (`not recorded`: every item of a run made before the record), and of the elements tested only by items whose reference read no row, with the items and the elements named and a next action for each kind. The outcome of an item in `same_rows` or `same_count` reads the record (D-043, above); for a `same_predicate` item nothing reads it. The check reads the result, and for a `COUNT` the outermost SELECT of the reference. So "read no row" says that the reference returned no value, not how many rows the engine read: a reference that read rows and returned only NULLs is named, and so is a `COUNT` of a column that is NULL in every row read, or a `COUNT(*) FILTER (...)` whose filter keeps no row. It does not name a reference over no row that still returns a value: a `COUNT` inside an expression, an aggregate made a value by `COALESCE(SUM(...), 0)`, a literal column beside the aggregate, a `COUNT` in a set operation or behind `SELECT *`; on the script path a reference that selects `*` is judged by its row count alone. A local run asks once whether the engine answers before it runs a reference for the record; when it does not, the items are left without the key and the run goes on.

**A reference that repeats rows (D-029).** A join **repeats** the rows of the entity on its one side: the target of a `many_to_one`, the source of a `one_to_many`, both ends of a `many_to_many` or an `unknown`, and the source of a `many_to_one` or `one_to_one` that states source rows known to meet more than one target row (`expected.repeated_rows`, D-056); an entity is also repeated when an entity reached from it through the joins is repeated further on. A self-reference and a target set are not evaluated. A measure a repeated row changes is one with aggregation `sum`, `count` or `avg`, or a formula (`none`) that holds an aggregate a repeated row changes: any but `MIN`, `MAX`, `MIN_BY`, `MAX_BY`, `ANY_VALUE`, a logical `AND` or `OR`, an approximate distinct count and an aggregate over `DISTINCT` values (D-060). When the reference of an item aggregates such a measure in a query whose joins repeat the rows of its grain, the item is an `error` with the detail `the reference repeats rows: <measure> over <join>`, in every mode, on `fact equivalence run` and on `--results`, whatever the consumer gives. An aggregate that a measure with aggregation `sum`, `count` or `avg` declares, over the same value columns, all of them fields of the entity of that measure's grain, is not held against a formula that holds it too when the joins of the query do not repeat that grain: it adds each value once, and it is still held against every measure that is no formula. The check reads the SQL text: a derived table or CTE that reads one table row for row stands for that table, a join condition is compared with casts and `+ 0` taken off, an aggregate by the columns whose values it adds (a `CASE` or `IIF` that only tests a column does not count it), SQLite's `TOTAL` is a sum, and a join is not counted when its many side is kept to one row per join key, by a `GROUP BY` of a key of that side whose aggregates no outer query adds up again, or by the key compared with the `MIN` or `MAX` of the key per group (`IN` or `=`, the group named by `GROUP BY` or tied to the outer query). For the stated rows of D-056 the side to keep to one row is the target, and only a column the join holds equal to a value of the source or to a constant counts as its join key; a key of that target the join holds so in full, or a primary key with stated duplicates (`keys.expected`), is known to repeat and keeps nothing to one row. It misses five forms: an `OR` in the join condition, the many side through a derived table or CTE that does more than read one table row for row, a sum in a CTE that is then joined, `COUNT(*)` for a count measure, and the grain entity named twice. A right reference that keeps the many side to one row per key in another way, for example with `NOT EXISTS`, is flagged: the item is an `error`, which a finding on the item answers. Two gate codes of the `layers` stage follow: `repeated_reference`, when the accepted run of a `reviewed` layer counts as passed an item whose reference repeats rows (read from the files when the fingerprint holds; a corpus named by a pin is not opened), and `second_path`, for every layer, `draft` too, when a join reaches an entity the joins before it already reach, or an entity reaches itself: a field is named `<entity>.<field>` and cannot say which of two ways it means, unless the layer lists the entity once for each, in a role of its own (D-053, above). A hierarchy named under `rollups` is not a join of the layer. The equivalence report has a section **Measures a join of the layer repeats**, with each such measure, its aggregation, its grain, the joins and the hazards it names; `fact lookup --layer` says `repeated by <joins>` under the measure, and the Ossie export a note and a line of `ai_context`. `fact migrate` names the layers each code stops.

**What a layer says about a join that repeats a measure (D-060).** For each measure a repeated row changes and each join of the layer that repeats the rows of its grain, the layer has an **answer** or none. The entity that counts is the one whose rows **multiply**: the far end of the join, seen from the measure's grain (for a join reached through other joins, the end farther from the grain). An answer is, in this order: a concept of the layer with `distinct` whose every field belongs to that entity, marked `required: true`; where there is none, a hazard with status `active` that the measure names under `hazards` and whose `applies_to` holds the join or that entity. A `distinct` concept on that entity that is not required is named as `present, not required` and is no answer. A concept on the grain's own entity, a hazard on the grain's own entity, a hazard the measure does not name and a retired hazard are no answer. The equivalence report says it in the part **What the layer says about each join** of the section above, with the count of pairs with no answer; `fact lookup --layer` in a line for each join under `repeated by`; `fact status` in the line `pairs of a measure and a join that repeats it, with no answer in the layer`, with each layer that has such a pair, its pairs and those with no answer, and one next action per layer. In a `reviewed` layer each pair with no answer fails the gate: code `unanswered_repeat` of the `layers` stage, one finding per pair, whatever makes the join repeat (a `many_to_many`, an `unknown`, the one side of a join, or `expected.repeated_rows`). A `draft` layer is not stopped. The gate reads the pairs `fact status` lists, from the layer, its relationships and the hazards, so the rule holds with no corpus item over the join and for a corpus named by a pin. The rule reads the files: it says that an answer is stated, not that it removes the repetition nor that a consumer applies it. Nor does it read the rules of the layer: a `many_to_many` join to a table of versions needs an answer though the current-row rule leaves one row; with the rule in the join text the join is `many_to_one`. A self-reference and a target set are not evaluated and give no pair, and neither does a join reached only through one: for a `reviewed` layer with a measure a repeated row changes the stage prints a `not checked` line that names the join and says so. No outcome, share or verdict of an equivalence run reads the answers. `fact migrate` names the layers the code stops.

**A measure that reads another entity and no field of its grain (D-064).** The two paragraphs above take the grain of a measure as it is written. A measure can have the grain of one entity and read only another: `COUNT(person.person_id)` at the grain of a visit counts a person once for each visit. A measure has this form when a repeated row changes it (D-060), its expression reads no field of the entity of its grain, and it reads an entity whose rows the joins of the layer repeat on the way to the grain (D-029, seen from that entity). A field counts as read wherever it stands: as a value, in a condition only (the test of a `CASE` or an `IF`, a comparison, the argument of `COUNT_IF`, a `FILTER`), or in an aggregate of a formula that no repeated row changes, as in `COUNT(*) / COUNT(DISTINCT person.person_id)`. `COUNT(*)` alone reads no field and does not have the form. A join that promises one row of the grain for a row of the entity repeats nothing. A set of targets is read by its declared cardinality; where no join of the layer leads from the entity to the grain, the measure has the form. The form may be meant, as in the average age of a patient over visits, so the layer is asked to say so: the **answer** is a hazard with status `active` that the measure names under `hazards` and whose `applies_to` holds that entity or a join that repeats its rows. A hazard on the entity of the grain and a `distinct` concept are no answer. A measure that counts rows of its grain needs none when it counts a key field of the grain: `COUNT(CASE WHEN person.state = 'A' THEN visit.visit_id END)`. In a `reviewed` layer each such measure with no answer fails the gate: code `unanswered_grain` of the `layers` stage, one finding for each measure and entity. A `draft` layer is not stopped. `fact status` lists the measures in the block `measures that read another entity and no field of their grain`, with the joins and the answer of each and one next action per layer, and `fact lookup --layer` says `reads <entity> and no field of its grain <entity>` under the measure; neither prints anything for a layer without one. The rule reads the layer, its relationships and the hazards. It says that an answer is stated, not that it is true. It does not see a measure that also reads a field of its grain, or a `COUNT(*)` that is meant as a count of another entity. No outcome, share or verdict of an equivalence run reads it. `fact migrate` names the layers the code stops.

**A reference that may drop rows (D-034).** In one SELECT of a reference, a join written as the layer declares it reaches an entity of which the query reads no field but in the conditions of such joins, and no entity behind it is read either: the join can only remove rows. It is flagged when it is an inner join (`JOIN ... ON`, or its condition in `WHERE`), or a `LEFT JOIN` written from the entity that is not read, and the model does not show that it keeps every row of the side it is joined from: the count of that side in the layer's join table (`source_rows_without_target` or `target_rows_without_source`, section 6) is above 0, or is `not measured`. A result that read no row of that side is `not measured` there (D-032, D-037), and so is the target side of a record that holds no `target_rows`. The count is that of the newest `join_match` result on any source and pin, not of the rows the run read. A `LEFT JOIN` to the entity that is not read keeps the rows; an inner join behind it is flagged when that `LEFT JOIN` left rows without a partner or has no count. The item is then an `error` with the detail `the reference may drop rows: <join>: <why>`, in every mode, on `fact equivalence run` and on `--results`, whatever the consumer gives. The request is not read: a request that asks rows by a concept makes the reference read the field of that concept. The check reads the SQL text as the check of D-029 does (a derived table or CTE that reads one table row for row stands for that table) and the counts of whole tables. It does not see a reference that reads a field of the joined entity in a filter or a grouping the request did not ask for (a field read in `ORDER BY` alone does not count as read), nor the consumer's own SQL. It does not evaluate a `RIGHT` or `FULL` join, a join in parentheses, a join through a derived table or CTE that does more than read one table row for row, a join not written as the layer declares it, a SELECT where the entity is named twice, a SELECT that reads `*` over the join, or one that holds an aggregate over no column, such as `COUNT(*)`. A right reference is flagged when the join leaves out rows of which none is in its answer, or when the join is written to say that a row has a partner: the item is an `error`, which a finding on the item answers. The gate code `dropped_reference` of the `layers` stage follows: the accepted run of a `reviewed` layer counts as passed an item whose reference is flagged (read from the files and the evidence when the fingerprint holds and the run says what its items give; a corpus named by a pin is not opened). A new `join_match` result can so fail an accepted run that no file change made stale. `fact migrate` names the layers the code stops.

**A reference that misses the join that picks rows (D-062, D-068).** A reference that reads an entity with `rows: picked_by_join` reads it through the join of the layer that picks its rows. Each table of the entity in the query is judged on its own, and three answers are possible. The join is in the query for this table as the layer declares it, in `ON` or `WHERE`, each part compared as written, with the two sides of an equality in either order: nothing is said. The join cannot be there: the item is an `error` with the detail `the reference misses the join that picks its rows: <join>: <entity> is read, and` and one of two reasons. The first is `<entity> is not`: the entity the join comes from is not read, every table of the query is the table of an entity of the model, and none may be the table of that other entity under another name. The second is `no condition there is on a field by which the join picks its rows (<fields>)`, with `is read a second time` for a table beside one that has such a condition: by the identifier alone, in a second alias, a scalar subquery, a branch of a `UNION`. The fields are those of the declared condition that it does not only compare with a field of the other side, such as `valid_from` and `valid_to`. A condition on another field of a declared key, or on a column the entity does not declare, may pick a row too, so such a table is no error; where the declared join holds equalities alone, so may one on any field that `keys.version_of` does not name. Any other field but the identifier may pick a row where it meets a field of another table in a condition, as in `visit.number = person.number`, or in a function that can choose, as in `GREATEST(0, SIGN(visit.day - person.start_day))`; a condition on it alone (`person.state = 'MA'`) picks none, and neither does a value worked out with it (`visit.amount * person.weight`). A condition is a comparison, `ON`, `WHERE`, `HAVING`, `QUALIFY`, `CASE`, `FILTER`, a window, the order by which `LIMIT`, `OFFSET` or `DISTINCT ON` takes the first rows, `ARG_MAX`, `INTERSECT` or `EXCEPT`, at any place of the query; a field only given out is none. The error holds in every mode, on `fact equivalence run` and on `--results`, whatever the consumer gives and whatever the query aggregates. Anything else is **unverified**: the join in another form (the sides of a comparison swapped, a cast, `COALESCE`, `BETWEEN`, a stored key, another pair of dates, a derived table or CTE around the entity it comes from), a table of no entity in place of the one the join comes from, a table that one of the two entities and a third one describe, a condition of the join the trace cannot read, SQL that does not parse, and a query that holds the join and keeps rows it leaves out (D-066, below). An unverified item keeps the outcome its comparison gives, and no run or gate fails on it. `fact equivalence run`, the section **Entities whose rows a join picks** of the report and `fact status` name each one with the reason, for a `draft` layer too. The trace does not compare conditions, so a right join written in another way is unverified, and so is a condition on a date that picks nothing (`valid_from >= 0`); write the join as the layer declares it. A condition beside the declared one is not judged. A table in a subquery that belongs to the current-row rule of another entity of the layer is part of that rule and is asked for no join. A reference that reads no such entity is asked nothing. A right reference that is an `error` is answered by a finding on the item. The gate code `missing_picking_join` of the `layers` stage follows: the accepted run of a `reviewed` layer counts as passed an item whose reference is such an error (read from the files when the fingerprint holds and the run says what its items give; a corpus named by a pin is not opened). For the passing items that are unverified the stage prints a `not checked` line.

**A reference that keeps rows the picking join leaves out (D-066).** A query can hold the declared join and still read the rows of the entity that no row of the other side **meets**: an outer join that keeps the entity, `NOT EXISTS`, an `ANTI JOIN`, a count per row of the entity in a subquery. "Persons with no visit" then counts versions. The check follows one such row through the text of the query, from each place where the entity stands in the whole declared condition. A table that an outer join leaves empty beside it holds NULL in every column, a subquery that would need the other row returns none, and a `COUNT` over nothing is 0. `NULL IN` a subquery may be false, since the subquery may return no row. An empty row of another outer join whose place the row may take counts as changed. A condition that cannot be true for the row takes it out, in `ON`, `WHERE`, `HAVING` or an outer query: `visit.id IS NOT NULL`, `visit.amount > 10`, `COUNT(visit.id) > 0`. When the row changes no part of the answer, nothing is said. When it can, the item is **unverified** with the reason `<join>: <entity> is read, and the query keeps the rows of <entity> that no row of <entity> meets`; for a form the check does not read, `the trace cannot tell whether the query keeps` them. The item keeps its outcome, and no run or gate fails on it. A value the text does not give may be anything, so a right reference can be named: a sum by state over `person LEFT JOIN visit` is right in its totals and may show a state that no visit meets. A second read of the entity without the join is judged on its own (above). A column that `GROUP BY` does not name, which SQLite reads from any row of the group, is not judged. A question about things that no fact meets belongs in a layer, or in a role, that reads the entity with `rows: current` or `rows: all_versions`.

**A reference that reads an entity in a role (D-063).** In the SQL of a corpus item the table keeps the entity id, and its alias names the role: `JOIN person_version AS current_person`. The trace takes the role for an entity of its own, so the checks above, the coverage and the lists of a run speak of roles. Where the layer lists the entity once, its table is read in that role under any alias. Where the layer lists it more than once, an alias that is none of its roles does not say which rows are meant: the item is an `error` with the detail `the reference does not say in which role it reads: <entity>: it is read under a name that is none of its roles: <roles>`, and nothing else is asked of it. A table inside the current-row rule itself, as in `day = (SELECT MAX(day) FROM person_version)`, is part of the rule and needs no role.

A reference that reads a role with `rows: current` applies its rule. Each table of the role is judged on its own, and three answers are possible, as for a join that picks (above). The rule is in the query as the layer writes it, in `ON` or `WHERE`, each part compared as written, with the two sides of an equality in either order, and a row it leaves out cannot change the answer (followed as in D-066): nothing is said. No condition of the query is on a field of the rule: the item is an `error` with the detail `the reference misses the rule that picks its rows: <role>: it is read, and no condition is on a field of its current-row rule`. A field of the rule inside a record (`meta.valid_to`) is known by the column that holds it, so a condition on another field of the record is not this error. Anything else is **unverified**: the rule in another form, one of its fields read in a `CASE`, a `FILTER`, a `HAVING`, a window, an `INTERSECT`, an `EXCEPT` or an `ORDER BY` that a `LIMIT` cuts, the rule beside an outer join that keeps the rows it leaves out, a part of the query the trace does not follow, or a rule that reads no field or does not parse. Both errors hold in every mode, on `fact equivalence run` and on `--results`, and an unverified item keeps its outcome. `fact equivalence run`, the section **Roles the layer reads an entity in** of the report and `fact status` name each item with the reason, for a `draft` layer too. A reference that finds the current row by a field the rule does not name, such as the newest `valid_from` where the rule is on `valid_to`, is an `error` though its rows may be right: write the rule there, or record a finding on the item. An entity with no role is asked the same (below). Two gate codes of the `layers` stage follow: `unknown_role` and `missing_current_rule`, when the accepted run of a `reviewed` layer counts as passed an item with the first or the second error (read as for `missing_picking_join`). For the passing items that are unverified, and for a corpus named by a pin, the stage prints a `not checked` line.

**A reference that reads an entity by its current-row rule (D-075).** An entity that a layer lists once, with no role, with `rows: current` or no `rows` and a `current_row_rule` that is not `null`, is asked what a role is asked (above), under any alias, by its entity id or its physical name. Each table of it in the query is judged on its own, and the item takes the worst answer. The rule as the layer writes it passes. With no condition on a field of the rule the item is an `error` with the detail `the reference misses the rule that picks its rows: <entity>: it is read, and no condition is on a field of its current-row rule`. Anything else is **unverified**, also a condition that cancels the rule or reverses it (`valid_to IS NULL OR 1 = 1`, `valid_to IS NOT NULL`), a table that may be another one (`raw.person` where the physical name is `dwh.person`) and a table that another entity describes too. A rule that leaves out deleted rows (D-042) is one like any other. An entity with `rows: all_versions` or `rows: picked_by_join`, and one whose rule is `null`, is asked nothing here. `fact equivalence run`, the section **Entities read by their current-row rule** of the report and `fact status` name each item with the reason, for a `draft` layer too. The gate code is `missing_current_rule`, as for a role, and so are the `not checked` lines for the unverified items and for a corpus named by a pin. The coverage of the layer does not read this check. `fact migrate` names the layers the code stops.

**Release.** The readable copy of a model for consumers. Every file in the model repository gets exactly one disposition; a projected file keeps only allowlisted keys, and an undeclared key fails the release.

```yaml vocabulary:release_disposition
- export
- project
- refuse
```

A `project` file keeps only the top-level keys its kind lists under `keep` in the allowlist; keys under `drop` leave the copy. A key in neither list fails the release.

**Release failure.** Why a file stops a release (`spec/ALGORITHMS.md`, algorithm 3).

| Reason | Meaning |
| --- | --- |
| `unmatched` | No pattern matches the file. |
| `no_key_list` | The file is projected, but its kind has no key list. |
| `undeclared_key` | A projected file has a key in neither `keep` nor `drop`. |

```yaml vocabulary:release_failure
- unmatched
- no_key_list
- undeclared_key
```

**Building a release** (`fact release --out <dir> --version <v>`). The model's gate must pass, and no `reviewed` layer may have dropped against its accepted equivalence run (D-021). Every file of the repository is partitioned (built releases under `release/out/` and `.git` are not part of it). Exported text files lose every block between a line holding `internal:begin` and a line holding `internal:end`; an unclosed block refuses the release. Markers are explicit; prose is never pattern-matched. The release folder holds `VERSION` (`release`, `source_commit`, `schema_version`, `framework_version`) and a copy of `RELEASE_NOTES.md`. The notes live in the model repository (`release/RELEASE_NOTES.md`, committed): `fact release` adds one section per new version, newest last, and never edits a section. With `--previous <dir>` the new section ends with the list of what changed for a consumer since the release in that folder, each line indented by four spaces, or with one sentence that says the two releases were not compared, and why. `fact check --release <dir> --previous <dir>` runs yaml, schema, references and privacy on the release, and a `release` stage: `VERSION` and the notes exist, no derived key leaked, and every earlier section of the notes is unchanged. A derived file of the release (`generated/joins.tsv` of a layer) is compared with what the installed framework derives only when that framework wrote the release: a release whose `VERSION` names another `framework_version` or `schema_version` is not compared, and a `not checked` line names both versions (D-046).

**Export targets.** Other tools a layer can be exported to. `ossie` is Apache Ossie, formerly Open Semantic Interchange (`osi`, kept so no value is removed); `fact export --target ossie|dbt --layer <id> --out <dir>` writes the files and `EXPORT_NOTES.md`, the list of what the target cannot hold. `cube` has no exporter yet.

```yaml vocabulary:export_target
- osi
- dbt
- cube
- ossie
```

## 10. Probes

A **probe** is a data check generated from the model, written as a readable script for a person or CI with credentials to run. Probes return counts and rates only, never values, identifiers or rows. A result is saved with a pin and becomes evidence; a result outside its expected range opens a finding. `key_duplicates` and `join_match` expect at most 0 unless the entity states a bound with its reason (`expected`, D-025). For a self-reference that names `first_period`, `join_match` leaves out the source rows of the first period, which it reads from the data (D-026). A bound (`min` or `max` of a metric under `expected`) is a number. NaN is none: no count is above or below it, so a probe that writes it fails the `schema` stage. An infinity is a bound: `max: .inf` and `min: -.inf` leave that side open.

Probe kinds:

| Kind | Tests | Returns |
| --- | --- | --- |
| `key_duplicates` | A declared key. | Number of key values with more than one row. |
| `join_match` | A join, in both directions. An expression join (D-017) is rendered through sqlglot; its one-end conjuncts filter the rows of that end. A join in which no condition reads both ends (`track.GenreId = 1 AND genre.GenreId = 1`) compares nothing, and the gate refuses it (D-067): it gets neither this probe nor `fan_out`, and `fact probe generate` names it among the facts skipped and says what to write. | Match rate and orphan count per side. |
| `fan_out` | Cardinality and transitive scope. A join of equalities is counted on the target, grouped by its side of them. A join that also compares the ends in another way, such as a range of dates, is counted from the source, per distinct set of the source values it reads (D-051); such a probe also returns `repeated_rows`, the source rows that meet more than one target row. A join with no equality between the ends (a value against a table of bands) is counted the same way (D-054). | Rows per source row; source rows that reach more than one anchor. |
| `null_rate` | A field: the anchor field of an entity, and every field a layer reads, one probe each. | Share of null values. |
| `row_count` | Presence per tenant and environment. | Number of rows. |
| `current_row_ties` | A current-row rule. | Keys with more than one row after the rule. |
| `value_set` | A field against its declared `values`. | Count of distinct values, of distinct values outside the declared set (`outside_values`), and of rows holding one (`outside_rows`); nulls are never outside; never the values. |
| `rollup` | A hierarchy relationship and a layer measure (D-020): each parent row against the sum of its children at one level, other key fields equal. | `parents_compared`, `exact`, `within_rounding` (at most one unit per child), `beyond` (among parents with nothing suppressed), `parents_with_suppressed_child`, `suppressed_parents_disclosed_children`. Confirms a hierarchy for aggregation, when it compared at least one parent (D-035): a parent that is `exact`, `within_rounding` or `beyond` (D-036). |

Every kind is built in. Each probe is a sqlglot AST rendered per dialect with quoted identifiers; a probe that needs a construct a dialect lacks (a nested path outside BigQuery) lists it under `unsupported_on_dialect` and is never rendered for it.

**Dialect knowledge for probes.** Which dialects can read a nested path, in which a subquery in FROM sees the tables that stand before it without the word LATERAL, how a query is wrapped to print one JSON object, and which shell command runs a statement: all of it lives here, not in code (D-011). A dialect missing from a block gets the neutral behaviour: nested-path probes are not rendered for it, a subquery in FROM sees no table beside it, the SQL is not wrapped, and the owner must set `RUN_SQL`. The code implements two wrap strategies: `json_object_pairs` (`SELECT json_object('k', "k", ...) FROM (<sql>) AS q`) and `row_to_json` (`SELECT row_to_json(q) FROM (<sql>) AS q`).

```yaml vocabulary-map:dialect_nested_paths
bigquery: true
```

```yaml vocabulary-map:dialect_implicit_lateral
duckdb: true
```

The following map selects dialects for extra parentheses around XOR in join filters.
The SQL writer can expand XOR to an OR that bypasses the key match. Generated join probes
and dbt models that pick rows use the same map.

```yaml vocabulary-map:dialect_group_join_xor
postgres: true
```

```yaml vocabulary-map:dialect_json_wrap
sqlite: json_object_pairs
postgres: row_to_json
duckdb: json_object_pairs
```

```yaml vocabulary-map:dialect_runner
sqlite: 'sqlite3 "${SQLITE_DB:?set SQLITE_DB to the database file}"'
postgres: 'psql "${FACT_PG_DSN:?set FACT_PG_DSN}" -At -v ON_ERROR_STOP=1'
duckdb: 'duckdb -noheader -list "${DUCKDB_DB:?set DUCKDB_DB to the database file}"'
```

**Running probes.** `fact probe generate` writes `probes/<probe-id>.yaml`. The owner runs them from `fact probe render --dialect <d>` (a plain shell script per source), or `fact probe run --source <id>` runs them through the `sql` adapter where the source names a `dsn_env`; a local engine seeded with synthetic rows is a test fixture, not a platform (D-011). Both write JSON lines: a header `{source, pin, environment, data_quality, ran_on}`, then `{probe, probe_fingerprint, measurement}` or `{probe, probe_fingerprint, error}` per probe; a line of an older script holds no `probe_fingerprint`. `fact probe run` writes one file per source and day and does not replace it when that would turn a count the file holds into an `error` line; a run in which a probe failed is not a success (D-044). `fact probe intake <file>` keeps numbers only, writes `evidence/probes/<probe-id>@<date>.yaml` with the ID `ev-<probe-id>-<date>`, cites an in-range result from the fact it tests and opens a finding for an out-of-range one. The record is `confirmed`, and so the fact, only on representative data; on synthetic or unknown data it is `inferred` (D-014). A probe that read no row confirms nothing, on any data (D-032, below). A result made by another version of the probe is rejected (D-033, below). A `join_match` result whose counts contradict each other is rejected: a count that is not a whole number, `orphans_left` above `source_rows`, `orphans_right` above `target_rows`, or `source_rows` above the `row_count` of the source entity that intake takes in from the same results file (D-049). So is a `null_rate` result: a count that is not a whole number, or `non_null` above `row_count` (D-070). A result line is rejected too when it holds a count of its probe with a value that is not a number (a null, a string, a boolean; a null beside a row count of 0 is a probe that read no row, D-032), and when it lacks a count that the query of the probe returns and that the result is judged by: a metric a bound of the probe reads, the two counts a bounded rate is computed from, or, in a line that counts rows, the count a rate is computed from (`orphans_left`, `non_null`). A line that holds a number that is not finite, is negative or is above 1e300, which no count of rows is, is rejected by the name of its probe, and the next lines are read; a whole number up to there is kept exactly. Rates (`match_rate`, `null_rate`) are computed at intake, never in SQL. A result never replaces the record of another run (D-045): the record of a probe and a day is replaced only by a result with the same `source`, `pin`, `environment`, `data_quality` and `probe_fingerprint`; another result of that day is written beside it as `evidence/probes/<probe-id>@<date>_<n>.yaml` with the ID `ev-<probe-id>-<date>-<n>`, from 2 on, and the command names it. A `retracted` record is never replaced: a result of its run with the counts the record holds is rejected, whatever rate the line holds, and a result of its run with other counts is written beside it, as a result of another run is. When the result that replaces the record of its run read no row or is out of range, the fact the probe tests no longer cites that record: `fact probe intake` takes the ID out of the fact and names it. Only that fact and only that ID: a finding, another fact, and a citation of another record are left as they are. A fact left with no evidence is named too, and fails the `schema` stage until the probe is run where it confirms, other evidence is cited, or the fact is marked unresolved.

**Probes written by hand.** `fact probe generate` never writes over a file under `probes/` that does not begin with the generated header, whatever its kind, and says which files it kept. A probe of the model that names the same kind and fact as a probe the command would write tests that fact, whatever its ID: the command writes no second probe for it, and `fact status` counts it. A `rollup` probe names its hierarchy and not its measure, so it is matched by its ID only, and a file under an ID that different rollups share is kept and counts for none of them ("Rollups that share an ID", below).

**The hierarchies that get a `rollup` probe.** A rollup names one grain field that holds the code (D-020), and the generated query puts it in the place of every column of the hierarchy, for the child and for the parent. That is right where the join computes the code of the parent from the code of the child and joins no code to itself, such as `substr(areas.area_code, 1, 2) = areas.area_code AND length(areas.area_code) > 2`. `fact probe generate` writes no `rollup` probe for two kinds of hierarchy and names each as skipped, with the reason: one whose join reads two different fields of one entity (`areas.parent_code = areas.area_code`, or a filter of another column), and one whose join is found to hold the code of the child equal to the code of the parent (`employment.area_code = areas.area_code`), because a parent would then be summed as a child of its own. With no other child it reads as `exact`; beside its children (`employment.area_code = areas.area_code OR substr(employment.area_code, 1, 2) = areas.area_code`) its own value is added to theirs. The equality is found where it is the join, or one of the conditions that its outermost `AND` connects. It is found in other forms too, for example in that `OR`, in `NOT (employment.area_code <> areas.area_code)`, `employment.area_code IS NOT DISTINCT FROM areas.area_code`, `employment.area_code IN (areas.area_code, '99')`, `COALESCE(employment.area_code, 'US') = areas.area_code` and `CASE WHEN employment.area_code = areas.area_code THEN 1 ELSE 0 END = 1`. Filters such as `length(employment.area_code) > 2` beside that `OR`, or beside a plain `=` of the two codes, are not weighed: that `OR` in brackets with `AND length(employment.area_code) > 2 AND length(areas.area_code) = 2` is skipped, though no code passes both filters. The equality joins nothing in this join, so take it out: the `substr` condition is left, and the hierarchy gets its probe. These two joins, for example, are not of this kind and get a probe: that `OR` in brackets with `AND employment.area_code <> areas.area_code`, and `COALESCE(employment.area_code, 'US') = areas.area_code AND employment.area_code IS NULL`, which joins nulls alone. An equality of the two codes can go unfound when it stands inside a `CASE`, a function or a calculation, or over a changed code: `CASE WHEN employment.area_code = areas.area_code THEN 1 ELSE 0 END` as the condition, `NULLIF(employment.area_code = areas.area_code, FALSE)`, `(employment.area_code = areas.area_code) + 0`, `CAST(employment.area_code AS TEXT) = areas.area_code`. It can also go unfound where several conditions only amount to it (`employment.area_code = 'US' AND areas.area_code = 'US'` as a branch of an `OR`), or where a join combines very many branches. Such a hierarchy still gets a probe, and its result can read every parent as `exact` though no child was summed. So read the join of a hierarchy, and judge the result of its probe by hand before you trust it. A rollup over a hierarchy skipped for one of these two reasons is `no probe applies` (below), unless the model holds a probe written by hand under the ID of the rollup, in `probes/<ID>.yaml`: the command keeps that file, and `fact status` counts it, except where different rollups share the ID ("Rollups that share an ID", below). The ID is made from the text `rollup-<measure>-<entity>-<key>`, where `<entity>.<key>` is the hierarchy, in this order. Underscores and hyphens at its end are dropped. If more than 64 characters are left, the first 55 of them are taken, underscores and hyphens at their end are dropped, and a hyphen and the first eight hexadecimal digits of the SHA-1 of the text as it was at first, before anything was dropped, are added. Then each underscore becomes a hyphen. So the rollup of the measure `employment` over `areas.class_` has the ID `rollup-employment-areas-class`, and that of `avg_pay` over `areas.in_state` has `rollup-avg-pay-areas-in-state`.

**Rollups that share an ID (D-090).** Two rollups can get one ID: the measures `jobs_total` and `jobs-total` over `areas.in-state` both have `rollup-jobs-total-areas-in-state`. Other pairs that get one ID are, for example, two measures with the same ID over one hierarchy, in two layers or in one, one measure over `areas.in-state` and over `areas.in_state`, and two items of `rollups` of one measure with the same hierarchy. Where all rollups of the model with an ID are the same rollup, they share its probe, if it gets one, and the result of it. They are the same when `fact probe generate` builds an equal probe for each, or, where it can build a probe for none of them, when `hierarchy`, `field` and `suppressed` of the rollup and `expression` and `grain` of the measure are written the same. No equivalence is inferred: an expression in brackets, a comment in it, or grain fields in another order can make two rollups different here, though they give the same counts. Where not all rollups with an ID are the same, one result would stand for different rollups, so the ID tests none of them, also not those among them that are the same. `fact probe generate` writes no probe under it, names each of its rollups as skipped with the others that have the ID, and removes a file it wrote under it before, within the limits of "Probes of facts as they were", below. `fact status` counts each of these rollups as `no probe applies`, before and after that command, whatever file and records the model holds under the ID. A file written by hand under it is kept and tests none of them. `fact probe intake` still takes in a valid result of such a file, and cites one that is in range on the hierarchy, so take the file out, or settle the ID first. Each rollup needs an ID of its own to get a result of its own: give one of the measures another ID, or, where the hierarchies are two relationships, one of these another key. A new name that only puts `_` in the place of `-` can leave the same ID. With three or more rollups that all differ, all but one need this. Two items of one measure go to two measures with two IDs, or to two relationships. The whole model is read for this, also with `--source` and `--set`; with `--source` only the rollups of the layers that read an entity of that source are named. Settling the ID takes away only this reason against a probe. Every other rule for a `rollup` probe still holds, so a rollup over a hierarchy whose join is `areas.area_code <> '10'`, for example, which compares no row with another, stays `no probe applies`, whatever file has its ID. Run the command after each such change: once all rollups with the ID are the same, a file that is still there from before tests them wherever a probe of that ID can, whatever its query. The command does not remove a file written by hand, so take it out yourself, or write it again for the rollup that keeps the ID.

For example, a model that an earlier version measured has `jobs` over `areas.in-state` in two layers, with the expression `employment.employment` in the first and `(employment.employment)` in the second. The one probe `rollup-jobs-areas-in-state` held the query of the second, and its result, in a record that names the fingerprint of that probe, was right for both. Now `fact status` says `no probe applies` for both at once, and `fact probe generate` removes the file and names both; the record and its citation stay. The same holds where the expressions are alike and the grain fields are `[area_code, industry_code, year]` in one layer and `[year, industry_code, area_code]` in the other. To measure them again, do one of these and run `fact probe generate`:

- Write both as the measured one was, here with the brackets. The probe returns with the fingerprint it had, and its result counts for both with no new run.
- Write both in the other way, here without the brackets. The probe has another fingerprint, so both are `not run`, and a citation of the old record fails `fact check` with `probe_changed` (D-033). Run the probe and take in its result.
- Give the first, which was not the measured one, an ID of its own. Its new probe has to be run, and the second keeps its result. Give the second the new ID instead, and both probes have to be run: the old ID then has the query of the first, and a citation of the old record fails with `probe_changed` until the result is taken in. Where the rollups really differ, an ID of its own for each is the only way.

Where no probe is built and a file written by hand stood for both, the texts alone are compared, so there even another space in one of them makes two rollups different. The file stays, and when the texts are equal it is again the probe of both, under the same rules as before.

**Probes of facts as they were.** `fact probe generate` removes a file it wrote before when it writes no probe of that kind and fact for the model now (a `rollup`: of that ID), and names the file with the reason: its query is the one of the fact before a change, and a result of it would be cited from the fact as it is now. The evidence records and their citations stay. It removes only files that begin with the generated header, wherever in the model they stand: a probe is known by the ID in its file, so one that was renamed or moved to a folder of the model outside `probes/` goes too. A file that someone edited under that header is removed too, because nothing in the file tells that it was edited, so take the header off a probe to keep it as your own. `--source` and `--set` limit the files removed as they limit the files written; with `--source` the files of an entity that is not in the model any more stay, because its source is not known. The files of an entity whose source has no dialect stay, and no file is removed while a file of the model does not load or repeats an ID: what it says is then missing from the model, not gone. A `null_rate` stays while a part of a layer does not read, because that part may read its field; a target set among the joins of a layer is such a part, so in that model the `null_rate` of a field no layer reads any more stays. The gate compares a cited record with the probe it names (D-033). A relationship whose join this command skips with `the join is not an equality between the two ends`, and whose `evidence` cites the `join_match` or `fan_out` record of its own generated probe, one that is not `retracted`, fails the stage `evidence` with `probe_gone`, before and after this command (D-076). So does a field that declares no `values` and whose `evidence` cites a record, not `retracted`, of the generated `value_set` probe a list of values gives it (D-084). So does a relationship `<entity>.<key>` whose `evidence` cites a record, not `retracted`, of the ID `rollup-<measure>-<entity>-<key>` (made as above) of a measure that a layer of the model holds, when no measure that gives this ID names `<entity>.<key>` as the `hierarchy` of one of its `rollups` (D-087). Several measures can give one ID: those of one ID, in two layers or in one, and those of two IDs that differ by `-` and `_`. One that declares the rollup is enough, whether the rollup gets a probe or not. While the model holds a probe written by hand under such an ID, its records get no `probe_gone`, and none of these rules is applied while a file of the model does not load, or repeats an ID as D-073 means it. Of any other record whose probe is gone the gate asks nothing: a fact that still cites one passes the stage, also where it failed with `probe_changed` before the file was removed. Judge such a citation by hand.

**What a layer rests on.** `fact status` lists, for every layer, `draft` and `reviewed`, the elements it uses of the data, each in exactly one class by the probe evidence that tests it. It is read-only; no gate stage reads it.

| Element | Written as | Tested by |
| --- | --- | --- |
| field | `field <entity>.<field>`: every field a concept, a measure (expression, grain, time, rollup), a join condition, a values table bound to an entity or a current-row rule of the layer reads, once | `null_rate`, `value_set` |
| key | `key <entity>(<fields>)`: the target side of a join of the layer, when it is bare columns; only a primary key has a probe | `key_duplicates` |
| join | `join <entity>.<key>` | `join_match`, `fan_out` |
| rollup | `rollup <measure> over <hierarchy>` | the `rollup` probe of that measure and hierarchy |
| current row rule | `current row rule of <entity>`: the rule of a layer entity, the layer's or the entity's; none for an entity whose rows a join picks (`rows: picked_by_join`, D-053), which the join's own element stands for, or of which every version is read (`rows: all_versions`, D-063) | `current_row_ties` |

The probes that test an element are the ones `fact probe generate` writes for the model now, each as the model's file holds it, and every other probe of the model that names the same kind and fact. For each probe the **newest** record counts: of the records that name the probe, are not `retracted` and stand as its results (D-033, below), those on data the model counts come first (D-039), and of them the one with the latest `read_on`, then the greatest number within the day (the `<n>` an ID of intake ends in, 1 without one; D-045), then the greatest ID. A record is on data the model counts when its `data_quality` is `representative`, or when the model sets `treat_synthetic_as_representative`. A record on other data is the newest only when the probe has no record on data the model counts, so a later result on `synthetic` or `unknown` data never takes the place of a result on `representative` data. Only the data ranks, not the status: a later record on data the model counts that read no row is the newest before an older one that read rows. The classes, by rules applied in this order:

| Class | Rule |
| --- | --- |
| `no probe applies` | No probe tests the element. A join in which no condition reads both ends, and a rollup over it, is here whatever probes the model still holds from before; the line then ends with what to write. A rollup over any other hierarchy that gets no `rollup` probe ("The hierarchies that get a `rollup` probe", above) is here once `fact probe generate` has removed the file it wrote before, unless a probe written by hand has its ID. A rollup whose ID a different rollup has too ("Rollups that share an ID", above) is here whatever probes and records the model holds. |
| `out of range` | The newest record of one of its probes is out of that probe's range, and that probe read at least one row or holds no row count. |
| `not run` | One of its probes has no record, or no record that stands as its result (D-033); the line then ends with `(the probe changed since its last result)`. Or the newest record of its `join_match` (D-049) or `null_rate` probe (D-070) holds counts that contradict each other, so it counts nothing and is not judged by the bound of the probe; the line then ends with `(the counts of its record contradict each other)`. |
| `read no row` | The newest record of one of its probes holds a row count of 0, or for a `rollup` no parent compared (D-035, D-036): the check could not have failed, so it confirms nothing (D-032). |
| `inferred only` | The newest record of one of its probes is not `confirmed`, or it is on data that is not `representative` and the model does not treat synthetic data as representative (D-014). |
| `measured` | Every probe has a newest record, `confirmed`, in range, and on data the model counts as representative. |

A part of the layer that the reader cannot read is no element; it is listed as `not read` with its reason: a join, a predicate, an expression or a current-row rule that does not tokenize or parse, a join that is not in the model or has no condition, and the target key of a join whose target side is not bare columns or that compares no field of it. When `fact probe generate` itself stops, each layer has one `not read` line and no elements. A `reviewed` layer lists every element that is not `measured` and every part not read; a `draft` layer is counted only. The next action of a layer counts its `not run` and `inferred only` elements, the ones a run and an intake can move; a second action counts its `read no row` elements, which only a run on an environment that holds rows can move.

**The rows a probe read (D-032).** A probe that tests a fact returns how many rows its check could have failed on, under one measurement key per kind: `rows_read` for `key_duplicates` (rows with a key), `fan_out` (target rows with a key; for a join counted from the source, the distinct sets of source values that met a target row, D-051), `current_row_ties` (rows the rule keeps) and `value_set` (rows with a value); `row_count` for `null_rate`; `source_rows` for `join_match`, which also returns `target_rows`; `parents_compared` for `rollup` (D-035): the parents with nothing suppressed, the only ones `beyond` is counted among, so a table where every parent has a suppressed child compared no parent. A parent counted there whose value is null, or whose children all hold a null, is not `exact`, not `within_rounding` and not `beyond`: it was not compared, so the count `fact probe intake` and `fact status` read for a `rollup` is the sum of these three, never more than `parents_compared` (D-036). When that sum is above 0 and below `parents_compared`, the result is taken in by its bound, the record carries a note with the two numbers, and intake names the probe on a line of its own. `row_count` has no such key. When the count is 0, `fact probe intake` writes the record as `inferred` on any data, with a note that says so, cites it on no fact and opens no finding: an empty table is not a violation. A result line that holds the key of its kind, or for a `rollup` one of the three counts, with a value that is not a number (a null, a string, a boolean) is rejected: it does not say whether the probe read a row. A record that does not hold the key of its kind keeps its status; `fact status` counts such `confirmed` records in the line `confirmed probe records without a row count`.

**The probe a result belongs to (D-033).** A probe has a fingerprint of what it tests: `sha256:` and the SHA-256 of its query and its `expected` bounds. The query is read from the probe's SQL in its dialect and written back with no dialect, so the layout of the text changes nothing and the fingerprint is the same in every dialect; a probe written by hand is read the same way. It is computed from the probe file, not kept in it. A result line names it under `probe_fingerprint`, and `fact probe intake` writes it into the record. Intake rejects a line that names another fingerprint than the model's probe has now. It takes in a line without one, counted on a line of its own, only while the model holds no record of that probe, not `retracted`, that names a fingerprint; after that it rejects such a line too. The records that **stand** as results of a probe are those that name its fingerprint, and those that name none while no record of the probe, not `retracted`, names one. A record that names none also stands when it is on data the model counts (D-039) and every record of the probe that names a fingerprint is on other data and names the fingerprint of the probe as it is now (D-041): a result on a test fixture does not set a record of the real rows aside, and a record that names another fingerprint, which shows that the probe changed, does. A record that does not stand (the result of another query, or one that does not say which query made it beside one that does) is not the newest record of the probe, the join table of a layer does not read it, and a fact that cites it and no record of that probe that stands fails the `evidence` stage (`probe_changed`). A citation that fails with `probe_gone` (D-076, D-084, D-087, "Probes of facts as they were") is not named with this code too. The record itself is kept. A record without a fingerprint of a probe with no fingerprinted result keeps its standing; `fact status` counts the newest such record of each probe in the line `probe records without a probe fingerprint`, and `fact migrate --stamp-probe-fingerprints` writes into each, in an evidence file or inline, the fingerprint of its probe as it is now, which states that the probe as it is made the record.

```yaml vocabulary:probe_kind
- key_duplicates
- join_match
- fan_out
- null_rate
- row_count
- current_row_ties
- value_set
- rollup
```

**Volatile probes.** Kinds whose results change as the platform loads data. `fact probe generate` marks their probes `volatile: true`; `fact probe generate --set volatile` writes only those, the probes a maintenance pack re-runs on a schedule.

```yaml vocabulary:volatile_probe_kind
- key_duplicates
- row_count
- value_set
- rollup
```

Example probe result: `probe: join-orders-users`, `measurement: {match_rate: 1.0, orphans_left: 0}`.

## 11. Keeping the model current

**Drift class.** Each item in a sync drift report gets one class.

| Class | Meaning | What follows |
| --- | --- | --- |
| `new_fact` | Something the model does not have yet. | An agent drafts it in `drafts/`. |
| `changed_fact` | A fact whose source changed. | Its evidence must be renewed. |
| `lost_fact` | A fact the source no longer supports. | A finding opens. |
| `no_effect` | A source change that touches no fact. | Nothing. |

```yaml vocabulary:drift_class
- new_fact
- changed_fact
- lost_fact
- no_effect
```

**Drift kind.** What changed between two snapshots of a source, or between a snapshot and the model (`fact sync`, written to `generated/drift-<source>.md`, one report per source: `<source>` is the id of the source, as written in its file).

| Kind | Meaning | Class when the object is modelled |
| --- | --- | --- |
| `new_object` | An object the previous snapshot did not have. | `new_fact` (draft), `no_effect` if already modelled |
| `dropped_object` | A modelled object, or one in the previous snapshot, that the latest does not have. | `lost_fact` (finding) |
| `new_field` | A field the previous snapshot did not have. | `new_fact` (draft) |
| `dropped_field` | A field that is gone. | `lost_fact` (finding) |
| `type_class_change` | The field's `type_class` changed (D-013), or the field turned from one value into a list of values or back (`repeated`). | `changed_fact` |
| `type_text_change` | The type text changed within the same class. | `no_effect`, listed |
| `nullability_change` | The field became nullable or not nullable. | `changed_fact` |
| `constraint_change` | A declared key or foreign key appeared, disappeared or changed. | `changed_fact` |

A change to an object nobody has modelled yet is `no_effect`; the object's draft carries it.

An entity models an object of its source's snapshot when its `physical_name`, without its schema, is the name of the object: a snapshot names an object without its schema, so `physical_name: sales.orders` is the object `orders`. When the snapshot itself holds an object named `sales.orders`, the whole name is taken. Two entities of one source whose names differ only in the schema cannot be told apart: `fact sync` stops, says both and writes nothing. Two entities with the same `physical_name` describe one table twice and do not stop it.

```yaml vocabulary:drift_kind
- new_object
- dropped_object
- new_field
- dropped_field
- type_class_change
- type_text_change
- nullability_change
- constraint_change
```

**Alignment kind.** What differs between two sources that describe the same objects, for example the DDL in a repository (declared) and the catalog of the engine (deployed), or the declaration of one environment and of another. `fact sync --source <a> --against <b>` compares the latest snapshot of each, by object and field name, and writes `generated/alignment/<a>--<b>.md` and a `.tsv` with one row per difference. It runs only when called and never changes the model's facts. An object that one side holds and no entity models is listed by name in a group: the optional key `unmodelled_objects` of `factmodel.yaml` maps a name pattern (`*` for any text, `?` for one character) to a group, for example `'*_backup_*': backup`; the first pattern that matches wins, and an object no pattern matches is `unmatched`.

| Kind | Meaning |
| --- | --- |
| `only_in_b` | An object, or a field of an object both hold, that B has and A does not. |
| `only_in_a` | An object, or a field of an object both hold, that A has and B does not. |
| `type_class_differs` | The same field with another `type_class` (D-013), or a list of values on one side and one value on the other (`repeated`), by the rule under **Type class**. The text of the type is not compared. |
| `nullability_differs` | The same field, required on one side and nullable on the other. |
| `constraint_differs` | A declared key or foreign key that one side holds and the other does not. One item per object. |

```yaml vocabulary:alignment_kind
- only_in_b
- only_in_a
- type_class_differs
- nullability_differs
- constraint_differs
```

A difference is about the entities that model its object: those whose `physical_name`, without its schema, is the name of the object in the snapshot, taken from the entities that follow A, else from those that follow B, else from those of any other source. A difference has a key: the two source IDs, the object, the field, the kind and what each side says, joined by `|` (for example `ddl-prod|warehouse-prod|orders|status|nullability_differs|required|nullable`). A difference on a field that a `reviewed` layer reads opens a finding that holds the key under `extensions.alignment_key`, once. A difference whose key a `wont_fix` finding holds is **recorded as meant**: the finding names the decision that says why. When either side changes, the key changes and the difference counts again.

**Trigger.** An event with the follow-up it requires, one `kind: trigger` file per trigger in `maintenance/`. When the event happens, a `fired` entry records the date; its `follow_up_ref` records where the follow-up is (a register ID, a commit, a file). The `triggers` gate stage fails on any fired entry without `follow_up_ref`. `fact sync` fires `source_pin_moved` triggers when a source's snapshot pin changes.

```yaml vocabulary:trigger_event
- new_tenant
- source_pin_moved
- escalation_answered
- ticket_shipped
- probe_out_of_range
```

Example: `source_pin_moved` on the loader repository requires the evidence pinned to the old commit to be re-read.

## 12. Metadata snapshots

A **snapshot** is an engine-neutral export of a source's metadata (`fact snapshot --source <id>`), stored in `sources/snapshots/` as `<source>@<date>.yaml`, so adapters, agents and tests work without credentials. A second, different read on the same day is written as `<source>@<date>_2.yaml` with `_2` on its pin (the third `_3`, and so on); a read identical to one already stored is kept, not duplicated. The latest snapshot is the one with the latest date and then the highest number in its file name; `fact draft`, `fact propose` and `fact sync` take that one. It holds objects, fields with paths and types, declared constraints, partitioning and options - never rows. It is not a model file kind: the gate does not read it. It is the only contract between an adapter and the core (D-011): `fact draft` and `fact sync` read snapshots, and neither decides anything by `options` or `extensions`, where engine-specific facts go. Adapters write lists under `extensions` when they are not empty; `fact snapshot` prints one line for each, and `fact draft` names the list when a draft holds no field because of it. The `git` adapter writes `types_from_parser`, the columns (`<object>.<field>`) whose `type` is sqlglot's spelling because the file's own text was not found, and `statements_not_read`, the statements (`<path>:<line>`) about what a snapshot holds that could not be read, such as a `CREATE TABLE` or `CREATE VIEW` that gave no object, or that the snapshot does not apply, such as a change to a table after its `CREATE`; `schemas_read_as_one`, the schemas of the objects held when there are two or more, since a name stands without its schema; and `types_not_known`, the columns (`<object>.<field>`) of class `other` whose type no file of the source creates and sqlglot does not know. Every adapter writes `read_in_part`: `<table>.<column>` for a column left out because its name holds a space or a dot, which `field_name` refuses, and for a column the `git` adapter cut to what sqlglot reads; `<table>` for a table that lost a column, a key or an item, and for a table or view with columns taken from another one, which the `git` adapter does not copy. The `export` adapter, and the `sql` adapter where it reads the standard views, write `keys_not_read`, the foreign keys (`<table>.<constraint>`) the views list that the snapshot does not hold, and `declared_keys_not_read`, the primary and unique keys (`<table>.<constraint>`) the views list that it does not hold, as the views do not give their columns. Its schema is `schemas/snapshot.schema.json`.

**The name and the content agree.** The file name decides which snapshot is the latest, so the content has to say the same: `source` is there and is the source of the name, `taken_on` is its date, and a snapshot `pin` that ends in a date (`@<YYYY-MM-DD>`, then `_2`, `_3`) ends in the date and the number of the name. A pin that is not dated, such as a commit, and a missing pin are not compared: two different reads of one commit are valid. `fact sync` (the latest snapshot and the one before it), `fact sync --against` (the latest of each source), `fact draft`, `fact propose keys` and `fact propose joins` stop on a snapshot they use that disagrees: they name the file and the key and write nothing. A file given with `--snapshot` is held to this when the folder it stands in is `sources/snapshots/` or one below it, however the path is written, and its name, as the folder lists it, has this form. In a folder that cannot be listed the name counts as it is given, and in small letters when the file has that name too. A folder that is only linked there is elsewhere, and a link to a file counts by the place and the name of the link. A file from elsewhere may have any name. Correct what is wrong, the name or the content, or remove the file and take the snapshot again: `fact snapshot` alone does not replace it. A file no command uses stops nothing, and the gate does not read a snapshot.

A snapshot may carry a `pin` (the version read) and each object may carry its own `pin` (for example a DDL file at a commit); drafts cite the object's pin, else the snapshot's.

**Object type.**

```yaml vocabulary:object_type
- table
- view
- materialized_view
- external
```

**Constraint type.** Constraints the engine or DDL declares. `enforced: false` marks a constraint the engine does not check, or one the DDL declares unchecked (D-028). The `sql` adapter gives the engine's value only, and so does the `export` adapter, except for an export of Oracle that holds the state of its keys: there a key that is not both enabled and validated is `enforced: false` (D-091).

```yaml vocabulary:constraint_type
- primary_key
- unique
- foreign_key
```

Example: a BigQuery primary key on `orders.order_id` is `{constraint_type: primary_key, fields: [order_id], enforced: false}`.

**Type class.** A neutral class for a field's type (D-013). `type` keeps the engine's own text; `type_class` lets snapshots from different engines, or reads before and after a cosmetic change, be compared. Each adapter maps engine types; an unknown type is `other`.

```yaml vocabulary:type_class
- integer
- decimal
- float
- boolean
- text
- uuid
- date
- time
- timestamp
- interval
- binary
- json
- array
- struct
- geography
- other
```

Example: `INT64` (BigQuery), `integer` (PostgreSQL) and `INTEGER` (SQLite) are all `integer`.

`uuid` is a column declared with the engine's own type for an identifier of 128 bits: `UUID`, or `UNIQUEIDENTIFIER` on SQL Server. It is a class of its own and not `text`, because a comparison with a text column fails: PostgreSQL has no operator for it, and DuckDB stops at the first text that is no UUID. An identifier kept as text or as bytes is `text` or `binary`: the type does not say what the values are. SQLite has no such type and takes the word: a column declared `UUID` there is `uuid`, and its values are what was stored.

**A list of values (D-040).** Every adapter writes a list as the type and the class of its element, with `repeated: true`: `tags TEXT[]` is `type: TEXT`, `type_class: text`, `repeated: true`, from DDL and from the catalog alike. The class `array` without `repeated` is for a list whose element the read does not know (an engine that keeps none, a created type that is a list, a snapshot of an older version). With `repeated: true` it is a list of lists. PostgreSQL keeps no count of dimensions, so its catalog and its DDL reader both give `INT[][]` as a list of `integer`. Two reads of a field say the same class when both hold one value or both hold a list, and the class is the same; a list whose element one of the reads does not know is not told apart from a list of any class. `fact sync` uses this rule for `type_class_change` and for `type_class_differs`, and writes a list as `array of <class>`. What a list of lists holds is read from its `type`, which keeps the inner list as the engine writes it (D-047): `VARCHAR[]` for a column `VARCHAR[][]` is a list of lists of `text`. Two lists of lists say the same class when they go as deep and hold the same class at the bottom; a type text that does not end in brackets does not say, and equals any list of lists. `fact sync` writes such a field as `array of array of <class>`.

**Key type class.** The type classes a column may have to be tried as a key or as a join end by `fact propose` (keys and joins measured on data). Inexact numbers, booleans, structured and binary values are never keys. Only columns of the same class are compared. The columns left out for their type are listed under `skipped_by_type` in the file the command writes (`spec/ALGORITHMS.md`, section 4).

```yaml vocabulary:key_type_class
- integer
- decimal
- text
- uuid
- date
- time
- timestamp
```
