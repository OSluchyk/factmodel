"""The detail of an item whose query fails names its cause: a code, and for the codes of the
table in ``spec/VOCABULARY.md``, section 9, an explanation in fixed words. The text of the
engine, and with it a value of a table or a part of the address, reaches neither the detail nor
the report. The queries run on SQLite, DuckDB and, where ``FACT_PG_DSN`` is set, on PostgreSQL;
the forms no engine gives are errors made here."""

import json
import re
import shutil
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb
import psycopg
import pytest
from sqlalchemy import make_url
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.equivalence import causes, harness
from factmodel.model.loader import load_model
from tests.engines import DUCKDB, ENGINES, PG_DSN, POSTGRES, SQLITE, empty_database

REPO = Path(__file__).resolve().parents[2]
CASE = REPO / "tests" / "fixtures" / "hard-cases" / "layer-minimal"
LAYER = "employment"
ECHO = 'def compile(request, layer):\n    return request["sql"]\n'
SECRETS = ("secret-7", "pwhidden", "userhidden", "host.invalid", "nosuchdir")

OK = "SELECT cause_t.k FROM cause_t"
NO_FUNCTION = "SELECT nosuchfn(cause_t.a) FROM cause_t"
NO_TABLE = "SELECT x.k FROM nosuchtable AS x"
NO_COLUMN = "SELECT cause_t.nosuchcol FROM cause_t"
# item: the SQL the consumer gives, the reference
ITEMS = {
    "round-real": ("SELECT ROUND(cause_t.f, 1) FROM cause_t",) * 2,
    "no-function": (NO_FUNCTION, OK),
    "no-table": (NO_TABLE, OK),
    "no-column": (NO_COLUMN, OK),
    "ambiguous": ("SELECT k FROM cause_t AS x JOIN cause_t AS y ON x.k = y.k", OK),
    "bad-value": ("SELECT CAST(cause_t.t AS INTEGER) FROM cause_t", OK),
    "zero": ("SELECT 1 / cause_t.a FROM cause_t", OK),
    "compare": ("SELECT cause_t.a FROM cause_t WHERE cause_t.t = 5", OK),
    "not-grouped": ("SELECT cause_t.k, SUM(cause_t.a) FROM cause_t", OK),
    "out-of-range": ("SELECT CAST(cause_t.a + 99999999999 AS SMALLINT) FROM cause_t", OK),
    "two-rows": ("SELECT (SELECT i.t FROM cause_t AS i) FROM cause_t", OK),
    "syntax": ("SELECT cause_t.k FROM cause_t LIMIT 1 BY k", OK),
    "order": ("SELECT cause_t.k FROM cause_t ORDER BY 5", OK),
    "reference": (OK, NO_FUNCTION),
    "both": (NO_TABLE, NO_COLUMN),
    "count": (NO_FUNCTION, OK),
    "passes": (OK, OK),
    "differs": ("SELECT cause_t.a FROM cause_t", OK),
    "no-sql": ("", OK),
    "no-parse": ("SELECT FROM WHERE (", OK),
}
NO_QUERY = {"no-sql": "the consumer gave no SQL", "no-parse": "SQL does not parse"}
ANSWERED = {"passes": "2 vs 2 rows", "differs": "2 vs 2 rows"}

