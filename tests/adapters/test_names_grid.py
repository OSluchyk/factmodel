"""Every word of the language as a name, judged by the engine: the grid.

One schema text per grid, with a slot for each name. Each slot in turn takes each word, and no
answer is written by hand: the right one is the answer for the plain names with that one name
changed. A text that reads otherwise is said when the reader stops with its own error or adds an
entry to a list. It is a finding when it says nothing and the engine accepts the text, and any
other error of the reader is one on every text. How many texts are said is not asserted: that
moves with sqlglot.

The words come from the code: every word the adapter compares a token with, read from its
source, and every word of the dialect's sqlglot tokenizer. A word added to the reader is tried
as a name without a change here.

With ``FACT_NAME_GRID=1`` the whole grid runs (about 42,000 texts on DuckDB and SQLite, and
22,000 more on PostgreSQL when ``FACT_PG_DSN`` is set). Without it the words that were read wrong
once run in every slot, on DuckDB and SQLite.

A table that the plain text lists under ``read_in_part`` already hides a loss in it: the entry is
there before the word is. So the texts for DuckDB and SQLite hold no such table, and a test says
so. The PostgreSQL text of other forms needs two of them (``LIKE`` and ``INHERITS``).

The grid is tested too: a reader made wrong must give a finding of each kind.
"""

import ast
import json
import os
import re
import sqlite3
import uuid
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import pytest
from sqlglot.dialects.dialect import Dialect

import factmodel.adapters.git as git
from factmodel.adapters.base import AdapterError
from tests.adapters.helpers import PG_DSN

WHOLE = os.environ.get("FACT_NAME_GRID") == "1"

# the words read wrong once, with the release that corrected each
CORRECTED = {
    "0.5.1": "add async concurrently deferrable describe event exists function if index initially "
    "key only package procedure task temp trigger type view",
    "0.5.2": "any default delete exec execute index lateral merge set update",
    "after 0.8.0": "current_catalog current_date current_time current_timestamp current_user "
    "localtime localtimestamp map session_user",
}

# --- the texts: a name in braces is a slot -------------------------------------------------

