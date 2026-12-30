"""One shared set of SQL forms on which a change to factmodel failed before (``cases.yaml``),
taken through each path of factmodel below that can take the form.

Adding a form is one entry of the file. ``reader.py`` says what an entry is, ``tests/engines.py``
how a result is written. The paths:

1. ``render``: the statement bound and rendered as ``fact equivalence`` does it, then run on the
   engine: it gives the result the case holds.
2. ``script``: the statements as one corpus item. The local run and the output of the script,
   run by its shell, each give the outcome the case holds. An item that always passes stands
   beside it, so a shell that runs nothing is no ``error`` of the form.
3. ``dbt`` and ``ossie``: SQL that stands inside a layer, written by ``fact export`` for that
   target (``exports.py``). The text of the file, run as plain SQL, gives the result of path 1 on
   the same engine, or the element is left out with a note. A dbt metric may also stay without the
   predicate its measure names, when a note says so.

A check that the code does not meet today carries a mark in its entry. It fails as soon as the
code gives anything but what the mark says: the right answer too, so that the change that repairs
the form takes the mark off.
"""

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

from factmodel.equivalence import compare, harness
from factmodel.model.loader import load_model
from tests import engines
from tests.sql_forms import exports, reader
from tests.sql_forms.reader import DBT, OSSIE, RENDER, SCRIPT, Case, Check, Outcomes

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "fixtures" / "hard-cases" / "layer-minimal"
CASES, PROBLEMS = reader.read((Path(__file__).parent / "cases.yaml").read_text(encoding="utf-8"))


class AsMarked(Exception):
    """The check fails, and gives exactly what its mark says."""


def _needs(check: Check) -> list[pytest.MarkDecorator]:
    needs = []
    if check.engine == engines.POSTGRES:
        needs.append(pytest.mark.skipif(not engines.PG_DSN, reason="FACT_PG_DSN is not set"))
    if check.path == SCRIPT:
        shell = {
            engines.SQLITE: pytest.mark.skipif(
                shutil.which("sqlite3") is None, reason="sqlite3 CLI not installed"
            ),
            engines.POSTGRES: pytest.mark.skipif(
                shutil.which("psql") is None, reason="psql not installed"
            ),
            engines.DUCKDB: pytest.mark.skipif(
                shutil.which("duckdb") is None, reason="duckdb CLI not installed"
            ),
        }
        needs.append(shell[check.engine])
    if check.mark is not None:
        needs.append(pytest.mark.xfail(strict=True, raises=AsMarked, reason=check.mark.reason))
    return needs


def _checks(*paths: str) -> list[Any]:
    return [
        pytest.param(
            case,
            check,
            marks=_needs(check),
            id="-".join([case.name, *([check.path] if len(paths) > 1 else []), check.engine]),
        )
        for case in CASES
        for check in case.checks
        if check.path in paths
    ]


def _judge(case: Case, check: Check, given: object, same: Callable[[Any], bool]) -> None:
    """``same`` says whether what factmodel gives is what the case holds, or what a mark says."""
    said = (
        f"{case.name}, path {check.path}, {check.engine}: "
        f"the case holds [{check.held}], factmodel gives [{given}]"
    )
    holds = same(check.held)
    if not holds and check.mark is not None and same(check.mark.gives):
        raise AsMarked(said)
    assert holds, said


def test_every_entry_of_the_file_is_a_case() -> None:
    assert not PROBLEMS, "\n".join(PROBLEMS)


def test_a_mark_excuses_only_what_it_names() -> None:
    held, gives = Outcomes("fail", "fail"), Outcomes("fail", "pass")
    check = Check(SCRIPT, engines.SQLITE, held, reader.Mark(gives, "why"))
    case = Case("a-case", "", "", "same_rows", None, (check,))
    (expected,) = [mark.mark for mark in _needs(check) if mark.name == "xfail"]
    # strict: the right answer fails the run; and only AsMarked is the expected failure
    assert expected.kwargs == {"strict": True, "raises": AsMarked, "reason": "why"}
    with pytest.raises(AsMarked):
        _judge(case, check, gives, gives.__eq__)
    other = Outcomes("pass", "error")
    with pytest.raises(AssertionError, match=r"holds \[local fail.*gives \[local pass"):
        _judge(case, check, other, other.__eq__)
    _judge(case, check, held, held.__eq__)
    # numbers that a double cannot tell apart: the right answer is no expected failure
    _judge(case, check, held, lambda _: True)


def test_an_error_names_a_reason() -> None:
    result = harness.RunResult("a", "b", "c", "sqlite", "2026-10-27")
    result.items = [harness.ItemResult("a-case", "same_rows", "error")]
    with pytest.raises(AssertionError, match="names no reason"):
        _outcome(result, "a-case")


# --- path 1: bind and render -------------------------------------------------------------------


@pytest.mark.parametrize(("case", "check"), _checks(RENDER))
def test_path_1_render(case: Case, check: Check) -> None:
    sql = compare.render(compare.bind(case.consumer, {}), check.engine)
    result = engines.run(check.engine, sql)
    _judge(
        case, check, engines.write(result), lambda text: engines.same(check.engine, text, result)
    )


# --- path 2: the script against the local run --------------------------------------------------

LAYER = "employment"
# an item beside the case, whose name no case can have
CONTROL = "control_item"
CONSUMER = 'def compile(request, layer):\n    return request["sql"]\n'


