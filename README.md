# FactModel

**FactModel is a command-line tool for building and testing a semantic model of a database: its tables, its joins and how each business metric is calculated.** People and AI agents read the model when they write SQL (text-to-SQL), to see which joins and definitions to use.

Its tests find errors that the database does not report, such as a join that counts the same invoice several times.

## What it does

- **Describes a database.** It reads the schema and writes draft tables, keys and joins as YAML files, to be kept in Git.
- **Tests the description on the data.** Generated SQL tests count duplicate keys, missing values and rows that a join loses or repeats.
- **Holds the definition of each metric.** A semantic layer holds the terms, measures and filters of one use case. It is tested on questions with known answers.
- **Gives the definitions to AI agents.** An agent looks up joins, measures and known pitfalls with `fact lookup`.
- **Reports changes.** `fact sync` compares the model with a new snapshot of the schema. `fact check` checks the files of the model in CI.
- **Exports to other tools.** A semantic layer can be exported to dbt or Apache Ossie.

FactModel does not answer the questions of end users. An agent, a report or an application does that, with the definitions from the model.

## Try it

```bash
pip install factmodel
fact demo
```

The demo uses Chinook, a sample database of a digital music store. A customer buys tracks and gets an invoice. The invoice table holds one total for each invoice. The invoice line table holds one row for each track sold, with its price and quantity. The rows are synthetic.

`fact demo` writes the model and the data, a SQLite file, into the folder `factmodel-demo`. It asks three questions about sales and answers each with two queries: one that the database schema allows, and one that follows the model. The first question is how much customers paid in one year:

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

The first number is wrong. The query joins each invoice to its lines and adds the invoice total once for every line, so an invoice with three tracks counts three times. The second number is right: it equals the sum of the invoice totals without the join. The model records that an invoice has many lines, and it defines revenue as price times quantity, summed over the lines.

The demo ends with two commands to try next: `fact check` checks the files of the model, and `fact lookup` shows the definitions an agent reads.

## How it works

A model has two kinds of layers:

- The **physical layer** describes what is in the database: tables, columns, keys, joins and what one row means. A model has one.
- A **semantic layer** describes what the numbers mean for one use case, such as sales reports. A model can have many, and all of them use the same physical layer.