GRIDS = {
    "duckdb": (
        "duckdb",
        """
CREATE TABLE {T} ({C1} integer NOT NULL, {C2} varchar, {C3} integer, CONSTRAINT {K1} PRIMARY
  KEY ({C1}));
CREATE TABLE {U} ({D1} integer, {D2} integer, {D3} varchar, CONSTRAINT {K2} FOREIGN KEY ({D1})
  REFERENCES {T} ({C1}), CONSTRAINT {K3} UNIQUE ({D2}));
CREATE UNIQUE INDEX {I1} ON {T} ({C2});
CREATE INDEX {I2} ON {U} ({D3});
COMMENT ON TABLE {T} IS 'the t';
COMMENT ON COLUMN {U}.{D2} IS 'd two';
DROP INDEX IF EXISTS {I2};
CREATE OR REPLACE VIEW {V} AS SELECT {C1} AS {W1}, {C2} FROM {T};
CREATE VIEW {N} ({W3}, {W4}) AS SELECT {C1}, {C3} FROM {T};
CREATE TABLE {B} AS SELECT {C1}, {C2} AS {W2} FROM {T};
CREATE TABLE {Y} ({E1} integer, {E2} integer, {E3} integer);
ALTER TABLE {Y} DROP {E2};
ALTER TABLE {Y} RENAME {E3} TO {R1};
ALTER TABLE {Y} ADD {A1} integer;
ALTER TABLE {Y} ADD COLUMN {A2} integer;
ALTER TABLE {Y} RENAME TO {Z};
CREATE TABLE {Q} ({F1} integer NOT NULL, {F2} integer);
ALTER TABLE {Q} ADD PRIMARY KEY ({F1});
DROP VIEW IF EXISTS {X};
""",
    ),
    "sqlite": (
        "sqlite",
        """
CREATE TABLE {T} ({C1} integer NOT NULL, {C2} text, {C3} integer, CONSTRAINT {K1} PRIMARY KEY
  ({C1}));
CREATE TABLE {U} ({D1} integer, {D2} integer, {D3} text, CONSTRAINT {K2} FOREIGN KEY ({D1})
  REFERENCES {T} ({C1}) ON DELETE SET NULL, CONSTRAINT {K3} UNIQUE ({D2}));
CREATE UNIQUE INDEX IF NOT EXISTS {I1} ON {T} ({C2});
CREATE INDEX {I2} ON {U} ({D3});
DROP INDEX IF EXISTS {I2};
CREATE TABLE {Y} ({E1} integer, {E2} integer, {E3} integer);
ALTER TABLE {Y} DROP {E2};
ALTER TABLE {Y} RENAME {E3} TO {R1};
ALTER TABLE {Y} ADD {A1} integer;
ALTER TABLE {Y} ADD COLUMN {A2} integer;
ALTER TABLE {Y} RENAME TO {Z};
CREATE VIEW IF NOT EXISTS {V} AS SELECT {C1} AS {W1}, {C2} FROM {T};
CREATE VIEW {N} ({W3}, {W4}) AS SELECT {C1}, {C3} FROM {T};
CREATE TABLE {B} AS SELECT {C1}, {C2} AS {W2} FROM {T};
DROP VIEW IF EXISTS {X};
""",
    ),
    "duckdb_forms": (
        "duckdb",
        """
CREATE SCHEMA {S};
CREATE TABLE {S}.{T} ({C1} integer PRIMARY KEY, {C2} varchar NOT NULL UNIQUE, {C3} double
  DEFAULT 0, {C4} integer[], {C5} STRUCT(x integer, y varchar), CHECK ({C3} >= 0));
CREATE OR REPLACE TABLE {S}.{U} ({D1} integer NOT NULL REFERENCES {S}.{T} ({C1}), {D2} varchar,
  {D3} integer DEFAULT 0, PRIMARY KEY ({D1}, {D2}));
CREATE SEQUENCE {Q} START 1;
CREATE TYPE {E} AS ENUM ('a', 'b');
CREATE TABLE {P} ({F1} integer, {F2} {E});
CREATE INDEX {I1} ON {S}.{U} ({D2});
CREATE UNIQUE INDEX {I2} ON {P} ({F1});
CREATE TABLE {Y} ({G1} integer, {G2} varchar, {G3} date);
ALTER TABLE {Y} RENAME COLUMN {G2} TO {R1};
ALTER TABLE {Y} ALTER COLUMN {G1} SET DATA TYPE bigint;
ALTER TABLE {Y} ALTER {G3} SET DEFAULT current_date;
ALTER TABLE {Y} DROP COLUMN IF EXISTS {G3};
CREATE VIEW {V} AS SELECT a.{C1}, b.{D2} AS {W1}, a.{C2} FROM {S}.{T} a JOIN {S}.{U} b
  ON b.{D1} = a.{C1} WHERE a.{C3} > 0;
COMMENT ON VIEW {V} IS 'v';
CREATE MACRO {M}(x) AS x + 1;
DROP TABLE IF EXISTS {X} CASCADE;
CREATE TEMP TABLE {Z} ({H1} integer);
""",
    ),
    "sqlite_forms": (
        "sqlite",
        """
CREATE TABLE {T} ({C1} integer PRIMARY KEY AUTOINCREMENT, {C2} text NOT NULL UNIQUE, {C3} real
  DEFAULT 0, {C4} text COLLATE NOCASE, CHECK ({C3} >= 0));
CREATE TABLE IF NOT EXISTS {U} ({D1} integer NOT NULL REFERENCES {T} ({C1}) ON DELETE CASCADE,
  {D2} text, {D3} integer GENERATED ALWAYS AS ({D1} * 2) VIRTUAL, PRIMARY KEY ({D1}, {D2}))
  WITHOUT ROWID;
CREATE TABLE {S} ({E1} integer, {E2} text, {E3} blob) STRICT;
CREATE INDEX {I1} ON {U} ({D2}) WHERE {D2} IS NOT NULL;
CREATE UNIQUE INDEX {I2} ON {S} ({E1}, {E2});
ALTER TABLE {S} RENAME COLUMN {E2} TO {R1};
ALTER TABLE {S} ADD COLUMN {A1} text DEFAULT 'x';
CREATE VIEW {V} AS SELECT {T}.{C1}, {U}.{D2} AS {W1}, {T}.{C2} FROM {T} JOIN {U}
  ON {U}.{D1} = {T}.{C1} WHERE {T}.{C3} > 0;
CREATE TRIGGER {G} AFTER INSERT ON {T} BEGIN UPDATE {T} SET {C3} = 1 WHERE {C1} = NEW.{C1}; END;
CREATE TEMP TABLE {X} ({F1} integer);
DROP TABLE IF EXISTS {Y};
CREATE TABLE main.{Z} ({H1} integer, {H2} text, CONSTRAINT {K1} UNIQUE ({H1}),
  CONSTRAINT {K2} FOREIGN KEY ({H1}) REFERENCES {T});
""",
    ),
    "postgres_dump": (
        "postgres",
        """
CREATE TABLE {T} ({C1} int NOT NULL, {C2} text, {C3} int);
CREATE TABLE {U} ({D1} int, {D2} int, CONSTRAINT {K1} UNIQUE ({D2}));
ALTER TABLE ONLY {T} ADD CONSTRAINT {K2} PRIMARY KEY ({C1});
ALTER TABLE {U} ADD CONSTRAINT {K3} FOREIGN KEY ({D1}) REFERENCES {T} ({C1}) NOT VALID;
ALTER TABLE {U} ADD CONSTRAINT {K4} FOREIGN KEY ({D2}) REFERENCES {T}({C1});
CREATE UNIQUE INDEX {I1} ON {T} USING btree ({C2}, {C3} DESC);
CREATE UNIQUE INDEX {I2} ON {U} ({D1}) WHERE {D1} IS NOT NULL;
COMMENT ON COLUMN {T}.{C2} IS 'c';
COMMENT ON TABLE {U} IS 'u';
ALTER TABLE {U} DROP CONSTRAINT {K1};
CREATE VIEW {V} ({W1}, {W2}) AS SELECT {C1}, {C2} FROM {T};
""",
    ),
    "postgres_schema": (
        "postgres",
        """
CREATE TABLE {S}.{T} ({C1} integer NOT NULL, {C2} text, {C3} text, CONSTRAINT {K1} PRIMARY KEY
  ({C1}));
CREATE TABLE {S}.{U} ({D1} integer CONSTRAINT {K6} REFERENCES {S}.{T} ({C1}), {D2} integer,
  {D3} text, CONSTRAINT {K2} FOREIGN KEY ({D2}) REFERENCES {S}.{T}, CONSTRAINT {K7} UNIQUE
  ({D3}));
ALTER TABLE IF EXISTS ONLY {S}.{U} ADD CONSTRAINT {K3} UNIQUE ({D1}, {D2});
ALTER TABLE {S}.{T} ADD CONSTRAINT {K4} UNIQUE ({C2}), ADD CONSTRAINT {K5} FOREIGN KEY ({C3})
  REFERENCES {S}.{U} ({D3}) ON DELETE SET NULL NOT VALID;
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {I1} ON ONLY {S}.{T} ({C3} DESC NULLS LAST)
  INCLUDE ({C2});
CREATE INDEX {I2} ON {S}.{U} ({D3});
COMMENT ON TABLE {S}.{T} IS 'the t';
COMMENT ON COLUMN {S}.{U}.{D2} IS 'd two';
COMMENT ON CONSTRAINT {K1} ON {S}.{T} IS 'pk';
ALTER TABLE {S}.{U} VALIDATE CONSTRAINT {K2};
ALTER TABLE {S}.{T} DROP CONSTRAINT IF EXISTS {K4};
DROP INDEX IF EXISTS {S}.{I2};
ALTER TABLE {S}.{U} RENAME COLUMN {D3} TO {R1};
CREATE OR REPLACE VIEW {S}.{V} AS SELECT {C1} AS {W1}, {C2} FROM {S}.{T};
DROP VIEW IF EXISTS {S}.{X};
""",
    ),
    "postgres_forms": (
        "postgres",
        """
CREATE TABLE {T} ({C1} integer CONSTRAINT {K1} PRIMARY KEY, {C2} text DEFAULT 'x' NOT NULL,
  {C3} integer CONSTRAINT {K2} UNIQUE, {C4} integer CHECK ({C4} > 0));
CREATE TABLE {G} (LIKE {T} INCLUDING DEFAULTS);
CREATE TABLE {U} ({D1} integer CONSTRAINT {K3} REFERENCES {T} ON DELETE CASCADE DEFERRABLE
  INITIALLY DEFERRED);
CREATE TABLE {P} ({E1} integer NOT NULL, {E2} date NOT NULL) PARTITION BY RANGE ({E2});
CREATE TABLE {Q} PARTITION OF {P} FOR VALUES FROM ('2020-01-01') TO ('2021-01-01');
CREATE TABLE {H} ({F1} integer) INHERITS ({T});
CREATE TABLE {A} AS SELECT {C1}, {C2} AS {W1} FROM {T};
CREATE MATERIALIZED VIEW {M} AS SELECT {C1} FROM {T} WITH NO DATA;
CREATE UNIQUE INDEX {I1} ON {M} ({C1});
ALTER TABLE {U} RENAME CONSTRAINT {K3} TO {R1};
ALTER TABLE {T} ALTER COLUMN {C3} SET NOT NULL;
ALTER INDEX {I1} RENAME TO {R2};
ALTER TABLE {H} RENAME TO {Z};
COMMENT ON MATERIALIZED VIEW {M} IS 'm';
SELECT {C1} INTO {N} FROM {T};
DROP TABLE IF EXISTS {X} CASCADE;
ALTER TABLE {P} ADD CONSTRAINT {K4} PRIMARY KEY ({E1}, {E2});
ALTER TABLE ONLY {T} ADD CONSTRAINT {K5} UNIQUE ({C2}) DEFERRABLE, ALTER COLUMN {C2} DROP
  DEFAULT;
CREATE VIEW {V} ({W2}, {W3}) AS SELECT {C1}, {C3} FROM ONLY {T};
""",
    ),
}
# a word that the engine accepts in a slot and takes for syntax, not for the name
SYNTAX = {
    # CREATE UNIQUE INDEX CONCURRENTLY ON t: the index has a name PostgreSQL makes
    ("postgres_dump", "I1", "concurrently"),
}
# a type the text creates: a column of it has the type sqlglot knows by that name, a limit of
# docs/adapters/reading-ddl.md, so the types of the columns are not compared
TYPES = {("duckdb_forms", "E")}
SLOT = re.compile(r"\{([A-Z][0-9]?)\}")


