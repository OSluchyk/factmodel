# Decision records

Decisions that shape the framework are recorded here, one file per decision: `D-NNN-<slug>.md`. A record is never edited to reverse it. A reversal is a new record, and the old one gets `Status: superseded by D-NNN`.

These are decisions about the framework itself. A model repository keeps its own decisions in its `registers/` with four-digit IDs (`D-0001`).

Since schema 1.0.0 the core is frozen: a change that removes or renames a key, changes the meaning of a key or value, or changes an algorithm's result needs a record that names the platform that forced it. Adding an optional key, a vocabulary value or a probe kind needs a CHANGELOG entry and a ledger line; a defect fix needs a CHANGELOG entry (D-018).

## Format

```markdown
# D-NNN Title

Date: YYYY-MM-DD · Status: accepted | superseded by D-NNN
Platform that forced it: none | <example or engine>

## Context
## Decision
## Consequences
## Evidence
```

The records were curated once, for the first public release; the development history before that release is not public. From that release on, a record is never edited to reverse it.

## Index

| ID | Title | Status | Date |
| --- | --- | --- | --- |
| [D-001](D-001-license.md) | License: Apache 2.0 | accepted | 2026-10-23 |
| [D-002](D-002-relationship-identity.md) | Relationship identity: an author-set key | accepted | 2026-10-23 |
| [D-004](D-004-source-layout.md) | Source layout: `src/factmodel/` | accepted | 2026-10-23 |
| [D-005](D-005-toolchain.md) | Toolchain | accepted | 2026-10-23 |
| [D-006](D-006-data-quality.md) | Data quality instead of a boolean | accepted | 2026-10-23 |
| [D-007](D-007-scope-derived.md) | Subject scope is derived, not authored | accepted | 2026-10-23 |
| [D-009](D-009-review-status.md) | One review status for entities and layers | accepted | 2026-10-23 |
| [D-010](D-010-name-factmodel.md) | Name: FactModel | accepted | 2026-10-23 |
| [D-011](D-011-engine-blind-core.md) | Engine-blind core, universal adapters, local reference engines | accepted | 2026-10-23 |
| [D-012](D-012-model-binds-anchor.md) | The model binds the anchor, the profile names the subject | accepted | 2026-10-23 |
| [D-013](D-013-type-class.md) | Neutral type class on snapshot fields | accepted | 2026-10-23 |
| [D-014](D-014-synthetic-never-confirms.md) | Synthetic data never confirms a fact about a platform | accepted | 2026-10-23 |
| [D-015](D-015-profile-without-subject.md) | A profile may have no subject | accepted | 2026-10-27 |
| [D-016](D-016-public-domain-code-lists.md) | Public-domain code lists as fixtures | accepted | 2026-10-27 |
| [D-017](D-017-join-expressions.md) | Join expressions | accepted | 2026-10-27 |
| [D-018](D-018-additive-keys-ledger.md) | Additive keys need a ledger line, not a decision record | accepted | 2026-10-27 |
| [D-019](D-019-semantic-layer-contract.md) | Semantic layer contract v1 | accepted | 2026-10-27 |
| [D-020](D-020-rollup-probe.md) | Rollup probe kind | accepted | 2026-10-27 |
| [D-021](D-021-equivalence-threshold.md) | Equivalence threshold | accepted | 2026-10-27 |
| [D-022](D-022-examples-keep-agent-files.md) | Example models keep their agent files in the public tree | accepted | 2026-11-02 |
| [D-023](D-023-untested-layer-elements.md) | Untested layer elements carry a recorded reason | accepted | 2026-11-22 |
| [D-024](D-024-named-key.md) | A named key is measured, never discovered | accepted | 2026-11-28 |
| [D-025](D-025-probe-bounds.md) | A bound that is not zero carries its reason | accepted | 2026-11-28 |
| [D-026](D-026-first-period.md) | A self-reference by period names its period field | accepted | 2026-11-28 |
| [D-027](D-027-accepted-run-fingerprint.md) | An accepted run is tied to what it proved | accepted | 2026-11-30 |
| [D-028](D-028-enforced-follows-the-file.md) | `enforced` follows the file | accepted | 2026-12-13 |
| [D-029](D-029-a-join-that-repeats-rows.md) | A reference that repeats rows is no answer of the platform | accepted | 2026-12-19 |
| [D-030](D-030-small-numbers.md) | Two small numbers are not both 0 | accepted | 2026-12-19 |
| [D-031](D-031-a-query-keeps-the-rows-of-its-grain.md) | A query keeps every row of its measure's grain | accepted | 2026-12-20 |
| [D-032](D-032-a-probe-that-read-no-row.md) | A probe that read no row confirms nothing | accepted | 2026-12-22 |
| [D-033](D-033-a-result-belongs-to-the-probe-that-made-it.md) | A result belongs to the probe that made it | accepted | 2026-12-22 |
| [D-034](D-034-a-reference-that-may-drop-rows.md) | A reference that may drop rows is no answer of the platform | accepted | 2026-12-22 |
| [D-035](D-035-a-rollup-that-compared-no-parent.md) | A rollup that compared no parent confirms nothing | accepted | 2026-12-22 |
| [D-036](D-036-a-rollup-parent-without-a-value.md) | A rollup parent without a value was not compared | accepted | 2026-12-22 |
| [D-037](D-037-a-join-side-that-read-no-row.md) | A join side of which the probe read no row is not measured | accepted | 2026-12-22 |
| [D-039](D-039-a-record-on-data-the-model-counts-speaks-first.md) | A record on data the model counts speaks before a newer one on other data | accepted | 2026-12-22 |
| [D-040](D-040-a-list-whose-element-is-not-known.md) | A list whose element is not known equals a list of any class | accepted | 2026-12-23 |
| [D-041](D-041-a-record-without-a-fingerprint-beside-one-on-other-data.md) | A record without a fingerprint stands beside a fingerprinted one on other data | accepted | 2026-12-23 |
| [D-042](D-042-a-rule-with-one-row-per-thing.md) | An entity with one row per thing may have a current-row rule | accepted | 2026-12-22 |
| [D-043](D-043-a-reference-that-read-no-row.md) | A reference that read no row proves nothing | accepted | 2026-12-23 |
| [D-044](D-044-a-probe-run-in-which-a-probe-failed.md) | A probe run in which a probe failed is not a success and keeps the counts of the day | accepted | 2026-12-23 |
| [D-045](D-045-a-second-record-of-a-probe-and-a-day.md) | A result of another run is written beside the record of its probe and day | accepted | 2026-12-23 |
| [D-046](D-046-a-release-another-version-wrote.md) | The derived files of a release are compared only by the version that wrote it | accepted | 2026-12-23 |
| [D-047](D-047-what-a-list-of-lists-holds.md) | What a list of lists holds is read from its type text | accepted | 2026-12-23 |
| [D-048](D-048-postgresql-names-in-lower-case.md) | The DDL reader writes an unquoted PostgreSQL name in lower case | accepted | 2026-12-23 |
| [D-049](D-049-join-counts-that-contradict.md) | A join record whose counts contradict each other counts nothing, in every place that reads it | accepted | 2026-12-23 |
| [D-050](D-050-a-key-on-a-nested-field.md) | A key may name a nested field, by its path | accepted | 2026-12-24 |
| [D-051](D-051-a-join-by-a-range-is-counted-from-the-source.md) | The rows a join by a range meets are counted from the source | accepted | 2026-12-24 |
| [D-052](D-052-a-join-target-that-repeats.md) | An inclusion to a target that repeats is measured in two bounded cases and listed apart | accepted | 2026-12-24 |
| [D-053](D-053-a-role-in-a-layer-and-rows-the-join-picks.md) | A role in a layer, and an entity whose rows the join picks | accepted | 2026-12-24 |
| [D-054](D-054-a-join-with-no-equality-is-counted-from-the-source.md) | A join with no equality between the ends is counted from the source too | accepted | 2026-12-24 |
| [D-055](D-055-join-candidates-at-the-low-end-of-a-key.md) | A join candidate at the low end of its target key is listed apart | accepted | 2026-12-24 |
| [D-056](D-056-a-join-with-rows-known-to-meet-more-than-one.md) | A join with rows known to meet more than one target row repeats its source | accepted | 2026-12-24 |
| [D-057](D-057-an-array-is-not-one-value.md) | A key, a join and an anchor name a field with one value per row | accepted | 2026-12-24 |
| [D-058](D-058-a-column-that-repeats-is-a-foreign-entity-in-dbt.md) | A column known to repeat is a foreign entity in the dbt export | accepted | 2026-12-24 |
| [D-059](D-059-a-row-per-version-is-seen-in-the-dates.md) | A table with a row per version is named by dates that follow each other | accepted | 2026-12-24 |
| [D-060](D-060-a-layer-answers-a-join-that-repeats-a-measure.md) | A reviewed layer answers every join that repeats one of its measures | accepted | 2026-12-24 |
| [D-061](D-061-the-dbt-export-applies-the-current-row-rule.md) | The dbt export applies the current-row rule of a layer, or leaves the entity out | accepted | 2026-12-24 |
| [D-062](D-062-a-reference-reads-a-picked-entity-through-its-join.md) | A reference reads an entity through the join that picks its rows | accepted | 2026-12-24 |
| [D-063](D-063-a-layer-reads-every-version-on-purpose.md) | A layer may read every version of an entity, and what a role adds | accepted | 2026-12-24 |
| [D-064](D-064-a-measure-that-counts-another-entity-than-its-grain.md) | A reviewed layer says that it is meant when a measure reads another entity and no field of its grain | accepted | 2026-12-24 |
| [D-066](D-066-a-reference-that-keeps-rows-the-join-leaves-out.md) | A reference that keeps rows the picking join leaves out is named | accepted | 2026-12-24 |
| [D-067](D-067-a-join-compares-its-two-ends.md) | A join compares its two ends | accepted | 2026-12-26 |
| [D-068](D-068-each-read-of-a-picked-entity-needs-the-join.md) | Each read of a picked entity needs the join for itself | accepted | 2026-12-25 |
| [D-069](D-069-the-dbt-export-makes-the-join-that-picks-a-version.md) | The dbt export makes the join that picks a version in a dbt model | accepted | 2026-12-26 |
| [D-070](D-070-null-rate-counts-that-contradict-count-nothing.md) | A null_rate record whose counts contradict each other counts nothing | accepted | 2026-12-26 |
| [D-071](D-071-a-measure-names-the-predicate-it-applies.md) | A measure names the predicate it applies | accepted | 2026-12-28 |
| [D-072](D-072-a-snapshot-that-holds-no-object.md) | A read that holds no object is no snapshot | accepted | 2026-12-28 |
| [D-073](D-073-a-model-that-lacks-a-file-is-not-used.md) | A command that uses the model stops when a file of it does not load or repeats an ID | accepted | 2026-12-29 |
| [D-074](D-074-one-to-one-against-its-own-counts.md) | A one_to_one relationship is held against its own counts | accepted | 2026-12-28 |
| [D-075](D-075-a-reference-applies-the-rule-of-an-entity-with-no-role.md) | A reference applies the current-row rule of an entity with no role too | accepted | 2026-12-28 |
| [D-076](D-076-a-join-without-an-equality-keeps-no-measurement.md) | A join skipped as not an equality between its two ends keeps no measurement of its probes | accepted | 2026-12-30 |
| [D-083](D-083-an-export-refuses-a-field-that-is-not-declared.md) | An export refuses a layer that names a field its entity does not declare | accepted | 2026-12-31 |
| [D-084](D-084-a-field-without-a-list-of-values-keeps-no-measurement.md) | A field without a list of values keeps no measurement of its generated `value_set` probe | accepted | 2026-12-31 |
| [D-087](D-087-a-hierarchy-keeps-no-measurement-of-a-rollup-taken-off.md) | A hierarchy keeps no measurement of a rollup taken off its measure | accepted | 2027-01-01 |
| [D-088](D-088-a-plain-list-in-an-exists-is-no-condition.md) | A plain list in an `EXISTS` is no condition | accepted | 2027-01-01 |
| [D-090](D-090-rollups-that-differ-share-no-probe.md) | Rollups that differ share no probe | accepted | 2027-01-01 |
| [D-091](D-091-an-oracle-export-says-which-key-is-checked.md) | An export of Oracle says which key is checked | accepted | 2027-01-02 |

D-003 and D-008 were withdrawn before the first release.
