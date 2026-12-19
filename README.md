# FactModel

FactModel builds a model of a data platform in which every fact carries its evidence: a source, a pin and a status, with every derived value computed by code and checked by a gate. On top of that physical layer, semantic layers serve one use case each, and a layer counts as correct only when its consumer answers a corpus of questions the way the platform does. AI agents read sources, draft facts and write probes; people with access to the platform run them.

## Start here

```bash
pip install "factmodel[sql,duckdb] @ git+https://github.com/OSluchyk/factmodel@v0.7.0"
fact init tpch --profile statistics
fact check --root tpch
```

After the release on PyPI the first line becomes `pip install "factmodel[sql,duckdb]"`. The last line prints `gate: pass` on an empty model. The [quickstart](docs/quickstart.md) fills it: nine steps from the eight TPC-H tables, which DuckDB builds without a single key, to proposed keys and joins and a green gate. Python 3.12 or later; add `[postgres]` for PostgreSQL.

- **Snapshots** read a source's metadata into one engine-neutral file, through the `export`, `sql` or `git` adapter ([spec](spec/SPEC.md), [adapter packaging](docs/adapters/packaging.md), [BigQuery adopters](docs/adopters/bigquery.md)).
- **Drafts and proposals** turn a snapshot into entity drafts, and measure a live source for key and join candidates when the catalog declares none ([algorithms, section 4](spec/ALGORITHMS.md)).
- **The gate** checks every file against its schema and twelve rules, from evidence to privacy ([vocabulary](spec/VOCABULARY.md)).
- **Probes** generate data checks from the model, render them per dialect and turn counts into evidence ([tutorial](docs/tutorial/chinook.md)).
- **Sync and drift** compare snapshots with each other and with the model, and classify every change ([TPC-H example](examples/tpch)).
- **Semantic layers** are proven by a consumer against a corpus, then released and exported to dbt and Apache Ossie ([exporters](docs/exporters/round-trip-notes.md), [decisions](decisions/README.md)).
- **Three example models**: [Chinook](examples/chinook) (retail, SQLite and PostgreSQL), [QCEW](examples/qcew) (BLS employment and wages on the published rows: no subject, code hierarchies, suppressed cells) and [TPC-H](examples/tpch) (DuckDB: keys proposed from the rows, then declared and confirmed).

## What 0.7.0 contains

- **An engine-neutral core.** A loader, projection and scope, and a gate with twelve stages, all reading model files and metadata snapshots only.
- **Adapters.** `export` (you run the export SQL, the model reads the files), `sql` (SQLAlchemy; tested on SQLite, PostgreSQL and DuckDB) and `git` (DDL at a commit or in the working tree: tables, views, materialized views, external tables and their keys, also keys added by `ALTER TABLE` or by a unique index, as pg_dump, SSMS and Oracle write them, each `enforced` only when the files do not declare it unchecked (D-028); a whole file of pg_dump, mysqldump or a SQL Server script is read to its end, its rows, client commands and routines passed over; a table sqlglot does not read whole is read as far as it reads and listed under `extensions.read_in_part`; the body of a routine written `BEGIN ... END` creates no object: its blocks are counted by its statements, so a column named `begin` or `end` counts nowhere; what the snapshot does not hold is listed). [Reading DDL](docs/adapters/reading-ddl.md) says what such a snapshot holds and what it does not. In every adapter a column whose name holds a space or a dot is left out and listed. Third parties can add their own through an entry-point registry.
- **Probes.** Data checks generated from the model and rendered per SQL dialect, returning counts only, among them a null rate for every field a layer reads. Intake turns results into evidence and opens findings for results out of range. A known exception is stated as a bound with its reason (D-025). `fact status` sorts what each layer uses of the data by the evidence that measures it, and names the fields, keys, joins, rollups and current-row rules of a reviewed layer that rest on no measurement.
- **Sync and drift.** New snapshots are compared with earlier ones and with the model. Each change is classified; new facts become drafts and lost ones become findings; triggers keep follow-ups from being forgotten.
- **Semantic layers and the equivalence harness.** A layer contract the gate checks, and a harness that proves a layer by running its consumer against reference SQL. A reference that sums a measure over a join that repeats the rows of its grain is an error, not a proof, and a layer may not join one entity twice (D-029).
- **Release projection.** A pinned, checked, readable copy of a model for consumers, with append-only release notes.
- **Coverage and recorded reasons.** The harness reports which entities, joins, concepts and measures the corpus tests; a reviewed layer records a reason for every one that no passing item uses (D-023).
- **A proof tied to its files.** An accepted equivalence run keeps a fingerprint of the layer, the consumer and the corpus it read, and the gate fails a reviewed layer that changed since (D-027).
- **Exporters.** dbt semantic models and metrics, and Apache Ossie 0.1.1. Each export lists what its target cannot hold.
- **Three example models**, [Chinook](examples/chinook), [QCEW](examples/qcew) and [TPC-H](examples/tpch).
- **Proposals measured on data.** `fact propose keys` and `fact propose joins` write key and join candidates with their counts to `drafts/`; a person turns a candidate into a key or a relationship. A key of more than two columns is measured when it is named with `--key` (D-024), and `fact propose joins` says which target it could not use because it is not unique.
- **An example on published data.** QCEW runs on the rows BLS publishes: a fetch script with checksums, a load script, and every finding measured on those rows ([tutorial](docs/tutorial/qcew.md)).
- **More than one snapshot per source and day**, the second read as `<source>@<date>_2.yaml`.

## Documentation

- [Quickstart](docs/quickstart.md) (TPC-H) and [quickstart on SQLite](docs/quickstart-sqlite.md); [tutorial](docs/tutorial/chinook.md) and [tutorial on QCEW](docs/tutorial/qcew.md); [FAQ](docs/faq.md)
- [What `fact check` tells you, and what it does not](docs/guarantees.md)
- [Specification](spec/SPEC.md) and [vocabulary](spec/VOCABULARY.md)
- [Algorithms](spec/ALGORITHMS.md), [versioning](spec/VERSIONING.md) and the [core-change ledger](spec/CORE-CHANGES.md)
- [Roadmap](spec/ROADMAP.md)
- [Decision records](decisions/README.md)
- [Examples](examples/)
- Documentation site: <https://osluchyk.github.io/factmodel/>. It is built from this repository and includes the CLI reference, the schema reference and one page per agent skill.

## Development

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run ruff check .
uv run ruff format --check .
uv run mypy src
docker compose up -d --wait
FACT_PG_DSN=postgresql://postgres@localhost:55432/postgres uv run pytest -q
```

Without `FACT_PG_DSN`, the PostgreSQL tests are skipped. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