def _slots(template: str) -> dict[str, str]:
    """The slots of a text in their order, each with its plain name."""
    found = dict.fromkeys(SLOT.findall(template))
    return {slot: slot.lower() * (2 if len(slot) == 1 else 1) for slot in found}


# --- the words ------------------------------------------------------------------------------


def _reader_words() -> set[str]:
    """Every word in capitals in the source of the adapter, docstrings left out."""
    out: set[str] = set()
    for path in sorted(Path(git.__file__).parent.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                out |= {node.value.lower()} if re.fullmatch("[A-Z][A-Z_]*", node.value) else set()
    return out


def _keywords(dialect: str) -> set[str]:
    words = Dialect.get_or_raise(dialect).tokenizer_class.KEYWORDS
    return {w.lower() for w in words if re.fullmatch("[A-Za-z_]+", w)}


def _words(dialect: str) -> list[str]:
    if WHOLE:
        return sorted(_reader_words() | _keywords(dialect))
    return sorted({word for words in CORRECTED.values() for word in words.split()})


def test_the_words_of_the_grid_come_from_the_code() -> None:
    reader = _reader_words()
    assert {"concurrently", "references", "validate", "nocheck", "supplemental"} <= reader
    for dialect in {dialect for dialect, _ in GRIDS.values()}:
        assert {"select", "table", "lateral", "any"} <= _keywords(dialect), dialect
    texts = {word for words in CORRECTED.values() for word in words.split()}
    slots = sum(len(_slots(text)) for dialect, text in GRIDS.values() if dialect != "postgres")
    assert len(texts) * slots <= 5000  # what the suite reads without the switch


# --- the engines ----------------------------------------------------------------------------


def _refusal(dialect: str, text: str, schema: str | None) -> str | None:
    """What the engine says against the text; None when it accepts it."""
    if dialect == "sqlite":
        lite = sqlite3.connect(":memory:")
        try:
            lite.executescript(text)
        except sqlite3.Error as error:
            return str(error)
        finally:
            lite.close()
        return None
    statements = [s for s in text.split(";\n") if s.strip()]
    if dialect == "duckdb":
        import duckdb

        duck = duckdb.connect()
        try:
            for statement in statements:
                duck.execute(statement)
        except duckdb.Error as error:
            return str(error)
        finally:
            duck.close()
        return None
    return _refused_by_postgres(statements, schema)


def _refused_by_postgres(statements: list[str], schema: str | None) -> str | None:
    """The same in a database of its own, dropped afterwards."""
    import psycopg

    assert PG_DSN is not None
    name = f"fact_grid_{uuid.uuid4().hex}"
    with psycopg.connect(PG_DSN, autocommit=True) as server:
        server.execute(f"CREATE DATABASE {name}")  # type: ignore[call-overload]
        try:
            with psycopg.connect(PG_DSN, dbname=name, autocommit=True) as conn:
                if schema is not None:
                    conn.execute(f'CREATE SCHEMA "{schema}"')  # type: ignore[call-overload]
                for statement in statements:
                    conn.execute(statement)  # type: ignore[call-overload]
        except psycopg.Error as error:
            return str(error)
        finally:
            server.execute(f"DROP DATABASE {name}")  # type: ignore[call-overload]
    return None


# --- the reading ----------------------------------------------------------------------------

MADE = re.compile("(primary_key|unique|foreign_key)_")


def _read(text: str, dialect: str) -> dict[str, Any] | None:
    """What the reader gives, as plain values; None when it stops with its own error."""
    unread: list[int] = []
    in_part: list[str] = []
    try:
        objects, _ = git.read_ddl(text, dialect, True, unread, None, None, in_part)
    except AdapterError:
        return None
    held = []
    for obj in objects:
        keys = [
            # a name the reader makes holds the names of the columns
            {**key, "name": "made" if MADE.match(key["name"]) else key["name"]}
            for key in obj.get("constraints", [])
        ]
        held.append({**obj, "constraints": keys})
    return {"objects": held, "unread": unread, "in_part": in_part}


def _renamed(value: Any, plain: str, word: str) -> Any:
    if isinstance(value, dict):
        return {k: _renamed(v, plain, word) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_renamed(v, plain, word) for v in value]
    if isinstance(value, str) and "." in value:  # an entry of read_in_part
        return ".".join(word if part == plain else part for part in value.split("."))
    return word if value == plain else value


def _sorted(value: Any) -> Any:
    """Any order of objects, keys and entries: some of it follows the names."""
    if isinstance(value, dict):
        return {
            k: sorted(map(_sorted, v), key=json.dumps)
            if k in ("objects", "constraints", "unread", "in_part")
            else _sorted(v)
            for k, v in value.items()
        }
    return [_sorted(v) for v in value] if isinstance(value, list | tuple) else value


def _untyped(value: Any) -> Any:
    """Without the type of any column and its class."""
    if isinstance(value, dict):
        return {k: _untyped(v) for k, v in value.items() if k not in ("type", "type_class")}
    return [_untyped(v) for v in value] if isinstance(value, list) else value


def _more(got: dict[str, Any], want: dict[str, Any]) -> bool:
    return any(set(got[k]) - set(want[k]) for k in ("unread", "in_part"))


def _text(template: str, **names: str) -> str:
    names = {**_slots(template), **names}
    return SLOT.sub(lambda m: names[m[1]], template.strip() + "\n")


def _findings(grid: str, words: Iterable[str]) -> list[str]:
    """Every word in every slot of a text: what is read wrong and not said."""
    dialect, template = GRIDS[grid]
    slots = _slots(template)
    assert _refusal(dialect, _text(template), slots.get("S")) is None
    plain = _read(_text(template), dialect)
    assert plain is not None
    assert next(o for o in plain["objects"] if o["name"] == "tt")["constraints"]
    silent = []
    for slot, name in slots.items():
        for word in words:
            case = f"{slot}={word}"
            named = _text(template, **{slot: word})
            try:
                got = _sorted(_read(named, dialect))
            except Exception as error:
                silent.append(f"{case}: {type(error).__name__}: {error}")
                continue
            want = _sorted(_renamed(plain, name, word))
            if (grid, slot) in TYPES and got is not None:
                got, want = _untyped(got), _untyped(want)
            if got is None or got == want or _more(got, want) or (grid, slot, word) in SYNTAX:
                continue
            if _refusal(dialect, named, word if slot == "S" else slots.get("S")) is None:
                silent.append(f"{case}: want {want}, got {got}")
    return silent


@pytest.mark.opt_in("FACT_NAME_GRID")
@pytest.mark.parametrize("grid", GRIDS)
def test_a_word_as_a_name_is_read_right_or_said(grid: str) -> None:
    dialect = GRIDS[grid][0]
    if dialect == "postgres" and not WHOLE:
        pytest.skip("needs FACT_NAME_GRID=1")
    if dialect == "postgres" and not PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    silent = _findings(grid, _words(dialect))
    assert not silent, "\n".join(silent)


# --- the grid itself ------------------------------------------------------------------------


@pytest.mark.parametrize("grid", [g for g, (d, _) in GRIDS.items() if d != "postgres"])
def test_no_table_of_a_plain_text_is_read_in_part(grid: str) -> None:
    dialect, template = GRIDS[grid]
    plain = _read(_text(template), dialect)
    assert plain is not None and plain["in_part"] == []


def _loses_a_column(objects: list[dict[str, Any]], args: tuple[Any, ...]) -> None:
    """A column named by the word is left out of its table, and nothing says so."""
    for obj in objects:
        obj["fields"] = [f for f in obj["fields"] if f["name"] != "zebra"]


def _says_it(objects: list[dict[str, Any]], args: tuple[Any, ...]) -> None:
    """The same, and the table is listed."""
    if any(f["name"] == "zebra" for o in objects for f in o["fields"]):
        _loses_a_column(objects, args)
        args[-1].append("tt")


def _fails(objects: list[dict[str, Any]], args: tuple[Any, ...]) -> None:
    """An error that is not the reader's own."""
    if any(f["name"] == "zebra" for o in objects for f in o["fields"]):
        raise TypeError("not the reader's own")


def _retypes(objects: list[dict[str, Any]], args: tuple[Any, ...]) -> None:
    """A column named by the word is held with another type."""
    for obj in objects:
        for item in obj["fields"]:
            if item["name"] == "zebra":
                item.update(type="blob", type_class="binary")


def _keeps_the_name(objects: list[dict[str, Any]], args: tuple[Any, ...]) -> None:
    """A table named by the word is held under another name."""
    for obj in objects:
        obj["name"] = "horse" if obj["name"] == "zebra" else obj["name"]


@pytest.mark.parametrize(
    ("wrong", "slots", "what"),
    [
        (_loses_a_column, "C1 C2 C3 D1 D2 D3 W1 W3 W4 E1 E2 E3", "want"),
        (_says_it, "", ""),
        (_fails, "C1 C2 C3 D1 D2 D3 W1 W3 W4 E1 E2 E3", "TypeError"),
        (_keeps_the_name, "T U Y V N", "want"),
        (_retypes, "C1 C2 C3 D1 D2 D3 W1 W3 W4 E1 E2 E3", "want"),
    ],
)
def test_the_grid_reports_a_reader_made_wrong(
    monkeypatch: pytest.MonkeyPatch, wrong: Callable[..., None], slots: str, what: str
) -> None:
    """Each slot the fault is in gives a finding, first and last alike, and no other does."""
    assert _findings("sqlite", ["zebra"]) == []
    real = git.read_ddl

    def read(text: str, *args: Any) -> Any:
        objects, lines = real(text, *args)
        wrong(objects, args)
        return objects, lines

    monkeypatch.setattr(git, "read_ddl", read)
    found = _findings("sqlite", ["zebra"])
    assert {line.split("=")[0] for line in found} == set(slots.split())
    assert all(line.split(": ")[1].startswith(what) for line in found)


def test_every_slot_of_a_text_is_tried(monkeypatch: pytest.MonkeyPatch) -> None:
    """A reader that fails on the word wherever it stands gives a finding in every slot, the
    last of the text too."""
    real = git.read_ddl

    def read(text: str, *args: Any) -> Any:
        if "zebra" in text:
            raise TypeError("not the reader's own")
        return real(text, *args)

    monkeypatch.setattr(git, "read_ddl", read)
    for grid in ("sqlite", "duckdb_forms"):
        found = {line.split("=")[0] for line in _findings(grid, ["zebra"])}
        assert found == set(_slots(GRIDS[grid][1])), grid


def test_a_text_the_engine_refuses_is_no_finding(monkeypatch: pytest.MonkeyPatch) -> None:
    real = git.read_ddl
    plain = _text(GRIDS["sqlite"][1])

    def read(text: str, *args: Any) -> Any:
        """The plain answer for every text."""
        return real(plain, *args)

    monkeypatch.setattr(git, "read_ddl", read)
    assert _findings("sqlite", ["table"]) == []
    slots = _slots(GRIDS["sqlite"][1])
    unseen = {"I2", "X", "A1", "A2", "R1", "Z", "B", "W2"}  # no object holds their names
    assert {line.split("=")[0] for line in _findings("sqlite", ["zebra"])} == set(slots) - unseen
