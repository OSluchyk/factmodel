"""A run of ``fact propose`` in which some queries failed writes its draft, names each failed
query and returns 1 (D-078). A run without a failed query returns 0, whatever it replaces.
"""

import errno
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from factmodel.adapters import sql as sql_adapter
from factmodel.io.yaml_strict import load
from tests.propose.test_propose import _model, _propose, app, runner

COMMANDS = ["keys", "joins"]
WROTE = ": wrote drafts/shop/{}.yaml; the failed queries gave no result"


def _path(root: Path, command: str) -> Path:
    return root / "drafts" / "shop" / f"{command}.yaml"


def _doc(root: Path, command: str) -> dict[str, Any]:
    found: dict[str, Any] = load(_path(root, command)).data
    return found


def _sql(tmp_path: Path, script: str) -> None:
    with sqlite3.connect(tmp_path / "shop.db") as conn:
        conn.executescript(script)


def _fail_after(monkeypatch: Any, answered: int) -> None:
    """Let every query after the first ``answered`` ones fail."""
    measure = sql_adapter.measure
    sent = 0

    def run(url: str, queries: list[tuple[str, str]]) -> list[dict[str, Any]]:
        nonlocal sent
        sent += 1
        if sent > answered:
            return [{"probe": queries[0][0], "error": "connection lost"}]
        return measure(url, queries)

    monkeypatch.setattr(sql_adapter, "measure", run)


def _written(root: Path, command: str, done: Any, *failed: str) -> None:
    assert done.exit_code == 1
    assert f"wrote drafts/shop/{command}.yaml" in done.stdout.splitlines()[0]
    first, *named = done.stderr.splitlines()
    assert f"{len(failed)} failed{WROTE.format(command)}" in first
    assert named == [f"  failed {query_id}" for query_id in failed]
    skipped = _doc(root, command)["skipped"]
    assert [s for s in skipped if s.startswith("query failed")] == [
        f"query failed: {query_id}" for query_id in failed
    ]


@pytest.mark.parametrize("command", COMMANDS)
def test_each_failed_query_is_named_and_the_run_returns_1(
    tmp_path: Path, monkeypatch: Any, command: str
) -> None:
    root = _model(tmp_path, monkeypatch)
    _sql(tmp_path, "DROP TABLE nation")
    _written(root, command, _propose(root, command), "stats-nation")
    again = _propose(root, command)
    assert again.exit_code == 1
    first, *named = again.stderr.splitlines()
    unchanged = f"unchanged drafts/shop/{command}.yaml, an earlier run wrote the same results"
    assert unchanged in first and named == ["  failed stats-nation"]


def test_the_failed_queries_of_a_named_key_are_named(tmp_path: Path, monkeypatch: Any) -> None:
    root = _model(tmp_path, monkeypatch)
    keys = ("--key", "region:r_name", "--key", "orphan:o_nationkey")
    assert _propose(root, "keys", *keys).exit_code == 0
    _sql(tmp_path, "DROP TABLE orphan")
    failed = ("stats-orphan", "rows-orphan", "named-orphan-o_nationkey")
    _written(root, "keys", _propose(root, "keys", *keys), *failed)


@pytest.mark.parametrize("command", COMMANDS)
def test_a_connection_lost_in_the_middle_is_no_success(
    tmp_path: Path, monkeypatch: Any, command: str
) -> None:
    root = _model(tmp_path, monkeypatch)
    _fail_after(monkeypatch, 3)
    done = _propose(root, command)
    failed = [line for line in done.stderr.splitlines() if line.startswith("  failed ")]
    assert failed and done.exit_code == 1
    _written(root, command, done, *(line.removeprefix("  failed ") for line in failed))


def test_the_failed_queries_are_named_before_the_report(tmp_path: Path, monkeypatch: Any) -> None:
    root = _model(tmp_path, monkeypatch)
    _sql(tmp_path, "DROP TABLE nation")
    done = _propose(root, "keys", "--key", "region:r_name")
    assert done.output.index("  failed stats-nation\n") < done.output.index("5 tables, ")


@pytest.mark.parametrize("wrong", ["region:nosuch", "nosuch:r_name"])
def test_a_wrong_key_is_refused_before_a_query_can_fail(
    tmp_path: Path, monkeypatch: Any, wrong: str
) -> None:
    root = _model(tmp_path, monkeypatch)

    def run(url: str, queries: list[tuple[str, str]]) -> list[dict[str, Any]]:
        raise AssertionError("a query ran")

    monkeypatch.setattr(sql_adapter, "measure", run)
    done = _propose(root, "keys", "--key", "region:r_name", "--key", wrong)
    assert done.exit_code == 2 and "nosuch" in done.stderr
    assert not _path(root, "keys").exists()


