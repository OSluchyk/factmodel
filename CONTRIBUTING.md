# Contributing

## How to contribute

1. Fork the repository, or create a branch if you have write access. Never push to `main` directly.
2. Set up the environment: `uv sync` (Python 3.12+ and [uv](https://docs.astral.sh/uv/)).
3. Make the change, with tests. The example models (`examples/chinook`, `examples/qcew`, `examples/tpch`) and the hard cases (`tests/fixtures/hard-cases/`) must stay green.
4. Run the checks below until they pass.
5. Open a pull request with the description below.

## Running checks

```bash
uv sync
uv run ruff check .
uv run ruff format --check .
uv run mypy src
docker compose up -d --wait
FACT_PG_DSN=postgresql://postgres@localhost:55432/postgres uv run pytest -q -n auto
uv run fact check --root examples/chinook
uv run fact check --root examples/qcew
uv run fact check --root examples/tpch
```

`compose.yaml` starts a local PostgreSQL that holds only synthetic rows; without `FACT_PG_DSN`, the PostgreSQL tests are skipped. With `FACT_NAME_GRID=1` the suite also tries every word of the language as a name, which takes minutes; set it after a change to the DDL reader. The night run of CI sets it. `-n auto` (pytest-xdist) runs the tests on every core; tests that write the same files of the tree, or whose tables meet in the test database, carry the same `xdist_group` mark and run on one worker (`--dist=loadgroup` is in `pyproject.toml`). For the documentation site, run `uv run mkdocs build --strict`.

A test skips when what it needs is missing (PostgreSQL, the `sqlite3` or `duckdb` shell, the DuckDB `tpch` extension), so the suite runs without them; `-rs` names each skipped test and why. A skipped test reports as passed, so CI does not let one through: the jobs `tests` and `heavy` provide every tool and set `FACT_REQUIRE_TOOLS=1`, and with it a skip fails (`tests/skips_plugin.py`). Set it yourself only when you have them all. A test that runs only when a variable is set (`FACT_NAME_GRID`, `FACT_DSN_QCEW_REAL`) carries `@pytest.mark.opt_in("<VARIABLE>")` and its skip is kept. A new skip reason goes in `REASONS` of `tests/test_skips.py`, with who provides it in CI. `scripts/ci/duckdb-shell.sh <folder>` puts the DuckDB shell of the locked `duckdb` version in a folder (Linux on x86-64); after a change of that version in `uv.lock`, name the new file and its digest there.

`tests/sql_forms/cases.yaml` is the shared set of SQL forms on which a change failed before; `tests/sql_forms/test_sql_forms.py` takes each of them through the paths of `factmodel` that its kind can take. A form on which a change failed is added there as one entry, with no change to a Python file. Only a form that the set cannot hold yet, such as one that needs another model, changes a Python file too. The condition of a join or of a current-row rule is added as an entry of the kind `condition`, which names one of the three models that the test builds and the place of the condition in it: `<entity>.<key>` for the join of a relationship, `<entity>` for the current-row rule. Write each statement, condition, result, reason, note and sentence in quotes or as a block: YAML cuts a plain text at ` #` and reads a plain `NULL` or `1.0` as another value. A check that fails on `main` today carries a mark in its entry: it says what `factmodel` gives there and why, and the check fails as soon as it gives anything else, the right answer too. The pull request that repairs the form takes the mark off. A reference that is read against a model is a case of the kind `reference`: it names one of the models of the set, which `tests/sql_forms/models.py` builds, and the finding it must get (`none`, `without the rule`, `unverified` or `repeats rows`). It reads the tables of that model and its own CTEs; where it reads another table, a system table, a file or a function that stands in the place of a table, the checks that run it fail (`UNNEST` of its own values is allowed). Its one mark names the finding that `factmodel` gives today. To run the set: `FACT_PG_DSN=postgresql://postgres@localhost:55432/postgres uv run pytest -q tests/sql_forms`.

Optional: `uv run pre-commit install` runs ruff and the file hygiene hooks on every commit.

CI (`.github/workflows/ci.yml`) runs once per commit:

- **Pull request** (jobs `static`, `tests` and `check`), on the locked dependencies. `static` runs ruff, mypy, the package, the site and the three gates. `tests` runs the whole suite with PostgreSQL and the DuckDB shell, shared among four machines, on every core of each (`pytest -q -n auto -rs`, a skip fails). `check` passes only when both passed, so it is the one to read. A new push to the branch cancels the run before it.
- **Push to `main`**: the same, on the merge commit. That is the commit a release tags. A later merge does not cancel it.
- **Each night and on demand** (Actions, ci, Run workflow; jobs `heavy` and `fresh`): the suite with `FACT_NAME_GRID=1` and `FACT_ALL_CODES=1`, where a skip fails too, and the suite on the newest dependencies and Python 3.13, which names its skipped tests and lets them pass (it has no PostgreSQL). Nightly, not weekly, so a merge of the day is checked by the grids before the next release; the release block reads the last of these runs.
- A pushed branch without a pull request, and a tag, run nothing.

To run one of the four parts, as CI does: `FACT_TEST_PART=2/4 uv run pytest -q -n auto -rs`. The part of a test comes from its id (`tests/parts_plugin.py`), so a new test needs no entry anywhere.

## From a change to a release

A change does not need a release. Each change ends in a merge; a release is made when the owner asks for one.

1. **The change.** A branch, the change with its tests, and a changelog entry in a file of its own in `changelog.d/` ([how](changelog.d/README.md)); `CHANGELOG.md` stays as it is, so two changes never conflict there. The version in `pyproject.toml` does not change.
2. **The merge block**, `scripts/release/merge.sh` (copied to `_work/merge-<issue>.sh`, the messages in `_work/merge-<issue>/`): the checks above once (locked, PostgreSQL, `-n auto`), commit, push, pull request, CI of the pull request watched, `gh pr merge --merge`, CI of `main` on the merge commit watched. A merge commit, not a fast-forward: `gh` has no fast-forward merge, and the merge commit is the commit CI of `main` checks and a release tags. Each step prints its name; a step whose work is done is skipped when the block runs again.
3. **A release, when asked.** A pull request runs `uv run python scripts/release/changelog.py <version> <date>`, which gathers `changelog.d/` into the section `## <version> - <date>` of `CHANGELOG.md`, and sets the version in `pyproject.toml` and the README links; it is merged with the merge block. Then **the release block**, `scripts/release/release.sh` (copied to `_work/release-<version>.sh`), checks that the head of `main` is that commit and that its `ci` run passed, and reads the last night run. It does not run the suite again. Then the version, the three gates, `uv build`, `twine check --strict`, the tag, the GitHub release (its notes are the section of the version, written short by `scripts/release/notes.sh` when it is longer than GitHub takes), the `publish` run watched, `fact demo` from PyPI, and the attestation of each file on PyPI checked. It takes under 15 minutes when CI is green.
4. **A regression of a published release** may get a patch release of its own right after its merge; the issue says so.

An agent that makes the change runs, on the locked dependencies and with PostgreSQL, the checks that need no test, the tests of what the change touches (the tests of each changed module and of the modules that import it, and each new test) and its breaks. After a change to the DDL reader it sets `FACT_NAME_GRID=1`. When it cannot tell which tests a change touches, it runs the whole suite. The whole suite on the pull request is CI's: the work is done when `check` passed on the last commit. The other combinations (newest dependencies, without PostgreSQL) are CI's too.

## Rules

- Clean room: write from the specification and general knowledge only. Never copy code, names, data or documents from an employer, a client or another private project. Examples use public datasets.
- English only, plain and short. Use a hyphen, not an em dash.
- No data and no secrets in the repository. Connection strings live in environment variables only.
- Every change has a changelog entry in `changelog.d/` that says why.
- The vocabulary has one source, `spec/VOCABULARY.md`; code reads it through `factmodel.vocabulary`.
- A contract change that removes or renames a key, changes the meaning of a key or value, or changes an algorithm's result needs a decision record in `decisions/` (see [decisions/README.md](decisions/README.md)). An additive change needs a CHANGELOG entry and a line in `spec/CORE-CHANGES.md`. A defect fix needs a CHANGELOG entry (D-018).

## Pull request description

1. Outcome in two sentences.
2. Files created and updated.
3. Verification output, pasted as is.
4. Spec edits, with old and new text.
5. Confirmed / inferred / unknown, kept apart.

## Commit messages

- First line: imperative mood, at most 72 characters. Example: `Add the rollup probe kind`.
- Body: what changed and why, wrapped at 72 characters.
- No attribution trailers (no co-author or tool lines).
