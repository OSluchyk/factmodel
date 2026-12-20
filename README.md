# FactModel

An agent can write SQL that runs and returns a wrong number. FactModel is an evidence-backed semantic layer for text-to-SQL: AI agents draft the keys, joins and measures, probes measure each one on your data, a layer counts only when it reproduces known answers, and `fact check` fails in CI when the data no longer agrees. It exports to dbt and Apache Ossie.

## See it in a minute

```bash
pip install factmodel
fact demo
```

`fact demo` writes the Chinook example and a SQLite file of synthetic rows into `factmodel-demo`, and asks three questions. Each is written two ways, with the number each gives on those rows. The first:

```text
The Chinook example on seeded rows (synthetic), in factmodel-demo

1. What did customers pay in 2024?

   SQL the schema allows  7,952.21
     SELECT SUM(invoice.Total)
     FROM invoice_line
     JOIN invoice ON invoice_line.InvoiceId = invoice.InvoiceId
     WHERE invoice.InvoiceDate >= '2024-01-01' AND invoice.InvoiceDate < '2025-01-01'

   SQL from the layer     2,156.07
     SELECT SUM(invoice_line.UnitPrice * invoice_line.Quantity)
     FROM invoice_line
     JOIN invoice ON invoice_line.InvoiceId = invoice.InvoiceId
     WHERE invoice.InvoiceDate >= '2024-01-01' AND invoice.InvoiceDate < '2025-01-01'

   What the model holds: invoice_line.to-invoice is many_to_one: an invoice comes once for each of
     its lines. The measure revenue is sum at the grain of invoice_line.
```

It ends with two commands that open the model it wrote: `fact check` and `fact lookup`.

## On published data

On published data the gap is as plain. The 25 county rows of Maryland average a weekly wage of 1,274 for private employment in the first quarter of 2025. BLS publishes 1,586 for the state. The model holds the formula that gives 1,586, and the reason an average of the rows does not ([the measurement](https://github.com/OSluchyk/factmodel/blob/v0.8.0/examples/qcew/measurements/avg-weekly-wage-average-of-rows.txt), [the hazard](https://github.com/OSluchyk/factmodel/blob/v0.8.0/examples/qcew/registers/hazards/H-0002.yaml)).

## What it is

- **A check in CI** (the gate): `fact check` reads every file of the model against its schema and twelve rules, and fails on a fact without evidence.
- **Data tests that return counts** (probes): generated from the model, run on the platform by someone with access, and turned into evidence.
- **A set of questions with known answers** (the corpus): a semantic layer counts as right only when its consumer answers them as the platform does.

## What it is not

It is not a query engine and not a semantic layer server. It writes no SQL for your users. It is files in a repository, a command that checks them, and instructions for the agent that drafts them.

## Next

Python 3.12 or later, tested on Linux and macOS. `fact demo` needs no extra. Reading a live database needs one: `pip install "factmodel[sql]"`, with `[duckdb]` or `[postgres]` for those engines.

- The [quickstart](https://osluchyk.github.io/factmodel/docs/quickstart/) builds a model of the eight TPC-H tables on DuckDB, from proposed keys and joins to a green gate. The [quickstart on SQLite](https://osluchyk.github.io/factmodel/docs/quickstart-sqlite/) takes two tables to a first green gate in ten commands.
- The [tutorial](https://osluchyk.github.io/factmodel/docs/tutorial/chinook/) walks the Chinook model, and the [tutorial on QCEW](https://osluchyk.github.io/factmodel/docs/tutorial/qcew/) the rows BLS publishes.
- [What `fact check` tells you, and what it does not](https://osluchyk.github.io/factmodel/docs/guarantees/).

## What it does

- **Snapshots** read a source's metadata into one engine-neutral file ([spec](https://osluchyk.github.io/factmodel/spec/SPEC/)).
- **Adapters**: `export` (you run the export SQL), `sql` (SQLAlchemy; tested on SQLite, PostgreSQL and DuckDB) and `git` (DDL at a commit: [reading DDL](https://osluchyk.github.io/factmodel/docs/adapters/reading-ddl/)). Third parties add their own ([adapter packaging](https://osluchyk.github.io/factmodel/docs/adapters/packaging/)).
- **Drafts and proposals** turn a snapshot into entity drafts, and measure a live source for key and join candidates when the catalog declares none ([algorithms](https://osluchyk.github.io/factmodel/spec/ALGORITHMS/)).
- **Probes** are generated from the model, rendered per dialect, and turned into evidence; `fact status` names what of a layer rests on no measurement.
- **Sync and drift** compare snapshots with each other and with the model, and classify every change.
- **Semantic layers** are proven by a consumer against a corpus, then released and exported to dbt and Apache Ossie ([exporters](https://osluchyk.github.io/factmodel/docs/exporters/round-trip-notes/)).
- **Three example models**: [Chinook](https://github.com/OSluchyk/factmodel/tree/v0.8.0/examples/chinook) (retail, SQLite and PostgreSQL), [QCEW](https://github.com/OSluchyk/factmodel/tree/v0.8.0/examples/qcew) (BLS employment and wages on the published rows) and [TPC-H](https://github.com/OSluchyk/factmodel/tree/v0.8.0/examples/tpch) (DuckDB).

## Documentation

- Site: <https://osluchyk.github.io/factmodel/>, with the [CLI reference](https://osluchyk.github.io/factmodel/reference/cli/), the [schema reference](https://osluchyk.github.io/factmodel/reference/schemas/) and one page per [agent skill](https://osluchyk.github.io/factmodel/skills/).
- [Specification](https://osluchyk.github.io/factmodel/spec/SPEC/), [vocabulary](https://osluchyk.github.io/factmodel/spec/VOCABULARY/), [versioning](https://osluchyk.github.io/factmodel/spec/VERSIONING/), [roadmap](https://osluchyk.github.io/factmodel/spec/ROADMAP/) and [decision records](https://osluchyk.github.io/factmodel/decisions/).
- What changed in each release: [CHANGELOG.md](https://github.com/OSluchyk/factmodel/blob/v0.8.0/CHANGELOG.md).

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

Without `FACT_PG_DSN`, the PostgreSQL tests are skipped. See [CONTRIBUTING.md](https://github.com/OSluchyk/factmodel/blob/v0.8.0/CONTRIBUTING.md).

## License

Apache License 2.0. See [LICENSE](https://github.com/OSluchyk/factmodel/blob/v0.8.0/LICENSE) and [NOTICE](https://github.com/OSluchyk/factmodel/blob/v0.8.0/NOTICE).
