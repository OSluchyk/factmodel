# FactModel

**FactModel is a command-line tool for building and testing a semantic model of your database: its tables, its joins and how each business metric is calculated.** People and AI agents read the model when they write SQL (text-to-SQL), so they all use the same joins and the same definitions.

It is for teams whose queries run without an error and still return a wrong number, for example because a join counts the same invoice several times.

## What you can do with it

- **Describe your database.** Read its schema and get draft tables, keys and joins as YAML files that you keep in Git.
- **Test the description on your data.** Generated SQL tests count duplicate keys, missing values and rows that a join loses or repeats.
- **Define each metric once.** A semantic layer holds the terms, measures and filters of one use case. You test it on questions whose answers you already know.
- **Give the definitions to an AI agent.** The agent looks up joins, measures and known pitfalls instead of guessing them from column names.
- **Notice changes.** Compare the model with the database after a schema change, and run `fact check` in CI.
- **Use a layer in other tools.** Export it to dbt or Apache Ossie.

FactModel does not run queries for your users. Your agent, report or application does that, with the definitions from the model.

## Try it

```bash
pip install factmodel
fact demo
```

You need no database. The demo writes a model of a music store (Chinook) and a SQLite file with synthetic rows into `factmodel-demo`. It asks three questions and answers each with two queries: one that the database schema allows, and one that follows the model. The first question:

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

The first query adds the invoice total once for every line, so an invoice with three lines counts three times. The model records that an invoice has many lines and defines revenue as a sum over the lines, so each line counts once.

The demo ends with two commands to try next: `fact check` checks the files of the model, and `fact lookup` shows the definitions an agent reads.

## How it works

A model has two parts:

- The **physical layer** describes what is in the database: tables, columns, keys, joins and what one row means. You describe it once.
- A **semantic layer** describes what the numbers mean for one use case, such as sales reports. You can have many, and all of them use the same physical layer.

