"""A run of ``fact propose`` in which every query failed writes no draft and is not a success.

``fact propose joins`` and ``fact propose keys`` wrote a draft without a candidate and returned
0 when no query of the run returned a result, for example when the database could not be
opened. The draft of an earlier run was replaced, so its candidates were lost. Now the command
returns 1 and leaves ``drafts/`` as it was. A run in which some queries failed writes its draft
and returns 1 too (D-078).
"""

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from factmodel.io.yaml_strict import load
from tests.propose.test_propose import _model, _propose

VARIABLE = "FACT_DSN_SHOP"
COMMANDS = ["keys", "joins"]


def _drafts(root: Path) -> dict[str, bytes]:
    folder = root / "drafts"
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def _proposed(root: Path, command: str) -> list[Any]:
    doc = load(root / "drafts" / "shop" / f"{command}.yaml").data
    found: list[Any] = doc["objects"] if command == "keys" else doc["candidates"]
    return found


def _no_result(queries: int) -> str:
    noun = "query" if queries == 1 else "queries"
    return (
        f"{queries} {noun} run, {queries} failed: no query returned a result, check that the "
        f"database {VARIABLE} names can be reached; no file written\n"
    )


def _cannot_be_opened(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv(VARIABLE, f"sqlite:///{tmp_path}/no-such-folder/x.db")


@pytest.mark.parametrize("command", COMMANDS)
def test_the_draft_is_kept_when_the_database_cannot_be_opened(
    tmp_path: Path, monkeypatch: Any, command: str
) -> None:
    root = _model(tmp_path, monkeypatch)
    assert _propose(root, command).exit_code == 0
    before = _drafts(root)
    assert f"drafts/shop/{command}.yaml" in before
    assert _proposed(root, command)
    _cannot_be_opened(tmp_path, monkeypatch)
    done = _propose(root, command)
    assert isinstance(done.exception, SystemExit) and done.exit_code == 1
    # one query for each of the five tables, and none after it
    assert done.stderr == _no_result(5)
    assert done.stdout == ""
    assert _drafts(root) == before


@pytest.mark.parametrize("command", COMMANDS)
def test_no_draft_is_made_where_there_was_none(
    tmp_path: Path, monkeypatch: Any, command: str
) -> None:
    root = _model(tmp_path, monkeypatch)
    before = _drafts(root)
    _cannot_be_opened(tmp_path, monkeypatch)
    assert _propose(root, command).exit_code == 1
    assert _drafts(root) == before


def test_the_line_does_not_print_the_connection_string(tmp_path: Path, monkeypatch: Any) -> None:
    root = _model(tmp_path, monkeypatch)
    _cannot_be_opened(tmp_path, monkeypatch)
    done = _propose(root, "joins")
    assert "no-such-folder" not in done.output and "sqlite:" not in done.output


@pytest.mark.parametrize("command", COMMANDS)
def test_a_database_without_the_tables_is_not_a_run(
    tmp_path: Path, monkeypatch: Any, command: str
) -> None:
    root = _model(tmp_path, monkeypatch)
    assert _propose(root, command).exit_code == 0
    before = _drafts(root)
    empty = tmp_path / "empty.db"
    sqlite3.connect(empty).close()
    monkeypatch.setenv(VARIABLE, f"sqlite:///{empty}")
    done = _propose(root, command)
    assert done.exit_code == 1
    assert done.stderr == _no_result(5)
    assert _drafts(root) == before


def test_a_named_key_that_cannot_be_measured_is_part_of_the_run(
    tmp_path: Path, monkeypatch: Any
) -> None:
    root = _model(tmp_path, monkeypatch)
    _cannot_be_opened(tmp_path, monkeypatch)
    done = _propose(root, "keys", "--key", "item:i_nationkey,i_seq")
    assert done.exit_code == 1
    # five tables and the two queries of the named key
    assert done.stderr == _no_result(7)
    assert not (root / "drafts" / "shop").exists()


@pytest.mark.parametrize("command", COMMANDS)
def test_a_run_in_which_some_queries_failed_writes_its_draft_and_counts_them(
    tmp_path: Path, monkeypatch: Any, command: str
) -> None:
    root = _model(tmp_path, monkeypatch)
    assert _propose(root, command).exit_code == 0
    whole = _proposed(root, command)
    with sqlite3.connect(tmp_path / "shop.db") as conn:
        conn.execute("DROP TABLE nation")
    done = _propose(root, command)
    assert done.exit_code == 1
    assert done.stderr.splitlines()[1:] == ["  failed stats-nation"]
    first = done.stdout.splitlines()[0]
    assert " queries, 1 failed, " in first and first.endswith(f"wrote drafts/shop/{command}.yaml")
    doc = load(root / "drafts" / "shop" / f"{command}.yaml").data
    assert "query failed: stats-nation" in doc["skipped"]
    assert 0 < len(_proposed(root, command)) < len(whole)


@pytest.mark.parametrize("command", COMMANDS)
def test_a_run_without_a_failure_names_none(tmp_path: Path, monkeypatch: Any, command: str) -> None:
    root = _model(tmp_path, monkeypatch)
    done = _propose(root, command)
    assert done.exit_code == 0
    assert "failed" not in done.stdout.splitlines()[0]


def test_a_run_that_needs_no_query_writes_its_draft(tmp_path: Path, monkeypatch: Any) -> None:
    """Every table declares its primary key, so ``fact propose keys`` asks the database
    nothing: no query failed, and the draft says why each table was skipped."""
    keyed = "CREATE TABLE region (r_regionkey INTEGER PRIMARY KEY, r_name TEXT NOT NULL);"
    monkeypatch.setattr("tests.propose.test_propose.DDL", keyed)
    monkeypatch.setattr("tests.propose.test_propose._rows", lambda conn: None)
    root = _model(tmp_path, monkeypatch)
    _cannot_be_opened(tmp_path, monkeypatch)
    done = _propose(root, "keys")
    assert done.exit_code == 0, done.output
    assert done.stdout.splitlines()[0].startswith("1 table, 0 key candidates, 0 queries, ")
    assert load(root / "drafts" / "shop" / "keys.yaml").data["skipped"] == [
        "region: declares a primary key"
    ]