def _model(root: Path, case: Case, engine: str) -> None:
    """A model whose corpus is the case and the control: the consumer gives a statement as it is."""
    shutil.copytree(MODEL, root, ignore=shutil.ignore_patterns("expected"))
    source = root / "sources" / "stats-db.yaml"
    text = source.read_text(encoding="utf-8").replace("engine: postgres", f"engine: {engine}")
    source.write_text(text, encoding="utf-8")
    (root / "consumers").mkdir()
    (root / "consumers" / "echo.py").write_text(CONSUMER, encoding="utf-8")
    consumer = root / "semantic" / LAYER / "consumer.yaml"
    dropped = ("interface", "corpus", "  location", "threshold")
    lines = consumer.read_text(encoding="utf-8").splitlines()
    lines = [line for line in lines if not line.startswith(dropped)]
    lines += ["interface: consumers/echo.py:compile", "corpus:", "  location: corpus"]
    consumer.write_text("\n".join(lines) + "\n", encoding="utf-8")
    item: dict[str, Any] = {
        "id": case.name,
        "request": {"sql": case.consumer},
        "reference": case.reference,
        "mode": case.mode,
    }
    if case.expect is not None:
        item["expect"] = case.expect
    corpus = root / "semantic" / LAYER / "corpus"
    corpus.mkdir()
    control = {**item, "id": CONTROL, "request": {"sql": "SELECT 1"}, "reference": "SELECT 1"}
    control.pop("expect", None)
    for one in (item, control):
        (corpus / f"{one['id']}.yaml").write_text(exports.yaml_of(one), encoding="utf-8")


def _outcome(result: harness.RunResult, name: str) -> str:
    (item,) = [item for item in result.items if item.id == name]
    assert item.outcome != "error" or item.detail, f"{item.id}: an error that names no reason"
    return item.outcome


def _both_ways(
    case: Case, engine: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Outcomes:
    # the database is named without its folder, so nothing depends on the path of that folder
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "model"
    _model(root, case, engine)
    model = load_model(root)
    url, variables = engines.empty_database(engine, tmp_path)
    how: Any = {"source": "stats-db", "dialect": engine, "ran_on": "2026-10-27"}
    local = harness.run(root, model, LAYER, url=url, **how)
    script = tmp_path / "script.sh"
    script.write_text(harness.script(root, model, LAYER, engine), encoding="utf-8")
    env = {**os.environ, **variables}
    env.pop("RUN_SQL", None)  # it names another command than the shell of the engine
    done = subprocess.run(["bash", str(script)], env=env, capture_output=True, check=True)
    results = tmp_path / "results.jsonl"
    results.write_bytes(done.stdout)
    owner = harness.from_results(root, model, LAYER, results, **how)
    assert _outcome(local, CONTROL) == "pass", f"{engine} does not run SELECT 1"
    assert _outcome(owner, CONTROL) == "pass", f"the shell of {engine} does not run SELECT 1"
    return Outcomes(_outcome(local, case.name), _outcome(owner, case.name))


@pytest.mark.parametrize(("case", "check"), _checks(SCRIPT))
def test_path_2_script(
    case: Case, check: Check, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given = _both_ways(case, check.engine, tmp_path, monkeypatch)
    _judge(case, check, given, given.__eq__)


def test_a_statement_reaches_the_consumer_as_it_is(tmp_path: Path) -> None:
    sql = "SELECT 'é😀\x7f\ufffe\t\\' AS x"
    _model(tmp_path / "model", Case("a-case", sql, sql, "same_rows", None, ()), engines.SQLITE)
    corpus = tmp_path / "model" / "semantic" / LAYER / "corpus"
    item = YAML(typ="safe", pure=True).load(corpus / "a-case.yaml")
    assert (item["request"]["sql"], item["reference"]) == (sql, sql)


def test_a_shell_that_runs_nothing_is_no_error_of_a_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = tmp_path / "bin" / "sqlite3"
    shell.parent.mkdir()
    shell.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    shell.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shell.parent}{os.pathsep}{os.environ['PATH']}")
    # two widths: from a shell that works the script gives an error too
    case = Case("a-case", "SELECT 1 AS x", "VALUES (NULL, NULL)", "same_count", None, ())
    with pytest.raises(AssertionError, match="the shell of sqlite does not run SELECT 1"):
        _both_ways(case, engines.SQLITE, tmp_path, monkeypatch)


def test_the_path_of_a_check_needs_no_quotes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shell gets one name with no folder in it, and it and the local run stay in the folder
    of the check: a space, a ``?`` or a ``%`` in its path would split or cut an address."""
    shell = tmp_path / "bin" / "sqlite3"
    shell.parent.mkdir()
    log = '{ pwd; printf "%s\\n" "$#" "$@"; } > "$SHELL_LOG"'
    shell.write_text(f"#!/bin/sh\n{log}\nexit 1\n", encoding="utf-8")
    shell.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shell.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("SHELL_LOG", str(tmp_path / "log"))
    folder = tmp_path / "two words?a=1 %20 #1"
    folder.mkdir()
    case = Case("a-case", "SELECT 1 AS x", "SELECT 1 AS x", "same_rows", None, ())
    with pytest.raises(AssertionError, match="the shell of sqlite does not run SELECT 1"):
        _both_ways(case, engines.SQLITE, folder, monkeypatch)
    said = (tmp_path / "log").read_text(encoding="utf-8").splitlines()
    assert said == [str(folder), "1", "empty.sqlite"]
    assert {path.name for path in tmp_path.iterdir()} == {"bin", "log", folder.name}


# --- path 3: the two exports --------------------------------------------------------------------


@pytest.mark.parametrize(("case", "check"), _checks(DBT, OSSIE))
def test_path_3_export(case: Case, check: Check, tmp_path: Path) -> None:
    assert case.element is not None
    given = exports.BY_TARGET[check.path](case.element, check.engine, tmp_path)
    _judge(case, check, given, lambda held: given.is_as(check.engine, held))
