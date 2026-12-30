"""A run of ``fact propose`` in which some queries failed returns 1, and does not replace a
draft that holds a result the failed queries took away (D-078).

The loss is judged in every list of results of the draft. A run that loses none writes its
draft, and a run without a failed query replaces the draft whatever it held.
"""

import errno
import os
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from factmodel import propose
from factmodel.adapters import sql as sql_adapter
from factmodel.io.yaml_strict import load
from factmodel.probes import build
from tests.propose.test_propose import _model, _propose, app, runner

COMMANDS = ["keys", "joins"]
KEPT = "; the draft is kept, not written"
LEFT = "; what is there is kept, not written"
WROTE = ": wrote drafts/shop/{}.yaml; the failed queries gave no result"


def _path(root: Path, command: str) -> Path:
    return root / "drafts" / "shop" / f"{command}.yaml"


def _doc(root: Path, command: str) -> dict[str, Any]:
    found: dict[str, Any] = load(_path(root, command)).data
    return found


def _sql(tmp_path: Path, script: str) -> None:
    with sqlite3.connect(tmp_path / "shop.db") as conn:
        conn.executescript(script)


def _fail(monkeypatch: Any, refused: Callable[[int, str], bool]) -> None:
    """Let the queries that ``refused`` picks, by their number from 1 and their id, fail."""
    measure = sql_adapter.measure
    sent = 0

    def run(url: str, queries: list[tuple[str, str]]) -> list[dict[str, Any]]:
        nonlocal sent
        sent += 1
        if refused(sent, queries[0][0]):
            return [{"probe": queries[0][0], "error": "connection lost"}]
        return measure(url, queries)

    monkeypatch.setattr(sql_adapter, "measure", run)


def _kept(root: Path, command: str, before: bytes, done: Any, *failed: str) -> None:
    assert done.exit_code == 1 and done.stdout == ""
    first, *named = done.stderr.splitlines()
    assert f"drafts/shop/{command}.yaml holds " in first and first.endswith(KEPT)
    assert named == [f"  failed {query_id}" for query_id in failed]
    assert _path(root, command).read_bytes() == before


def _written(root: Path, command: str, done: Any, *failed: str) -> None:
    assert done.exit_code == 1
    assert f"wrote drafts/shop/{command}.yaml" in done.stdout.splitlines()[0]
    first, *named = done.stderr.splitlines()
    assert f"{len(failed)} failed{WROTE.format(command)}" in first and KEPT not in first
    assert named == [f"  failed {query_id}" for query_id in failed]
    skipped = _doc(root, command)["skipped"]
    assert [s for s in skipped if s.startswith("query failed")] == [
        f"query failed: {query_id}" for query_id in failed
    ]


# --- a result would be lost ---------------------------------------------------------------------

# 0 and 4 are in nation, from its first value to its last: a candidate, and in no other list
LINK = "CREATE TABLE link (l INTEGER NOT NULL); INSERT INTO link VALUES (0),(4),(4),(4),(4);"
# 1 and 9 are in dense only, at its low end: in low_in_target, and in no other list
FEW = """
CREATE TABLE "Few Rows" (f INTEGER NOT NULL);
INSERT INTO "Few Rows" VALUES (1),(9),(9),(9),(9);
CREATE TABLE dense (d INTEGER NOT NULL);
WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 100)
INSERT INTO dense SELECT i FROM n;
"""


def _naming(doc: dict[str, Any], table: str) -> set[str]:
    """The lists of a draft that name a table, by its slug."""
    lists = set(doc) - {"skipped", "records"}
    return {name for name in lists if isinstance(doc[name], list) and table in str(doc[name])}