F = "no function or operator of this name takes arguments of these types"
T, C = "no table or view of this name", "no column of this name"
A = "a column name that more than one table of the query has"
S = "SQL that the engine does not accept as written"
CATALOG = "CatalogException (no table, view, function, type or schema of this name)"
BINDER = (
    "BinderException (the engine read the SQL and cannot resolve a part of it: a name, a type, "
    "a grouping or a position)"
)
CONVERSION = "ConversionException (a value that cannot be converted to the type asked for)"
LITE_FUNCTION = "SQLITE_ERROR (no function of this name)"
# an item that stands in neither of the two gives rows on that engine
CAUSES = {
    POSTGRES: {
        "round-real": f"SQLSTATE 42883 ({F})",
        "no-function": f"SQLSTATE 42883 ({F})",
        "no-table": f"SQLSTATE 42P01 ({T})",
        "no-column": f"SQLSTATE 42703 ({C})",
        "ambiguous": f"SQLSTATE 42702 ({A})",
        "bad-value": "SQLSTATE 22P02 (a value that cannot be read as the type asked for)",
        "zero": "SQLSTATE 22012 (a division by zero)",
        "compare": f"SQLSTATE 42883 ({F})",
        "not-grouped": "SQLSTATE 42803 (a column that is neither grouped nor aggregated, or an "
        "aggregate where none is allowed)",
        "out-of-range": "SQLSTATE 22003 (a number out of the range of its type)",
        "two-rows": "SQLSTATE 21000 (a subquery gave more than one row where one value is asked "
        "for)",
        "syntax": f"SQLSTATE 42601 ({S})",
        "order": "SQLSTATE 42P10",
        "reference": f"SQLSTATE 42883 ({F})",
        "both": f"SQLSTATE 42P01 ({T})",
        "count": f"SQLSTATE 42883 ({F})",
    },
    SQLITE: {
        "no-function": LITE_FUNCTION,
        "no-table": f"SQLITE_ERROR ({T})",
        "no-column": f"SQLITE_ERROR ({C})",
        "ambiguous": f"SQLITE_ERROR ({A})",
        "syntax": f"SQLITE_ERROR ({S})",
        "order": "SQLITE_ERROR",
        "reference": LITE_FUNCTION,
        "both": f"SQLITE_ERROR ({T})",
        "count": LITE_FUNCTION,
    },
    DUCKDB: {
        "no-function": CATALOG,
        "no-table": CATALOG,
        "no-column": BINDER,
        "ambiguous": BINDER,
        "bad-value": CONVERSION,
        "compare": CONVERSION,
        "not-grouped": BINDER,
        "out-of-range": CONVERSION,
        "two-rows": "InvalidInputException",
        "syntax": f"ParserException ({S})",
        "order": BINDER,
        "reference": CATALOG,
        "both": CATALOG,
        "count": CATALOG,
    },
}
AWAY = {
    POSTGRES: (
        "postgresql+psycopg://userhidden:pwhidden@host.invalid:1/db?connect_timeout=3",
        "OperationalError",
    ),
    SQLITE: (
        "sqlite:////nosuchdir/pwhidden/s.db",
        "SQLITE_CANTOPEN (a database file that could not be opened)",
    ),
    DUCKDB: (
        "duckdb:////nosuchdir/pwhidden/d.duckdb",
        "IOException (a file that the engine could not open or read)",
    ),
    "no driver": (
        "nosuchengine://userhidden:pwhidden@host.invalid/x",
        "NoSuchModuleError (an engine that no installed driver serves)",
    ),
}


def _model(tmp_path: Path, engine: str, items: dict[str, tuple[str, str]] = ITEMS) -> Path:
    """The toy model with a consumer that gives the SQL of the request as it is."""
    root = tmp_path / "model"
    shutil.copytree(CASE, root, ignore=shutil.ignore_patterns("expected"))
    source = root / "sources" / "stats-db.yaml"
    text = source.read_text(encoding="utf-8").replace("engine: postgres", f"engine: {engine}")
    source.write_text(text + "adapter: sql\ndsn_env: FACT_TEST_CAUSE_DSN\n", encoding="utf-8")
    echo = root / "consumers" / "echo" / "compile.py"
    echo.parent.mkdir(parents=True)
    echo.write_text(ECHO, encoding="utf-8")
    consumer = root / "semantic" / LAYER / "consumer.yaml"
    drop = ("interface", "corpus", "  location", "threshold")
    kept = [
        line
        for line in consumer.read_text(encoding="utf-8").splitlines()
        if not line.startswith(drop)
    ]
    kept += ["interface: consumers/echo/compile.py:compile", "corpus:", "  location: corpus"]
    consumer.write_text("\n".join(kept) + "\n", encoding="utf-8")
    corpus = root / "semantic" / LAYER / "corpus"
    shutil.rmtree(corpus, ignore_errors=True)
    corpus.mkdir()
    for name, (sql, reference) in items.items():
        mode = "same_count" if name == "count" else "same_rows"
        doc = {"id": name, "request": {"sql": sql}, "reference": reference, "mode": mode}
        (corpus / f"{name}.yaml").write_text(json.dumps(doc), encoding="utf-8")
    return root