![A database is the source of the physical layer: read the schema, review the drafts, test on the data. A use case is the source of a semantic layer: pick tables and joins, define the metrics, compare the answers. AI agents and people then write SQL from the model, and semantic layers are exported to dbt or Apache Ossie.](https://raw.githubusercontent.com/OSluchyk/factmodel/6c95d851cbfd694af326e44ff370ac5370c803d9/docs/assets/how-it-works.svg)

### Build the physical layer

The physical layer starts from the database. `fact init` creates the model and `fact source add` registers the database.

1. **Read the schema.** `fact snapshot` saves the schema and `fact draft` writes a draft file for each table.
2. **Review the drafts.** A person or an AI agent copies the drafts to `physical/entities/`, writes what one row and each column mean, and adds the joins that the schema does not declare. Run `fact project` after each change to the model: it updates the generated files.
3. **Test on the data.** `fact probe generate` writes SQL tests, called probes. `fact probe run` runs them and `fact probe intake` saves the results as evidence.

### Build a semantic layer

A schema does not say how a business metric is calculated. A semantic layer starts from a use case: a list of its questions, with a known answer for each. A known answer is a SQL query whose result is already trusted. Each question is a file with its known answer. FactModel does not write a draft of this layer. A person writes it, or an AI agent with the [`layer-build` skill](https://osluchyk.github.io/factmodel/skills/layer-build/) that `fact init` adds to the model.

1. **Pick tables and joins.** Take from the physical layer only what the questions need.
2. **Define the metrics.** Give each metric a formula, and each term of the questions, such as country or period, a column or a filter. Then add a small function, called the consumer, that turns a question into SQL with these definitions.
3. **Compare the answers.** `fact equivalence run` runs the SQL of the consumer for each question and compares the result with the known answer. If they differ, correct the layer. The owner of the use case approves the result with `fact equivalence accept`.

Each use case has its own layer because one word can have two meanings. In a sales report, an active customer is one who bought something. In a support report, it is one who sent a request.

The Chinook tutorial [adds a small semantic layer](https://osluchyk.github.io/factmodel/docs/tutorial/chinook/#6-add-a-semantic-layer-a-consumer-and-a-corpus) with all its files.

### Use and maintain the model

- **Use.** `fact lookup` shows the definitions to an agent or a person who writes SQL. `fact export` writes a semantic layer for dbt or Apache Ossie.
- **Check.** `fact check` fails when files contradict each other or a fact has no evidence.
- **Maintain.** After a schema change, take a new snapshot and run `fact sync` to see what changed and where the model differs. `fact status` lists open issues and old evidence to measure again.

## Connect a database

FactModel requires Python 3.12 or later and is tested on Linux and macOS. Each database needs its own install line:

| Database | Install |
| --- | --- |
| SQLite | `pip install "factmodel[sql]"` |
| PostgreSQL | `pip install "factmodel[sql,postgres]"` |
| DuckDB | `pip install "factmodel[sql,duckdb]"` |

Guides:

- [Quickstart on SQLite](https://osluchyk.github.io/factmodel/docs/quickstart-sqlite/): a database with two tables, regions and sales. Ten commands lead from an empty folder to a model that passes `fact check`.
- [Quickstart on DuckDB](https://osluchyk.github.io/factmodel/docs/quickstart/): the eight tables of the TPC-H benchmark, with customers, orders and suppliers. The tables declare no keys, and FactModel proposes the keys and joins from the rows.
- [Chinook tutorial](https://osluchyk.github.io/factmodel/docs/tutorial/chinook/): the music store of the demo, from an empty folder to tests, a semantic layer, a release and exports.
- [QCEW tutorial](https://osluchyk.github.io/factmodel/docs/tutorial/qcew/): jobs and wages in Delaware and Maryland by area and industry, published by the US Bureau of Labor Statistics (BLS). The tutorial loads the data into a finished example model, tests the model on it and answers one question.
- [What `fact check` checks, and what it does not](https://osluchyk.github.io/factmodel/docs/guarantees/).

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
| `fact project` | Update the generated files after a change to the model. |

### Test the description on the data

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
| `fact equivalence run` | Compare the results a semantic layer gives with known answers. |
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
- **Read an export** (`export`): the database owner runs the SQL that `fact export-sql` prints, and FactModel gets no login. The [BigQuery guide](https://osluchyk.github.io/factmodel/docs/adopters/bigquery/) shows how.
- **Read `CREATE TABLE` files in Git** (`git`): see [reading DDL](https://osluchyk.github.io/factmodel/docs/adapters/reading-ddl/).

Other sources can be added with an adapter: see [adapter packaging](https://osluchyk.github.io/factmodel/docs/adapters/packaging/).

Three example models are in the repository:

- [Chinook](https://github.com/OSluchyk/factmodel/tree/v0.10.0/examples/chinook): the music store of the demo, on SQLite and PostgreSQL.
- [QCEW](https://github.com/OSluchyk/factmodel/tree/v0.10.0/examples/qcew): jobs and wages in Delaware and Maryland, published by BLS, on DuckDB.
- [TPC-H](https://github.com/OSluchyk/factmodel/tree/v0.10.0/examples/tpch): customers, orders and suppliers of the TPC-H benchmark, on DuckDB.

## Documentation

- Site: <https://osluchyk.github.io/factmodel/>, with the [CLI reference](https://osluchyk.github.io/factmodel/reference/cli/), the [schema reference](https://osluchyk.github.io/factmodel/reference/schemas/) and one page per [agent skill](https://osluchyk.github.io/factmodel/skills/).
- [Specification](https://osluchyk.github.io/factmodel/spec/SPEC/), [vocabulary](https://osluchyk.github.io/factmodel/spec/VOCABULARY/), [versioning](https://osluchyk.github.io/factmodel/spec/VERSIONING/), [roadmap](https://osluchyk.github.io/factmodel/spec/ROADMAP/) and [decision records](https://osluchyk.github.io/factmodel/decisions/).
- What changed in each release: [CHANGELOG.md](https://github.com/OSluchyk/factmodel/blob/v0.10.0/CHANGELOG.md).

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

Without `FACT_PG_DSN`, the PostgreSQL tests are skipped. See [CONTRIBUTING.md](https://github.com/OSluchyk/factmodel/blob/v0.10.0/CONTRIBUTING.md).

## License

Apache License 2.0. See [LICENSE](https://github.com/OSluchyk/factmodel/blob/v0.10.0/LICENSE) and [NOTICE](https://github.com/OSluchyk/factmodel/blob/v0.10.0/NOTICE).