@pytest.mark.parametrize(
    ("extra", "table", "name", "only_in"),
    [(LINK, "link", "link", "candidates"), (FEW, "Few Rows", "few_rows", "low_in_target")],
)
def test_a_result_in_one_list_of_the_joins_keeps_the_draft(
    tmp_path: Path, monkeypatch: Any, extra: str, table: str, name: str, only_in: str
) -> None:
    root = _model(tmp_path, monkeypatch, extra)
    assert _propose(root, "joins").exit_code == 0
    assert _naming(_doc(root, "joins"), name) == {only_in}
    before = _path(root, "joins").read_bytes()
    _sql(tmp_path, f'DROP TABLE "{table}"')
    done = _propose(root, "joins")
    _kept(root, "joins", before, done, f"stats-{name}")
    # a candidate has a record, an inclusion at the low end of a key has none
    held = "2 entries" if only_in == "candidates" else "1 entry"
    assert f" holds {held} of an earlier run " in done.stderr
    doc = _doc(root, "joins")
    records = {r["id"] for r in doc["records"]}
    assert {i for c in doc["candidates"] for i in c["evidence"]} <= records


def test_a_named_key_keeps_the_draft_where_no_key_was_proposed(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setattr(
        "tests.propose.test_propose.DDL",
        "CREATE TABLE a (a_id INTEGER PRIMARY KEY); CREATE TABLE b (b_id INTEGER PRIMARY KEY);",
    )
    monkeypatch.setattr("tests.propose.test_propose._rows", lambda conn: None)
    root = _model(tmp_path, monkeypatch, "INSERT INTO a VALUES (1); INSERT INTO b VALUES (1);")
    named = ("--key", "a:a_id", "--key", "b:b_id")
    assert _propose(root, "keys", *named).exit_code == 0
    doc = _doc(root, "keys")
    assert doc["objects"] == [] and len(doc["named"]) == len(doc["records"]) == 2
    before = _path(root, "keys").read_bytes()
    _sql(tmp_path, "DROP TABLE b")
    _kept(root, "keys", before, _propose(root, "keys", *named), "rows-b", "named-b-b_id")


@pytest.mark.parametrize("command", COMMANDS)
def test_a_connection_lost_in_the_middle_keeps_the_draft(
    tmp_path: Path, monkeypatch: Any, command: str
) -> None:
    root = _model(tmp_path, monkeypatch)
    assert _propose(root, command).exit_code == 0
    before = _path(root, command).read_bytes()
    _fail(monkeypatch, lambda sent, _: sent > 3)
    done = _propose(root, command)
    assert done.exit_code == 1 and done.stderr.splitlines()[0].endswith(KEPT)
    assert _path(root, command).read_bytes() == before


def test_an_inclusion_that_moves_to_the_candidates_is_lost_where_it_was(
    tmp_path: Path, monkeypatch: Any
) -> None:
    root = _model(tmp_path, monkeypatch, FEW)
    assert _propose(root, "joins").exit_code == 0
    before = _path(root, "joins").read_bytes()
    failed = "range-few_rows-f-dense-d"
    _fail(monkeypatch, lambda _, query_id: query_id == failed)
    _kept(root, "joins", before, _propose(root, "joins"), failed)


def test_a_record_the_run_would_not_write_again_keeps_the_draft(
    tmp_path: Path, monkeypatch: Any
) -> None:
    root = _model(tmp_path, monkeypatch)
    named = ("--key", "nation:n_name")
    assert _propose(root, "keys", *named).exit_code == 0
    path = _path(root, "keys")
    text = path.read_text(encoding="utf-8")
    record = "ev-propose-named-key-nation-n-name"
    assert text.count(record) == 2  # the record, and the entry that cites it
    path.write_text(text.replace(record, f"{record}-prior"), encoding="utf-8")
    before = path.read_bytes()
    failed = "named-nation-n_regionkey"
    _fail(monkeypatch, lambda _, query_id: query_id == failed)
    done = _propose(root, "keys", *named, "--key", "nation:n_regionkey")
    _kept(root, "keys", before, done, failed)


def test_a_join_of_one_of_two_tables_with_one_entity_id_is_lost(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setattr(
        "tests.propose.test_propose.DDL",
        "CREATE TABLE OrderLine (x INTEGER NOT NULL); CREATE TABLE order_line (x INTEGER NOT NULL);"
        "CREATE TABLE b (id INTEGER PRIMARY KEY);",
    )
    monkeypatch.setattr("tests.propose.test_propose._rows", lambda conn: None)
    rows = """
    INSERT INTO OrderLine VALUES (1),(3),(3),(3),(3);
    INSERT INTO order_line VALUES (1),(2),(3),(3),(3),(3),(3);
    INSERT INTO b VALUES (1),(2),(3);
    """
    root = _model(tmp_path, monkeypatch, rows)
    assert _propose(root, "joins").exit_code == 0
    joins = [c["join"] for c in _doc(root, "joins")["candidates"]]
    assert joins == ["order_line.x = b.id"] * 2
    before = _path(root, "joins").read_bytes()
    _sql(tmp_path, "DROP TABLE order_line")
    _kept(root, "joins", before, _propose(root, "joins"), "stats-order_line")


def test_a_table_is_named_as_the_snapshot_does_whatever_its_name(
    tmp_path: Path, monkeypatch: Any
) -> None:
    # the query for ".a" reads "a", so the text of the query does not tell the two apart
    same = 'CREATE TABLE a AS SELECT * FROM region; CREATE TABLE ".a" AS SELECT * FROM region;'
    root = _model(tmp_path, monkeypatch, same)
    assert _propose(root, "keys").exit_code == 0
    before = _path(root, "keys").read_bytes()
    lost = [o for o in _doc(root, "keys")["objects"] if o["object"] in ("a", ".a")]
    assert len(lost) == 2
    _sql(tmp_path, "DROP TABLE a")
    done = _propose(root, "keys")
    _kept(root, "keys", before, done, "stats-a", "stats-a")
    entries = sum(len(o["candidates"]) for o in lost)
    records = len({r for o in lost for c in o["candidates"] for r in c["evidence"]})
    assert f"holds {entries + records} entries" in done.stderr


# --- the earlier draft cannot be read now -------------------------------------------------------


def _unreadable(monkeypatch: Any, path: Path, error: Exception, times: int) -> None:
    """Let the first ``times`` reads of one file fail, as a disk or a network folder can."""
    left = times
    for name in ("read_text", "read_bytes"):
        read = getattr(Path, name)

        def once(self: Path, *args: Any, _read: Any = read, **kwargs: Any) -> Any:
            nonlocal left
            if self == path and left:
                left -= 1
                raise error
            return _read(self, *args, **kwargs)

        monkeypatch.setattr(Path, name, once)


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("times", [1, 100])
@pytest.mark.parametrize(
    "error",
    [
        OSError(5, "Input/output error"),
        PermissionError(13, "Permission denied"),
        FileNotFoundError(2, "No such file or directory"),  # though the file is there
    ],
)
def test_a_draft_that_cannot_be_read_now_is_kept(
    tmp_path: Path, monkeypatch: Any, command: str, times: int, error: OSError
) -> None:
    root = _model(tmp_path, monkeypatch)
    assert _propose(root, command).exit_code == 0
    before = _path(root, command).read_bytes()
    _sql(tmp_path, "DROP TABLE nation")
    with monkeypatch.context() as patch:
        _unreadable(patch, _path(root, command), error, times)
        done = _propose(root, command)
    assert _path(root, command).read_bytes() == before
    assert isinstance(done.exception, SystemExit) and done.exit_code == 1 and done.stdout == ""
    first, *named = done.stderr.splitlines()
    assert f"drafts/shop/{command}.yaml cannot be read ({error.strerror})" in first
    assert first.endswith(LEFT) and named == ["  failed stats-nation"]


@pytest.mark.parametrize("command", COMMANDS)
def test_a_draft_that_cannot_be_read_is_kept_without_a_failed_query_too(
    tmp_path: Path, monkeypatch: Any, command: str
) -> None:
    root = _model(tmp_path, monkeypatch)
    assert _propose(root, command).exit_code == 0
    before = _path(root, command).read_bytes()
    with monkeypatch.context() as patch:
        _unreadable(patch, _path(root, command), OSError(5, "Input/output error"), 1)
        done = _propose(root, command)
    assert done.exit_code == 1 and done.stderr.endswith(f"{LEFT}\n")
    assert _path(root, command).read_bytes() == before


@pytest.mark.parametrize("command", COMMANDS)
def test_a_lack_of_memory_says_nothing_about_the_draft(
    tmp_path: Path, monkeypatch: Any, command: str
) -> None:
    root = _model(tmp_path, monkeypatch)
    assert _propose(root, command).exit_code == 0
    before = _path(root, command).read_bytes()
    _sql(tmp_path, "DROP TABLE nation")

    def short(*args: Any) -> int:
        raise MemoryError

    monkeypatch.setattr(propose, "results_lost", short)
    assert isinstance(_propose(root, command).exception, MemoryError)
    assert _path(root, command).read_bytes() == before


# --- the draft cannot be written ----------------------------------------------------------------


def _full(monkeypatch: Any, folder: Path) -> None:
    """Let each write in one folder stop in the middle, as on a full disk."""
    write = Path.write_text

    def half(self: Path, data: str, *args: Any, **kwargs: Any) -> int:
        if self.parent != folder:
            return write(self, data, *args, **kwargs)
        write(self, data[: len(data) // 2], *args, **kwargs)
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Path, "write_text", half)


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("earlier", [b"objects: []\n", None])
@pytest.mark.parametrize("dropped", [True, False])
def test_a_write_that_stops_in_the_middle_leaves_what_was_there(
    tmp_path: Path, monkeypatch: Any, command: str, earlier: bytes | None, dropped: bool
) -> None:
    root = _model(tmp_path, monkeypatch)
    path = _path(root, command)
    if earlier is not None:
        path.parent.mkdir(parents=True)
        path.write_bytes(earlier)
    if dropped:
        _sql(tmp_path, "DROP TABLE nation")
    with monkeypatch.context() as patch:
        _full(patch, path.parent)
        done = _propose(root, command)
    assert isinstance(done.exception, SystemExit) and done.exit_code == 1 and done.stdout == ""
    first, *named = done.stderr.splitlines()
    assert first.endswith(
        f": drafts/shop/{command}.yaml cannot be written (No space left on device)"
    )
    assert named == (["  failed stats-nation"] if dropped else [])
    left = {p.name: p.read_bytes() for p in path.parent.iterdir()}
    assert left == ({} if earlier is None else {path.name: earlier})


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
    assert f"drafts/shop/{command}.yaml cannot be " in first and KEPT not in first
    assert named == ["  failed stats-nation"]


def test_a_draft_behind_a_link_is_replaced_where_it_is(tmp_path: Path, monkeypatch: Any) -> None:
    root = _model(tmp_path, monkeypatch)
    path = _path(root, "keys")
    path.parent.mkdir(parents=True)
    other = tmp_path / "other.yaml"
    other.write_text("objects: []\n", encoding="utf-8")
    other.chmod(0o640)
    mode = other.stat().st_mode
    path.symlink_to(other)
    assert _propose(root, "keys").exit_code == 0
    assert path.is_symlink() and "region" in other.read_text(encoding="utf-8")
    assert other.stat().st_mode == mode


def test_a_folder_that_takes_no_new_file_still_takes_the_draft(
    tmp_path: Path, monkeypatch: Any
) -> None:
    root = _model(tmp_path, monkeypatch)
    path = _path(root, "keys")
    path.parent.mkdir(parents=True)
    path.write_text("objects: []\n", encoding="utf-8")
    access = os.access
    monkeypatch.setattr(
        os, "access", lambda at, how: (at != path.parent or how != os.W_OK) and access(at, how)
    )
    assert _propose(root, "keys").exit_code == 0
    assert "region" in path.read_text(encoding="utf-8")


# --- no result would be lost --------------------------------------------------------------------


@pytest.mark.parametrize("command", COMMANDS)
def test_without_an_earlier_draft_the_run_writes_its_own(
    tmp_path: Path, monkeypatch: Any, command: str
) -> None:
    root = _model(tmp_path, monkeypatch)
    _sql(tmp_path, "DROP TABLE nation")
    _written(root, command, _propose(root, command), "stats-nation")
    again = _propose(root, command)
    assert again.exit_code == 1 and KEPT not in again.stderr
    assert (
        f"unchanged drafts/shop/{command}.yaml, an earlier run wrote the same results"
        in again.stderr.splitlines()[0]
    )


def test_a_draft_that_does_not_name_the_failed_table_is_replaced(
    tmp_path: Path, monkeypatch: Any
) -> None:
    root = _model(tmp_path, monkeypatch)
    assert _propose(root, "keys", "--key", "region:r_name").exit_code == 0
    _sql(tmp_path, "DROP TABLE orphan")  # it has no key, so the draft does not name it
    done = _propose(root, "keys", "--key", "region:r_name", "--key", "orphan:o_nationkey")
    failed = ("stats-orphan", "rows-orphan", "named-orphan-o_nationkey")
    _written(root, "keys", done, *failed)


def test_a_table_with_the_entity_id_of_the_failed_one_is_another_table(
    tmp_path: Path, monkeypatch: Any
) -> None:
    tables = ("OrderLine", "order_line", "other")
    ddl = "".join(f"CREATE TABLE {t} (id INTEGER PRIMARY KEY);" for t in tables)
    monkeypatch.setattr("tests.propose.test_propose.DDL", ddl)
    monkeypatch.setattr("tests.propose.test_propose._rows", lambda conn: None)
    rows = "".join(f"INSERT INTO {t} VALUES (1);" for t in tables)
    root = _model(tmp_path, monkeypatch, rows)
    done = _propose(root, "keys", "--key", "OrderLine:id", "--key", "other:id")
    assert done.exit_code == 0
    _sql(tmp_path, "DROP TABLE order_line")
    done = _propose(root, "keys", "--key", "order_line:id", "--key", "other:id")
    _written(root, "keys", done, "rows-order_line", "named-order_line-id")
    assert [n["object"] for n in _doc(root, "keys")["named"]] == ["other"]


@pytest.mark.parametrize("command", COMMANDS)
def test_a_record_that_no_entry_cites_is_not_judged(
    tmp_path: Path, monkeypatch: Any, command: str
) -> None:
    root = _model(tmp_path, monkeypatch)
    _path(root, command).parent.mkdir(parents=True)
    _path(root, command).write_text(
        "records:\n- id: ev-propose-key-nation-n-nationkey\n", encoding="utf-8"
    )
    _sql(tmp_path, "DROP TABLE nation")
    _written(root, command, _propose(root, command), "stats-nation")


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize(
    "held",
    [
        b"candidates: [\n",
        b"- nation\n",
        b"nation\n",
        b"",
        b"\xff",
        b"[[nation]]: 1\n",
        b"named: !!bool nation\n",
        b"records:\n- id: 0x" + b"F" * 3600 + b"\n",
        b"candidates: nation\nobjects: [nation]\nnamed: {nation: 1}\nlow_in_target:\n",
    ],
    ids=[
        "not YAML",
        "a list",
        "a text",
        "empty",
        "not UTF-8",
        "a list as a key",
        "a wrong tag",
        "a number too long",
        "lists of another shape",
    ],
)
def test_a_draft_that_does_not_read_holds_no_result(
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


# --- what is the same result --------------------------------------------------------------------

JOIN = {"from": "a", "fields": ["x"], "to": "b", "to_fields": ["y"]}
VERSIONS = {"object": "a", "fields": ["x", "z"], "start": "s", "end": "e"}
RESULTS: list[tuple[str, dict[str, Any], dict[str, Any]]] = [
    ("candidates", JOIN, {"to_fields": ["z"]}),
    ("targets_that_repeat", JOIN, {"fields": ["z"]}),
    ("low_in_target", {"join": "a.x = b.y"}, {"join": "a.x = b.z"}),
    ("targets_not_unique", {"object": "a", "field": "x"}, {"field": "z"}),
    ("rows_per_version", VERSIONS, {"end": "f"}),
    ("rows_per_version", VERSIONS, {"start": "t"}),
    ("rows_per_version", VERSIONS, {"fields": ["x"]}),
    ("objects", {"object": "a", "candidates": [{"fields": ["x"]}]}, {"candidates": []}),
    ("named", {"object": "a", "fields": ["x"]}, {"fields": ["x", "z"]}),
]


def _failed_on(*tables: str) -> propose.Session:
    session = propose.Session(run=lambda q: [{"error": "gone"} for _ in q], dialect="sqlite")
    for table in tables:
        session.one("q", build.row_count("t"), [table])
    return session


@pytest.mark.parametrize(("name", "entry", "other"), RESULTS)
def test_each_list_is_compared_by_what_an_entry_is_about(
    name: str, entry: dict[str, Any], other: dict[str, Any]
) -> None:
    session = _failed_on("a")
    earlier = {name: [entry | {"row_count": 3}]}
    assert propose.results_lost(earlier, {name: [entry | {"row_count": 5}]}, session) == 0
    assert propose.results_lost(earlier, {name: [entry | other]}, session) == 1
    assert propose.results_lost(earlier, {}, session) == 1
    # tables whose names only look like it, and one that no entry names
    assert propose.results_lost(earlier, {}, _failed_on("aa", "c")) == 0


def test_either_end_of_a_join_counts_and_another_list_does_not_stand_in() -> None:
    session = _failed_on("b")
    for name in ("candidates", "targets_that_repeat"):
        assert propose.results_lost({name: [JOIN]}, {}, session) == 1
    low = {"low_in_target": [{"join": "a.x = b.y"}]}
    assert propose.results_lost(low, {"candidates": [JOIN]}, session) == 1


def test_a_failed_query_names_every_table_it_read() -> None:
    session = _failed_on("main.OrderLine")
    session.one("q", build.row_count("t"), ["Order Details", "Track"])
    assert session.failed_on == {"main.OrderLine", "Order Details", "Track"}


def test_an_entity_id_of_a_join_names_every_table_that_has_it() -> None:
    join = JOIN | {"from": "order_line"}
    for table in ("OrderLine", "order_line"):
        for name in ("candidates", "targets_that_repeat"):
            assert propose.results_lost({name: [join]}, {}, _failed_on(table)) == 1
        low = {"low_in_target": [{"join": "order_line.x = b.y"}]}
        assert propose.results_lost(low, {}, _failed_on(table)) == 1


def test_a_key_measured_twice_is_one_result() -> None:
    entry = {"object": "a", "fields": ["x"]}
    assert propose.results_lost({"named": [entry] * 2}, {"named": [entry]}, _failed_on("a")) == 0


def test_a_column_name_with_the_sign_of_a_join_names_no_table() -> None:
    low = {"low_in_target": [{"join": "a.x = hist = b.y"}]}
    assert propose.results_lost(low, {}, _failed_on("hist")) == 0
    assert propose.results_lost(low, {}, _failed_on("b")) == 1


def test_a_name_that_is_no_text_in_the_file_is_read_as_its_text() -> None:
    earlier = {"named": [{"object": 123, "fields": [2024]}]}
    now = {"named": [{"object": "123", "fields": ["2024"]}]}
    assert propose.results_lost(earlier, {}, _failed_on("123")) == 1
    assert propose.results_lost(earlier, now, _failed_on("123")) == 0


def test_a_record_names_the_tables_of_the_entry_that_cites_it() -> None:
    entry = {"object": "a", "fields": ["x"], "evidence": ["ev-1"]}
    earlier = {"named": [entry], "records": [{"id": "ev-1"}, {"id": "ev-a"}]}
    now = {"named": [entry | {"evidence": ["ev-2"]}], "records": [{"id": "ev-2"}]}
    assert propose.results_lost(earlier, now, _failed_on("a")) == 1
    assert propose.results_lost(earlier, now, _failed_on("b")) == 0
