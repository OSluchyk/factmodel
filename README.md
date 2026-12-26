# FactModel

**FactModel helps you build, validate and maintain a semantic model of your database.** The framework gives teams and AI agents a shared way to describe what the database contains, how its tables relate and how to calculate business metrics. The model lives in Git alongside the evidence that supports it.

## One physical layer, many semantic layers

The **physical layer** describes the database once. It records tables, columns, keys, relationships and what each row represents.

Each **semantic layer** builds on that shared foundation for a specific use case. It defines the business terms, measures and filters that a report, application or AI agent needs.

![Sales, customer and catalog metrics share one physical model of a store database.](https://raw.githubusercontent.com/OSluchyk/factmodel/d307b60c3fd9804e724caa8c82c9902837aef510/docs/assets/model-layers.svg)

For example, a sales report needs monthly revenue, while a catalog report needs tracks sold by genre. Both use the same link between invoices and line items. You define that relationship once in the physical layer and test each report against its own expected answers.

## Build, validate and maintain the model

1. **Build.** Capture the database schema with `fact snapshot` and generate draft entities with `fact draft`. Review the keys and relationships, then define a semantic layer for each use case.
2. **Validate.** Run SQL tests called probes on your data and save the results as evidence. Use `fact equivalence run` to compare the answers each layer produces with known answers. Run `fact check` in CI to validate the model files and recorded evidence.
3. **Maintain.** Take a new snapshot and run `fact sync` to see what changed since the previous snapshot and where the model differs. Review stale evidence with `fact status`. Rerun probes and affected layers' tests after changes to the schema or data.

## Try the demo

```bash
pip install factmodel
fact demo
```

The demo creates a Chinook model and a SQLite database with synthetic data in `factmodel-demo`. It compares two queries for each question. The first query sums invoice totals after joining invoices to line items. An invoice with three items counts three times. The revenue measure sums the value of each line item once.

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

Run the commands the demo prints at the end. `fact check` validates the model and its recorded evidence. `fact lookup` shows the definitions an agent can use to answer questions about purchases.

## Example from published wage data

A simple average gives every county the same weight, regardless of how many people work there. For Maryland in the first quarter of 2025, averaging the 25 county rows gives a weekly wage of $1,274 for private employment. The US Bureau of Labor Statistics (BLS) reports $1,586 statewide.

The QCEW model combines county wage and employment totals before calculating the weekly wage. That gives the same $1,586 as BLS. See [the calculation](https://github.com/OSluchyk/factmodel/blob/v0.9.0/examples/qcew/measurements/avg-weekly-wage-average-of-rows.txt) and [the formula](https://github.com/OSluchyk/factmodel/blob/v0.9.0/examples/qcew/registers/hazards/H-0002.yaml).

## Getting started

FactModel requires Python 3.12 or later and is tested on Linux and macOS. For a live database, run `pip install "factmodel[sql]"`, with `[duckdb]` or `[postgres]` for those engines.

- The [quickstart](https://osluchyk.github.io/factmodel/docs/quickstart/) builds a model of the eight TPC-H tables on DuckDB, from proposed keys and joins to a model that passes `fact check`. The [quickstart on SQLite](https://osluchyk.github.io/factmodel/docs/quickstart-sqlite/) takes two tables to a passing model in ten commands.
- The [tutorial](https://osluchyk.github.io/factmodel/docs/tutorial/chinook/) explains the Chinook model. The [QCEW tutorial](https://osluchyk.github.io/factmodel/docs/tutorial/qcew/) uses published BLS data.
- [What `fact check` tells you, and what it does not](https://osluchyk.github.io/factmodel/docs/guarantees/).

## CLI commands

Run `fact --help` to browse commands or add `--help` to any command to see its arguments. The [CLI reference](https://osluchyk.github.io/factmodel/reference/cli/) lists all options.

### Start a model and connect sources

| Command | Purpose |
| --- | --- |
| `fact demo` | Try the Chinook example locally with SQLite. |
| `fact init` | Create a model repository with configuration, agent instructions and CI checks. |
| `fact adapters` | List installed adapters and supported database engines. |
| `fact source add` | Register a data source and its access method. |
| `fact export-sql` | Print the SQL a database owner can run to export metadata. |
| `fact snapshot` | Capture a version of the source metadata. |

### Build the physical layer

| Command | Purpose |
| --- | --- |
| `fact draft` | Generate draft entities from a snapshot. |
| `fact propose keys` | Find potential keys by checking uniqueness and missing values. |
| `fact propose joins` | Find potential joins by measuring how often values match across tables. |
| `fact quote` | Cite a passage from a file at a specific Git revision as evidence. |
| `fact project` | Recompute derived files after editing the model. |

### Validate facts against data

| Command | Purpose |
| --- | --- |
| `fact probe generate` | Generate tests for facts you can verify with data. |
| `fact probe run` | Run the tests through the SQL adapter and save the counts. |
| `fact probe render` | Write a script for the database owner to run instead. |
| `fact probe intake` | Record the results as evidence and flag unexpected counts. |
| `fact check` | Validate model files and recorded evidence locally or in CI. |

### Test a semantic layer

| Command | Purpose |
| --- | --- |
| `fact equivalence run` | Compare results from the tool using the layer with reference results. |
| `fact equivalence script` | Prepare a comparison script for the database owner. |
| `fact equivalence accept` | Record the owner's approval of the latest run. |
| `fact bench` | Compare SQL generated by AI models with and without the semantic layer. |

### Maintain and share the model

| Command | Purpose |
| --- | --- |
| `fact sync` | Compare the latest snapshot with the previous snapshot and the model. |
| `fact status` | Show open issues, stale evidence and next steps. |
| `fact migrate` | Check compatibility with the installed framework and schemas. |
| `fact lookup` | Inspect a layer, entity or known hazard in a model or release. |
| `fact release` | Build a versioned copy of the model with release notes. |
| `fact export` | [Export a layer to dbt or Apache Ossie](https://osluchyk.github.io/factmodel/docs/exporters/round-trip-notes/). |

## Sources and examples

- **Adapters** read exported metadata, connect to SQLite, PostgreSQL or DuckDB through SQLAlchemy, or read [DDL from Git](https://osluchyk.github.io/factmodel/docs/adapters/reading-ddl/). You can also [package your own adapter](https://osluchyk.github.io/factmodel/docs/adapters/packaging/).
- **Example models** include [Chinook](https://github.com/OSluchyk/factmodel/tree/v0.9.0/examples/chinook) (retail, SQLite and PostgreSQL), [QCEW](https://github.com/OSluchyk/factmodel/tree/v0.9.0/examples/qcew) (BLS employment and wages on the published rows) and [TPC-H](https://github.com/OSluchyk/factmodel/tree/v0.9.0/examples/tpch) (DuckDB).

## Documentation

- Site: <https://osluchyk.github.io/factmodel/>, with the [CLI reference](https://osluchyk.github.io/factmodel/reference/cli/), the [schema reference](https://osluchyk.github.io/factmodel/reference/schemas/) and one page per [agent skill](https://osluchyk.github.io/factmodel/skills/).
- [Specification](https://osluchyk.github.io/factmodel/spec/SPEC/), [vocabulary](https://osluchyk.github.io/factmodel/spec/VOCABULARY/), [versioning](https://osluchyk.github.io/factmodel/spec/VERSIONING/), [roadmap](https://osluchyk.github.io/factmodel/spec/ROADMAP/) and [decision records](https://osluchyk.github.io/factmodel/decisions/).
- What changed in each release: [CHANGELOG.md](https://github.com/OSluchyk/factmodel/blob/v0.9.0/CHANGELOG.md).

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

Without `FACT_PG_DSN`, the PostgreSQL tests are skipped. See [CONTRIBUTING.md](https://github.com/OSluchyk/factmodel/blob/v0.9.0/CONTRIBUTING.md).

## License

Apache License 2.0. See [LICENSE](https://github.com/OSluchyk/factmodel/blob/v0.9.0/LICENSE) and [NOTICE](https://github.com/OSluchyk/factmodel/blob/v0.9.0/NOTICE).
