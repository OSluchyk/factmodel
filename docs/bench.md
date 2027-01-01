# Does the layer help a model write the right SQL: `fact bench`

`fact bench` asks a model the questions of a layer twice, once with the schema alone and once with the layer beside it, runs the SQL the model gives and compares its rows with the references of the layer's corpus. It runs on your machine, on your data, with your model and your key. Nothing is sent anywhere by the framework.

The first question it answers: can a cheaper model with the layer replace a frontier model?

## What you need

- A layer with a corpus (`semantic/<layer>/corpus/`) and a consumer, as `fact equivalence run` needs.
- A snapshot of the source (`fact snapshot`).
- One question per corpus item, as a person asks it, in `bench/<layer>/questions.json` at the root of the model: a JSON object of corpus item ID to question text. Write them by hand; a question built from the request by a template measures how well a model reads the template.
- A local copy of the data to run the SQL on (a SQLite or DuckDB file).
- A command that asks your model (below).

## The command that asks the model

The framework holds no client of any model and reads no key. You name a command with `--agent`. For every question it is started once, gets one JSON object on standard input and prints one JSON object:

```
in:  {"model": "<name>", "arm": "schema" | "layer", "item": "<corpus item>", "run": 1, "prompt": "<text>"}
out: {"sql": "<one SELECT statement>", "input_tokens": 812, "output_tokens": 64}
```

`prompt` is the whole text for the model. `model` is the name you gave with `--model`: your command maps it to an endpoint and reads the key from its own environment. `input_tokens` and `output_tokens` are optional; without them the report shows an estimate from the size of the text (four characters a token) and marks it `(estimated)`. Output that is not such an object, a non-zero exit code and a run over 120 seconds count as no answer: the run goes on and the item is an `error`. A command that cannot be started at all (text that does not split into words, a program that is not found) stops the bench before any question is asked.

A stand-in that calls no model, enough to try the command:

```python
import json, sys

asked = json.load(sys.stdin)
print(json.dumps({"sql": "SELECT COUNT(*) AS value FROM Invoice"}))
```

## Run it

```bash
fact bench --root <model> --layer <id> \
  --model <frontier> --model <cheap> --frontier <frontier> --cheap <cheap> \
  --agent "python ask.py"
```

| Option | What |
| --- | --- |
| `--model <name>` | A model to ask. Repeat it for a second one. |
| `--agent <command>` | The command that asks a model. Its answers are kept in `bench/<layer>/answers/`. |
| `--replay <file>` | Take the answers from a kept file in place of `--agent`: the same run is scored again with no call. |
| `--consumer` | Also ask the consumer of the layer, under the name `consumer`. It calls no model and should pass every item but those the corpus marks with `known_gap`, for which it gives no SQL (`error`): a check of the corpus and of the comparison. |
| `--cheap`, `--frontier` | Which of the models is which. With both, the report starts with the first question. |
| `--runs <n>` | Times each question is asked on each arm. Default 5. |
| `--source <id>` | The source to run on. Default: the source of the layer's first entity. |
| `--any-source` | Run the SQL of an answer on a source that is not a local file. Without it such a source is refused. |
| `--out <folder>` | Write under this folder in place of the root of the model. |

The number of calls is models x 2 x scored items x runs: two models, 40 items and 5 runs are 800 calls.

## What is compared

| Arm | The model is given |
| --- | --- |
| `schema` | The latest snapshot of the source as text: objects, fields, types and keys. |
| `layer` | The same text, then the layer as `fact lookup --layer` prints it. |

Every question ends with the output columns of the reference, in order ("Return exactly these columns, in this order: key, value"). The rows are compared by position, so a right answer with its columns in another order would fail; the names tell the model the shape of the answer, not how to compute it.

## How an answer is judged

The bench compares the rows returned by that run of the answer with the reference using the same `same_rows` comparison as `fact equivalence run`. Equal rows in any order, counting duplicates, give a `pass`. Different rows give a `fail`. This applies even to values such as a query ID that may change between runs.