![Three semantic layers, for sales, customers and catalog, use one physical layer that describes a store database.](https://raw.githubusercontent.com/OSluchyk/factmodel/d307b60c3fd9804e724caa8c82c9902837aef510/docs/assets/model-layers.svg)

For example, monthly revenue and tracks sold by genre both start from the lines of an invoice. The physical layer says once how a line links to its invoice and to its track. Each semantic layer has its own test questions.

You work in three steps:

1. **Build.** `fact init` creates the model and `fact source add` registers your database. `fact snapshot` reads the schema and `fact draft` writes draft files. You or an agent review the drafts and copy them to `physical/entities/`, then add a semantic layer for each use case. Run `fact project` after each change to the model: it updates the generated files.
2. **Test.** `fact probe generate` writes SQL tests, called probes. `fact probe run` runs them on your data and `fact probe intake` saves the results as evidence. `fact equivalence run` compares the numbers of a semantic layer with the answers you know. `fact check` fails when files contradict each other or a fact has no evidence.
3. **Maintain.** After a schema change, take a new snapshot and run `fact sync` to see what changed and where the model differs. `fact status` lists open issues and old evidence to measure again.

## An example on published data

Averages can go wrong too. For Maryland in the first quarter of 2025, averaging the 25 county rows gives a weekly wage of $1,274 for private employment. The US Bureau of Labor Statistics (BLS) reports $1,586 statewide. The simple average gives a small county the same weight as a large one.

The example model of this data (QCEW) calculates the wage from total wages and total employment. That gives the same $1,586 as BLS. See [the calculation](https://github.com/OSluchyk/factmodel/blob/v0.9.0/examples/qcew/measurements/avg-weekly-wage-average-of-rows.txt) and [the formula](https://github.com/OSluchyk/factmodel/blob/v0.9.0/examples/qcew/registers/hazards/H-0002.yaml).

## Start with your own database

You need Python 3.12 or later. FactModel is tested on Linux and macOS. To connect to a database, install the extra for it:

| Database | Install |
| --- | --- |
| SQLite | `pip install "factmodel[sql]"` |
| PostgreSQL | `pip install "factmodel[sql,postgres]"` |
| DuckDB | `pip install "factmodel[sql,duckdb]"` |

Then follow a guide:

- [Quickstart on SQLite](https://osluchyk.github.io/factmodel/docs/quickstart-sqlite/): two tables, from an empty folder to a model that passes `fact check` in ten commands.
- [Quickstart on DuckDB](https://osluchyk.github.io/factmodel/docs/quickstart/): eight tables that declare no keys. FactModel proposes the keys and joins from the rows.
- [Chinook tutorial](https://osluchyk.github.io/factmodel/docs/tutorial/chinook/): a model from an empty folder to tests, a semantic layer, a release and exports.
- [QCEW tutorial](https://osluchyk.github.io/factmodel/docs/tutorial/qcew/): loads the data BLS publishes into a finished example model, tests the model on it and answers one question.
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
| `fact snapshot` | Read the schema of a source and save it with its date. |

### Describe the database

| Command | Purpose |
| --- | --- |
| `fact draft` | Write a draft file for each table of a snapshot. |
| `fact propose keys` | Find potential keys by checking uniqueness and missing values. |
| `fact propose joins` | Find potential joins by measuring how often values match across tables. |
| `fact quote` | Cite a passage from a file at a specific Git revision as evidence. |
| `fact project` | Update the generated files after you edit the model. |

### Test the description on your data

| Command | Purpose |
| --- | --- |
| `fact probe generate` | Write SQL tests (probes) for the facts that data can confirm. |
| `fact probe run` | Run the tests on a connected database and save the counts. |
| `fact probe render` | Write a script for the database owner to run instead. |
| `fact probe intake` | Record the results as evidence and flag unexpected counts. |
| `fact check` | Check the model files and the saved evidence, locally or in CI. It reads no database. |

### Test a semantic layer

| Command | Purpose |
| --- | --- |
| `fact equivalence run` | Compare the results a semantic layer gives with the answers you know. |
| `fact equivalence script` | Prepare a comparison script for the database owner. |
| `fact equivalence accept` | Record the owner's approval of the latest run. |
| `fact bench` | Compare SQL generated by AI models with and without the semantic layer. |

### Maintain and share the model

| Command | Purpose |
| --- | --- |
| `fact sync` | Compare the latest snapshot with the one before it and with the model. |
| `fact status` | Show open issues, stale evidence and next steps. |
| `fact migrate` | Check compatibility with the installed framework and schemas. |
| `fact lookup` | Show a semantic layer, a table or a known pitfall. An agent reads the model with it. |
| `fact release` | Build a versioned copy of the model with release notes. |
| `fact export` | [Export a layer to dbt or Apache Ossie](https://osluchyk.github.io/factmodel/docs/exporters/round-trip-notes/). |

## Databases and examples

FactModel is tested on SQLite, PostgreSQL and DuckDB. It is built to read other databases too, but those are not verified yet. There are three ways to read a schema:

- **Connect to the database** (`sql`): any database with a SQLAlchemy dialect.
- **Read an export** (`export`): you run the SQL that `fact export-sql` prints, and FactModel gets no login. The [BigQuery guide](https://osluchyk.github.io/factmodel/docs/adopters/bigquery/) shows how.
- **Read `CREATE TABLE` files in Git** (`git`): see [reading DDL](https://osluchyk.github.io/factmodel/docs/adapters/reading-ddl/).

You can also [write your own adapter](https://osluchyk.github.io/factmodel/docs/adapters/packaging/).

Three example models are in the repository:

- [Chinook](https://github.com/OSluchyk/factmodel/tree/v0.9.0/examples/chinook): a music store, on SQLite and PostgreSQL.
- [QCEW](https://github.com/OSluchyk/factmodel/tree/v0.9.0/examples/qcew): employment and wages published by BLS.
- [TPC-H](https://github.com/OSluchyk/factmodel/tree/v0.9.0/examples/tpch): the eight tables of the TPC-H benchmark, on DuckDB.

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
