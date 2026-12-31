# FAQ

## The gate

**What does `gate: pass` mean?** That the files agree with each other and with the rules, not that they agree with the platform. [What `fact check` tells you, and what it does not](guarantees.md) lists both, line by line.

## Platforms and access

**Does the agent need credentials for a cloud warehouse?** No. The core reads model files and snapshots only. Cloud engines are reached through the `export` adapter (the owner runs the export SQL) or the `sql` adapter with the owner's own login (D-011, `docs/adopters/bigquery.md`).

**Can a probe on test data confirm a fact?** No. Only a result on representative data confirms. A later result on test data is kept beside it and does not take its place in `fact status` or in a layer's join table (D-039). Example models whose platform is itself synthetic set `treat_synthetic_as_representative` (D-014).

**Does `fact sync` take a fresh snapshot?** No. It compares the latest snapshots in `sources/snapshots/`, committed or not; taking one is `fact snapshot`. The latest is the one with the latest date and then the highest number in the file name (`shop@2026-11-02_2.yaml` comes after `shop@2026-11-02.yaml`), not the file written last. When the name and the content of a snapshot it uses disagree, the command stops and names the file.

**Which engines are tested?** SQLite, PostgreSQL and DuckDB (`sql` adapter). Engines whose SQLAlchemy dialect cannot reflect are read through the standard `INFORMATION_SCHEMA` views.

## Modelling

**Must a profile name a subject?** No. A domain whose rows are aggregates (statistics) has no subject and no anchor (D-015).

**Can a join be something other than equal fields?** Yes: a boolean SQL expression over the two ends, for example a code prefix (D-017).

**May real data enter the repository?** Only public-domain code lists under 1 MB, unchanged, with a source line (D-016).

**May a single-target relationship carry a discriminator?** Yes, when the target's meaning depends on a field of the source (QCEW `agglvl_code`).

**May an unresolved relationship omit its join?** Yes; its target is still checked.

**Should drafts keep the engine's constraint names?** Yes, in `extensions.draft.constraint_name`.

**The catalog declares no key. Where do keys come from?** `fact propose keys` and `fact propose joins` measure the rows (counts only) and write candidates to `drafts/`, each with its measurement as `inferred` evidence. A candidate becomes a key or a relationship only when a person accepts it; an inclusion between two columns is often a coincidence of value ranges, so the record also carries the target's coverage, and an inclusion that uses only the first values of the target key, as any column of small numbers does, is listed apart from the candidates (`spec/ALGORITHMS.md`, section 4).

## Change and versions

**When does a change need a decision record?** When it removes or renames a key, changes the meaning of a key or value, or changes an algorithm's result. Additive changes need a CHANGELOG entry and a ledger line; defect fixes a CHANGELOG entry (D-018).

**Why are the schemas at 2.x after a 1.0.0 freeze?** The semantic layer contract v1 replaced the 1.0.0 placeholders (D-019, 2.0.0); rollups (2.1.0), value tables (2.2.0), the `untested` layer key (2.3.0, D-023) a stated bound and first period on a relationship (2.4.0, D-025, D-026) and the fingerprint of the probe on a probe record (2.5.0, D-033) and a stated number of source rows that meet more than one target row and layer entities whose rows a join picks or that a layer reads in several roles (2.6.0, D-056, D-053) and the predicate a measure applies (2.7.0, D-071) and the generator that wrote a probe file (2.8.0, D-085) were added later.

**How do I migrate a model?** `fact migrate` reports versions and compatibility. Its registry holds one documented slot (1.0.0 to 2.0.0, no automatic step); no model has needed a migration yet. `fact migrate --stamp-probe-fingerprints` is the one step that writes: it gives each probe record from before schemas 2.5.0 the fingerprint of its probe as the probe is now (D-033).

## Semantic layers

**When is a layer proven?** When its consumer passes at least the threshold share (0.9 by default) in `same_rows` or `same_predicate`, nothing regresses, and every failure has a known gap or a finding (D-021). The proof holds for the files the run read: the accepted run keeps a fingerprint of the layer, its entities and joins, the consumer's files and the corpus, and the gate fails a reviewed layer when any of them changed since (D-027). Changing `status` or an `untested` entry, a comment or the layout of a file, or a corpus item's `note` or `tags` needs no new run. A corpus kept outside the repository is named by its `pin` in `consumer.yaml`: the gate cannot read it, so it checks the pin, and a new pin needs a new run.

**How does a consumer get the join behind a relationship key?** From `semantic/<layer>/generated/joins.tsv`, which `fact project` derives and a release carries, or from `fact lookup`. Both also say how many rows of each side find no row on the other side, the rows an inner join drops, from the newest probe evidence; a side of which the probe read no row is `not measured`, never 0. On a release that does not ship `evidence/`, `fact lookup` reads the counts from the shipped `joins.tsv`.

**How does a consumer find a QCEW aggregation level?** From the layer's `level_matrix`, a table-valued concept.

**Does a hierarchy add up?** A `rollup` probe measures it (D-020). A hierarchy is confirmed for aggregation only by a rollup in range.

## Releases and exports

**How do I check that a release of FactModel was built from this repository?** Each file on PyPI, from 0.9.0 on, carries an attestation (PEP 740) that the workflow `publish.yml` of `OSluchyk/factmodel` built it, signed with Sigstore. One command checks a file and prints `OK`:

```bash
uvx pypi-attestations verify pypi --repository https://github.com/OSluchyk/factmodel pypi:factmodel-<version>-py3-none-any.whl
```

Use `pypi:factmodel-<version>.tar.gz` for the source archive. The release notes on GitHub carry the same commands with the version filled in. Releases up to 0.8.0 have no attestation, and the command fails on them.

**Where do release notes live?** In the model repository (`release/RELEASE_NOTES.md`), append-only. `fact release` adds a section per new version and copies the file into the release.

**What does dbt not hold?** Measures read at their grain, distinct rules, value tables and value vocabularies, listed in each export's `EXPORT_NOTES.md`. A formula over the exported metrics of one entity becomes a derived metric, one that reads two entities does not (`docs/exporters/round-trip-notes.md`).