- The text must parse as one query (`SELECT`, with or without `WITH`) with no statement that writes.
- On SQLite and DuckDB, the text check treats each ordinary line or block comment that sqlglot reads in the source dialect as one space, even inside `GROUP BY` or after the last `;`. A `/*!` block after that `;` is refused. A `/*!` block or `/*+` hint within the query keeps the original parsing rules.
- A query that becomes executable only after removing comments runs with write protection on the source. This includes a comment that SQLAlchemy would read as a request for a parameter.
- An answer that fails the text check, lacks the required protection or is refused by the engine gets an `error`.
- A corpus item is not scored, and the report says why, when its reference repeats rows, may drop rows or misses the join that picks the rows of an entity (D-029, D-034, D-062), when its reference read no row (any query that also reads none would pass), and when its mode is `same_count`. A `same_predicate` item is scored by its rows.

Each item gets a verdict per model and arm from its runs:

| Verdict | Runs |
| --- | --- |
| `stable_pass` | Every run returned the rows of the reference. |
| `flaky` | Some did. |
| `stable_fail` | None did. |
| `error` | At least one run could not be judged. |

## What it prints and writes

```
bench of layer customer-purchases on chinook-sqlite (sqlite), 2026-12-23: 31 items scored, 5 runs each

Can the cheap model with the layer replace the frontier model? (stable_pass)
  <cheap> with the layer:     .. of 31
  <frontier> with the schema:  .. of 31
  <frontier> with the layer:   .. of 31

model | arm | stable_pass | flaky | stable_fail | error | input tokens | output
...
```

After the table: each item that was not scored with its reason, and the items that got the same verdict from every model on every arm, which tell no model from another on this data.

Files, under `bench/<layer>/` at the root of the model (or under `--out`):

- `results/<source>@<day>.json`: the counts, every run of every item, the token totals, the text each arm was given, the questions, and the fingerprint of the layer, its consumer and its corpus.
- `answers/<source>@<day>.jsonl`: with `--agent`, every answer as it came, one JSON object a line. `--replay` reads this form.

A second run of the same day replaces both files once it has come to its end. A run that cannot start, or that stops before its end, leaves the answers of the earlier run as they were; what it had gathered stays beside them in a file that ends in `.part`.

**These files are not for a release.** A result holds the snapshot of the source as text, and the answers hold SQL a model wrote. They are at the root of the model and not under `semantic/`, so the last line of a release allowlist as `fact init` writes it (`'**'`, refuse) keeps them in the repository. An allowlist of your own that exports `bench/**` would send them out.

Exit code: 0 when every answer was judged; 1 when some answer could not be judged (the files are written and the cells are named); 2 when the bench could not run, with one line that says why and no result file.

## What a result does not tell you

- **That the references are right.** A pass says the answer returns the rows of the reference on this data. Probes and the review of the corpus speak for the references.
- **That a model is better in general.** A result holds for the models, the questions, the corpus and the rows of this run. With a few dozen items, a difference of one or two items is not a finding.
- **That a passing item tests a reading.** On seeded rows a wrong reading can return the right rows (a row count equals a sum of quantities when every quantity is 1). The report lists the items every cell answered alike; look at them before you trust a high score.
- **That an answer is safe to run anywhere.** A text check cannot tell what a function or view does. Only queries that need comment removal get the extra protection of a read-only transaction on DuckDB or query-only mode on SQLite. DuckDB can refuse even a sequence call in a branch that never runs. Answers that already ran keep their execution context, where a DuckDB view can advance a sequence. The bench sets no time or row limit, and DuckDB can read other files on the machine (`read_csv`, `read_text`). Run it on a local copy with a model you trust.
- **A colon before a name.** SQLAlchemy can still read `:name` as a parameter inside a string (`SELECT ':x'`), so the answer is an `error`.