# --- the earlier draft does not read ------------------------------------------------------------


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize(
    "held",
    [
        b"candidates: [\n",
        b"- nation\n",
        b"nation\n",
        b"",
        b"\xff",
    ],
    ids=[
        "not YAML",
        "a list",
        "a text",
        "empty",
        "not UTF-8",
    ],
)
def test_a_draft_that_does_not_read_is_replaced(
    tmp_path: Path, monkeypatch: Any, command: str, held: bytes
) -> None:
    root = _model(tmp_path, monkeypatch)
    _path(root, command).parent.mkdir(parents=True)
    _path(root, command).write_bytes(held)
    _sql(tmp_path, "DROP TABLE nation")
    _written(root, command, _propose(root, command), "stats-nation")


def test_another_command_does_not_replace_a_file_that_is_not_utf_8(
    tmp_path: Path, monkeypatch: Any
) -> None:
    root = _model(tmp_path, monkeypatch)
    draft = ["draft", "--root", str(root), "--source", "shop"]
    assert runner.invoke(app, draft).exit_code == 0
    path = root / "drafts" / "shop" / "entities" / "nation.yaml"
    path.write_bytes(b"\xff")
    assert runner.invoke(app, draft).exit_code == 1
    assert path.read_bytes() == b"\xff"


# --- the draft cannot be read or written -------------------------------------------------------


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("dropped", [True, False])
def test_a_write_that_fails_says_so_and_names_the_failed_queries(
    tmp_path: Path, monkeypatch: Any, command: str, dropped: bool
) -> None:
    root = _model(tmp_path, monkeypatch)
    path = _path(root, command)
    if dropped:
        _sql(tmp_path, "DROP TABLE nation")
    write = Path.write_text

    def full(self: Path, *args: Any, **kwargs: Any) -> int:
        if self == path:
            raise OSError(errno.ENOSPC, "No space left on device")
        return write(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", full)
        done = _propose(root, command)
    assert isinstance(done.exception, SystemExit) and done.exit_code == 1 and done.stdout == ""
    first, *named = done.stderr.splitlines()
    assert first.endswith(
        f": drafts/shop/{command}.yaml cannot be written (No space left on device), "
        "a file there may be cut short"
    )
    assert named == (["  failed stats-nation"] if dropped else [])


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("there", ["a folder", "a file for the folder", "a link to itself"])
def test_a_path_that_holds_no_draft_file_ends_the_run_with_the_failed_queries(
    tmp_path: Path, monkeypatch: Any, command: str, there: str
) -> None:
    root = _model(tmp_path, monkeypatch)
    path = _path(root, command)
    if there == "a folder":
        path.mkdir(parents=True)
    elif there == "a file for the folder":
        path.parent.parent.mkdir(exist_ok=True)
        path.parent.write_text("", encoding="utf-8")
    else:
        path.parent.mkdir(parents=True)
        path.symlink_to(path)
    _sql(tmp_path, "DROP TABLE nation")
    done = _propose(root, command)
    assert isinstance(done.exception, SystemExit) and done.exit_code == 1
    first, *named = done.stderr.splitlines()
    assert f"drafts/shop/{command}.yaml cannot be written (" in first
    assert named == ["  failed stats-nation"]


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("dropped", [True, False])
def test_a_draft_that_cannot_be_read_stays_and_the_failed_queries_are_named(
    tmp_path: Path, monkeypatch: Any, command: str, dropped: bool
) -> None:
    root = _model(tmp_path, monkeypatch)
    assert _propose(root, command).exit_code == 0
    path = _path(root, command)
    before = path.read_bytes()
    if dropped:
        _sql(tmp_path, "DROP TABLE nation")
    read = Path.read_text

    def broken(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == path:
            raise OSError(errno.EIO, "Input/output error")
        return read(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", broken)
        done = _propose(root, command)
    assert isinstance(done.exception, SystemExit) and done.exit_code == 1 and done.stdout == ""
    first, *named = done.stderr.splitlines()
    assert first.endswith(
        f": drafts/shop/{command}.yaml cannot be read (Input/output error), so it is not replaced"
    )
    assert named == (["  failed stats-nation"] if dropped else [])
    assert path.read_bytes() == before


# --- a run without a failed query ---------------------------------------------------------------


def test_a_shorter_list_without_a_failed_query_replaces_the_draft(
    tmp_path: Path, monkeypatch: Any
) -> None:
    root = _model(tmp_path, monkeypatch)
    keys = ("--key", "region:r_name", "--key", "nation:n_name")
    assert _propose(root, "keys", *keys).exit_code == 0
    assert _propose(root, "joins").exit_code == 0
    whole = len(_doc(root, "joins")["candidates"])
    done = _propose(root, "keys", *keys[:2])
    assert done.exit_code == 0 and done.stderr == ""
    assert len(_doc(root, "keys")["named"]) == 1
    # a table that is gone: with a new snapshot the command asks nothing of it
    _sql(tmp_path, "DROP TABLE nation")
    args = ["snapshot", "--root", str(root), "--source", "shop", "--date", "2026-11-03"]
    assert runner.invoke(app, args).exit_code == 0
    done = _propose(root, "joins")
    assert done.exit_code == 0 and done.stderr == ""
    assert len(_doc(root, "joins")["candidates"]) < whole