def _run(root: Path, url: str, engine: str) -> harness.RunResult:
    how = {"url": url, "source": "stats-db", "dialect": engine, "ran_on": "2026-12-31"}
    return harness.run(root, load_model(root), LAYER, **how)


def _fill(connection: Any) -> None:
    connection.execute("CREATE TABLE cause_t (k INTEGER, a INTEGER, f REAL, t VARCHAR(20))")
    connection.execute("INSERT INTO cause_t VALUES (1, 1, 2.25, 'secret-7'), (2, 0, 1.75, '12')")
    connection.commit()
    connection.close()


@pytest.fixture
def database(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Any:
    """An engine and the address of a database on it with the table ``cause_t``."""
    engine: str = request.param
    if engine == POSTGRES and PG_DSN is None:
        pytest.skip("FACT_PG_DSN is not set")
    monkeypatch.chdir(tmp_path)
    url, _ = empty_database(engine, tmp_path)
    schema = f"cause_{uuid4().hex}"  # so no table of the database is replaced
    if engine == SQLITE:
        _fill(sqlite3.connect(tmp_path / f"empty.{engine}"))
    elif engine == DUCKDB:
        _fill(duckdb.connect(str(tmp_path / f"empty.{engine}")))
    else:
        assert PG_DSN is not None
        connection = psycopg.connect(PG_DSN)
        connection.execute(f"CREATE SCHEMA {schema}")
        connection.execute(f"SET search_path TO {schema}")
        _fill(connection)
        address = make_url(url)
        options = f"{address.query.get('options', '')} -csearch_path={schema}".strip()
        address = address.update_query_dict({"options": options})
        url = address.render_as_string(hide_password=False)
    yield engine, url
    if engine == POSTGRES:
        assert PG_DSN is not None
        with psycopg.connect(PG_DSN) as connection:
            connection.execute(f"DROP SCHEMA {schema} CASCADE")


def _side(name: str) -> str:
    return "reference" if name == "reference" else "consumer"


def _holds_no_secret(result: harness.RunResult) -> None:
    text = harness.report(result)
    for item in result.items:
        assert f"| {item.id} | {item.mode} | {item.outcome} | {item.detail} |" in text
        assert not [s for s in SECRETS if s in item.detail]
    assert not [s for s in SECRETS if s in text]


@pytest.mark.parametrize("database", ENGINES, indirect=True)
def test_each_failed_query_names_its_cause(
    database: tuple[str, str], tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    engine, url = database
    result = _run(_model(tmp_path, engine), url, engine)
    found = {i.id: i for i in result.items}
    for name, why in CAUSES[engine].items():
        assert found[name].detail == f"{_side(name)} query failed: {why}"
        assert found[name].outcome == "error"
    for name in ITEMS.keys() - CAUSES[engine].keys():
        assert "query failed" not in found[name].detail
    for name, detail in (NO_QUERY | ANSWERED).items():
        assert found[name].detail == detail
    assert (found["passes"].outcome, found["differs"].outcome) == ("pass", "fail")
    _holds_no_secret(result)
    assert capfd.readouterr() == ("", "")


@pytest.mark.parametrize("engine", list(AWAY))
def test_an_address_that_does_not_answer_is_named_by_its_code(
    engine: str, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    url, why = AWAY[engine]
    dialect = SQLITE if engine == "no driver" else engine
    result = _run(_model(tmp_path, dialect), url, dialect)
    for item in result.items:
        wanted = NO_QUERY.get(item.id, f"consumer query failed: {why}")
        assert (item.outcome, item.detail) == ("error", wanted)
    _holds_no_secret(result)
    assert capfd.readouterr() == ("", "")


@pytest.mark.parametrize("engine", ENGINES)
def test_the_command_writes_the_cause_to_the_report(
    engine: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url, why = AWAY[engine]
    root = _model(tmp_path, engine)
    monkeypatch.setenv("FACT_TEST_CAUSE_DSN", url)
    done = CliRunner().invoke(app, ["equivalence", "run", "--layer", LAYER, "--root", str(root)])
    written = (root / "generated" / f"equivalence-{LAYER}.md").read_text(encoding="utf-8")
    assert f"| no-table | same_rows | error | consumer query failed: {why} |" in written
    assert not [s for s in SECRETS if s in written + done.output]


# --- errors made here -------------------------------------------------------------------------


class Made354(Exception):
    """An error with the attributes that a test gives it."""

    def __init__(self, text: str = "secret-7 is no number", **attributes: Any) -> None:
        super().__init__(text)
        for name, value in attributes.items():
            setattr(self, name, value)


class StateRaises(Made354):
    @property
    def sqlstate(self) -> str:
        raise RuntimeError("secret-7")


def _unreadable(name: str, base: type = Made354, **others: Any) -> BaseException:
    """An error with an attribute that is declared and reads one that is not there."""

    def read(self: Any) -> Any:
        return self.diag.value

    error: BaseException = type(base.__name__, (base,), {name: property(read)})(**others)
    return error


class Fallback(Made354):
    """An error that is asked for each attribute it does not hold, and has none."""

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(name)


class Computes(Made354):
    """An error that works an attribute out when it is asked for, and fails at it."""

    def __getattr__(self, name: str) -> Any:
        if name == "sqlstate":
            return object.__getattribute__(self, "diag").sqlstate
        raise AttributeError(name)


class Hides(Made354):
    """An error that has None for each attribute that it cannot give."""

    def __getattr__(self, name: str) -> Any:
        return None


class Wraps(Made354):
    """An error that gives the attributes of the one inside it."""

    def __getattr__(self, name: str) -> Any:
        return getattr(self.__dict__["inside"], name)


class Names(Made354):
    """An error that names the attribute it does not have, and not itself."""

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(f"no {name}", name=name)


class Late(Made354):
    """An error that fills its attribute when it is first asked for it."""

    __slots__ = ("sqlstate",)

    def __getattr__(self, name: str) -> Any:
        if name != "sqlstate":
            raise AttributeError(name)
        self.sqlstate = "22012"
        return self.sqlstate


class Once(Made354):
    """An error that gives its attribute one time."""

    @property
    def sqlstate(self) -> Any:
        return self.states.pop()


class Refuses(Made354):
    """An error that has the attribute and does not give it."""

    sqlstate = None

    def __getattribute__(self, name: str) -> Any:
        if name == "sqlstate":
            raise AttributeError(name)
        return super().__getattribute__(name)


class Slot(Made354):
    __slots__ = ("sqlstate",)


class Exits(Made354):
    @property
    def sqlstate(self) -> str:
        raise SystemExit(3)


class TextRaises(Made354):
    def __str__(self) -> str:
        raise UnicodeError("secret-7")


class Outer:
    class Inner(Made354):
        pass


def _named(name: str) -> BaseException:
    """An error whose class has this name."""
    error: BaseException = type(name, (Made354,), {})()
    return error


Detail = Callable[[BaseException], str]


@pytest.fixture
def detail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Detail:
    """The detail of an item whose queries end in the error given. The item after it is asked
    too: the run goes on."""
    root = _model(tmp_path, SQLITE, {"first": (OK, OK), "second": (OK, OK)})

    def of(error: BaseException) -> str:
        def engine_of(url: str) -> Any:
            raise error

        monkeypatch.setattr(harness, "engine_of", engine_of)
        result = _run(root, "sqlite://", SQLITE)
        error.__traceback__ = None  # it keeps the frames of the run until the session ends
        first, second = result.items
        assert (first.outcome, second.outcome) == ("error", "error")
        assert first.detail == second.detail and "secret" not in harness.report(result)
        return first.detail

    return of


@pytest.mark.parametrize(
    ("error", "code"),
    [
        *(
            (Made354(sqlstate=state), "Made354")
            for state in ("secret-7", "ab123", "123456", 42883, None, "42883\n", "")
        ),
        (Made354(sqlstate="\uff14\uff12\uff18\uff18\uff13"), "Made354"),  # full-width digits
        (Made354(sqlstate="P0001"), "SQLSTATE P0001"),
        (
            Made354("no such table: x", sqlstate="ab123", sqlite_errorname="SQLITE_ERROR"),
            f"SQLITE_ERROR ({T})",
        ),
        (Made354(sqlite_errorname="secret_7"), "Made354"),
        (Made354(sqlite_errorname="SQLITE_ERROR\n"), "Made354"),
        (Made354(sqlite_errorname="SQLITE_BUSY"), "SQLITE_BUSY"),
        (Made354(sqlite_errorname="SQLITE_secret_7"), "Made354"),
        (Made354(sqlite_errorname="SQLITE_\u00c9"), "Made354"),
        # the text is read for SQLITE_ERROR only
        (TextRaises(sqlstate="22012"), "SQLSTATE 22012 (a division by zero)"),
        (_named("x|y secret-7"), "error"),
        (_named("S\u00fcd"), "error"),
        (_named("7x"), "error"),
        (Outer.Inner(), "Inner"),
        # an attribute that is not there is no failure, nor is one that a class declares as None
        (Fallback(), "Fallback"),
        (Fallback(sqlite_errorname="SQLITE_BUSY"), "SQLITE_BUSY"),
        (Computes(sqlstate="22012"), "SQLSTATE 22012 (a division by zero)"),
        (Hides(sqlite_errorname="SQLITE_BUSY"), "SQLITE_BUSY"),
        (Wraps(inside=Made354(sqlite_errorname="SQLITE_BUSY")), "SQLITE_BUSY"),
        (Wraps(inside=Made354()), "Wraps"),
        (Names(sqlite_errorname="SQLITE_BUSY"), "SQLITE_BUSY"),
        (Late(sqlite_errorname="SQLITE_BUSY"), "SQLSTATE 22012 (a division by zero)"),
        (Slot(sqlstate="22012"), "SQLSTATE 22012 (a division by zero)"),
        (type("Declared", (Made354,), {"sqlstate": None, "orig": None})(), "Declared"),
        # an attribute after the one that gives the code is not read
        (_unreadable("sqlite_errorname", sqlstate="22012"), "SQLSTATE 22012 (a division by zero)"),
        (Made354(orig=None), "Made354"),
        (Made354(orig="secret-7"), "Made354"),
        (Made354(orig=Made354(sqlstate="22012")), "SQLSTATE 22012 (a division by zero)"),
        # what the wrapped error is, not what wraps it
        (
            Made354("no such table: x", orig=Made354(sqlite_errorname="SQLITE_ERROR")),
            "SQLITE_ERROR",
        ),
        (Made354(sqlstate="22012", orig=Made354()), "Made354"),
    ],
    ids=lambda value: value if isinstance(value, str) else type(value).__name__,
)
def test_only_a_code_of_the_right_form_is_given(
    error: BaseException, code: str, detail: Detail
) -> None:
    assert detail(error) == f"consumer query failed: {code}"


@pytest.mark.parametrize(
    "error",
    [
        StateRaises(),
        TextRaises(sqlite_errorname="SQLITE_ERROR"),
        _unreadable("sqlstate"),
        _unreadable("sqlstate", sqlite_errorname="SQLITE_CANTOPEN"),
        _unreadable("sqlite_errorname", type("BinderException", (Made354,), {})),
        _unreadable("sqlite_errorname", sqlstate="ab123"),
        _unreadable("orig", sqlstate="22012"),
        Made354(orig=_unreadable("sqlstate"), sqlstate="22012"),
        _unreadable("sqlstate", Fallback),
        _unreadable("sqlstate", Hides, sqlite_errorname="SQLITE_CANTOPEN"),
        Computes(sqlite_errorname="SQLITE_CANTOPEN"),
        Refuses(sqlite_errorname="SQLITE_CANTOPEN"),
        Slot(sqlite_errorname="SQLITE_CANTOPEN"),
        Exits(),
    ],
    ids=[
        "state raises",
        "text raises",
        "state",
        "state beside a name of sqlite",
        "name of sqlite beside a class of the table",
        "name of sqlite after a state of another form",
        "orig beside a state",
        "state of orig",
        "state of a class with a fallback",
        "state that a fallback hides",
        "state that is worked out",
        "state that is refused",
        "state with no value",
        "state that exits",
    ],
)
def test_an_error_that_cannot_be_read_leaves_the_detail_without_a_cause(
    error: BaseException, detail: Detail
) -> None:
    assert detail(error) == "consumer query failed"


def test_an_attribute_that_gives_a_value_is_read_once() -> None:
    assert causes.cause(Once(states=["22012"])) == "SQLSTATE 22012 (a division by zero)"


def test_an_interrupt_of_the_person_is_let_through() -> None:
    class Interrupted(Made354):
        @property
        def sqlstate(self) -> str:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        causes.cause(Interrupted())


# --- the table of the specification -----------------------------------------------------------


def _table() -> list[tuple[str, str]]:
    text = (REPO / "spec" / "VOCABULARY.md").read_text(encoding="utf-8")
    section = text.split("**The cause of a query that failed.**")[1].split("\n**")[0]
    rows = re.findall(r"^\| (`.*?) \| (.*) \|$", section, re.MULTILINE)
    return [(code, why) for code, why in rows]


def _made(cell: str) -> tuple[str, BaseException]:
    """The code of a row of the table, and an error that has it."""
    code, *texts = re.findall(r"`([^`]*)`", cell)
    if code.startswith("SQLSTATE "):
        return code, Made354(sqlstate=code.removeprefix("SQLSTATE "))
    if code.startswith("SQLITE_"):
        start, end = [*texts, "", ""][:2]
        return code, Made354(f"{start}secret-7{end}", sqlite_errorname=code)
    return code, _named(code)


def test_the_table_of_the_specification_is_the_whole_table_of_the_harness() -> None:
    rows = _table()
    assert len(rows) == 23 and len({cell for cell, _ in rows}) == 23
    codes = {_made(cell)[0] for cell, _ in rows}
    assert codes == {*causes.EXPLANATIONS, causes.SQLITE_ERROR}
    assert sum(cell.startswith("`SQLITE_ERROR`") for cell, _ in rows) == (
        len(causes.SQLITE_TEXTS) + 1
    )


@pytest.mark.parametrize(("cell", "why"), _table())
def test_each_row_of_the_specification_is_what_the_harness_prints(
    cell: str, why: str, detail: Detail
) -> None:
    code, error = _made(cell)
    wanted = code if why == "none" else f"{code} ({why})"
    assert detail(error) == f"consumer query failed: {wanted}"


@pytest.mark.parametrize(
    "text", ["near secret-7", "secret-7: syntax error", "x no such table: y", "No such table: x"]
)
def test_a_text_of_sqlite_outside_the_patterns_has_no_explanation(
    text: str, detail: Detail
) -> None:
    error = Made354(text, sqlite_errorname="SQLITE_ERROR")
    assert detail(error) == "consumer query failed: SQLITE_ERROR"
