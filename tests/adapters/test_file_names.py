"""A DDL file is read whatever its name holds. Files are listed with ``-z``, so git never quotes
a name; a pin writes a percent sign, a space and a tab in the path as ``%25``, ``%20`` and
``%09``; a name that still cannot be in a pin stops the snapshot with one line."""

import os
import subprocess
import unicodedata
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel.adapters.base import AdapterError
from factmodel.adapters.git import GitAdapter, read_pin
from factmodel.cli import app
from factmodel.model.types import Snapshot
from tests.adapters.helpers import source
from tests.model.helpers import dump

# name in the repository -> the table it holds and the path its pin writes
NAMES = {
    "таблиці.sql": ("cyrillic", "таблиці.sql"),
    'quo"te.sql': ("quote", 'quo"te.sql'),
    "Order Details.sql": ("order_details", "Order%20Details.sql"),
    "my folder/a.sql": ("in_folder", "my%20folder/a.sql"),
    "100%.sql": ("percent", "100%25.sql"),
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


def _repo(path: Path, names: dict[str, str], commit: bool) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    for name, table in names.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(f"CREATE TABLE {table} (id INT);\n", encoding="utf-8")
    if commit:
        _git(path, "add", ".")
        _git(path, "commit", "-q", "-m", "schema")
    return path


def _source(repo: Path, commit: bool, include: list[str] | None = None) -> Any:
    more = {} if commit else {"revision": "worktree"}
    return source(
        id="ddl",
        source_kind="git",
        access_mode="agent_read",
        adapter="git",
        engine="sqlite",
        location=str(repo),
        include=include or ["**/*.sql"],
        **more,
    )


@pytest.mark.parametrize("commit", [False, True], ids=["worktree", "commit"])
def test_every_name_gives_its_tables_and_a_pin(tmp_path: Path, commit: bool) -> None:
    repo = _repo(tmp_path / "schema", {n: t for n, (t, _) in NAMES.items()}, commit)
    snap = GitAdapter().snapshot(_source(repo, commit), repo)
    listed = (snap.extensions or {})["files"]
    assert sorted(f["path"] for f in listed) == sorted(NAMES)
    pins = {o.name: o.pin for o in snap.objects}
    assert set(pins) == {t for t, _ in NAMES.values()}
    for name, (table, written) in NAMES.items():
        source_id, version, path, line = read_pin(pins[table])
        assert pins[table] == f"ddl@{version}:{written}:1"
        assert (source_id, path, line) == ("ddl", name, 1)
        assert version == (snap.pin.split("@")[1] if snap.pin else version)
    # the snapshot as a file validates against its schema
    Snapshot.model_validate(snap.model_dump(mode="json", exclude_none=True))


@pytest.mark.parametrize("commit", [False, True], ids=["worktree", "commit"])
def test_include_matches_the_real_name(tmp_path: Path, commit: bool) -> None:
    repo = _repo(tmp_path / "schema", {n: t for n, (t, _) in NAMES.items()}, commit)
    for include, tables in [
        (["таблиці.sql"], ["cyrillic"]),
        (['quo"*'], ["quote"]),
        (["Order Details.sql"], ["order_details"]),
        (["my folder/*.sql"], ["in_folder"]),
        (["100%.sql"], ["percent"]),
        # the pin's form is not the name
        (["Order%20Details.sql", "*.sql"], ["cyrillic", "order_details", "percent", "quote"]),
    ]:
        snap = GitAdapter().snapshot(_source(repo, commit, include), repo)
        assert sorted(o.name for o in snap.objects) == tables


@pytest.mark.parametrize("commit", [False, True], ids=["worktree", "commit"])
def test_a_letter_matches_composed_or_decomposed(tmp_path: Path, commit: bool) -> None:
    # macOS may store a name decomposed; git lists it as stored unless core.precomposeunicode
    decomposed = unicodedata.normalize("NFD", "café.sql")
    repo = _repo(tmp_path / "schema", {decomposed: "cafe"}, False)
    _git(repo, "config", "core.precomposeunicode", "false")
    if commit:
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", "schema")
    for include in ["café.sql", decomposed, "caf?.sql"]:
        snap = GitAdapter().snapshot(_source(repo, commit, [include]), repo)
        assert [o.name for o in snap.objects] == ["cafe"]


@pytest.mark.parametrize("commit", [False, True], ids=["worktree", "commit"])
@pytest.mark.parametrize("name", ["line\nend.sql", "car\rriage.sql", "no\u00a0break.sql"])
def test_a_name_that_cannot_be_in_a_pin_stops_with_one_line(
    tmp_path: Path, commit: bool, name: str
) -> None:
    repo = _repo(tmp_path / "schema", {"ok.sql": "ok", name: "bad"}, commit)
    with pytest.raises(AdapterError) as raised:
        GitAdapter().snapshot(_source(repo, commit), repo)
    (line,) = str(raised.value).splitlines()
    assert line.startswith(f"{name!r}: the file name holds a line end")


def test_a_pin_written_before_the_encoding_reads_as_it_is() -> None:
    # pins as 0.4.0 wrote them: no space, tab or percent escape in the path
    for pin, read in [
        ("ddl@3f2a9c1:schema/tables.sql:12", ("ddl", "3f2a9c1", "schema/tables.sql", 12)),
        ("chinook-ddl@HEAD:Chinook_Sqlite.sql:1", ("chinook-ddl", "HEAD", "Chinook_Sqlite.sql", 1)),
        ("ddl@abc:a:b.sql:3", ("ddl", "abc", "a:b.sql", 3)),
        ("ddl@abc:100%.sql:3", ("ddl", "abc", "100%.sql", 3)),
    ]:
        assert read_pin(pin) == read
    assert read_pin("ddl@abc:a%25b%20c%09d.sql:7") == ("ddl", "abc", "a%b c\td.sql", 7)


@pytest.mark.parametrize("commit", [False, True], ids=["worktree", "commit"])
def test_quote_finds_the_file_from_the_pin(tmp_path: Path, commit: bool) -> None:
    repo = _repo(tmp_path / "schema", {n: t for n, (t, _) in NAMES.items()}, commit)
    src = _source(repo, commit)
    snap = GitAdapter().snapshot(src, repo)
    for obj in snap.objects:
        _, _, path, line = read_pin(obj.pin or "")
        quoted = GitAdapter().quote(src, repo, path, line)
        assert quoted["pin"] == obj.pin
        assert quoted["quote"] == f"CREATE TABLE {obj.name} (id INT);"


def _model(tmp_path: Path, commit: bool) -> Path:
    _repo(tmp_path / "schema", {n: t for n, (t, _) in NAMES.items()}, commit)
    root = tmp_path / "model"
    runner = CliRunner()
    assert runner.invoke(app, ["init", str(root), "--profile", "retail"]).exit_code == 0
    doc = {
        "kind": "source",
        "id": "ddl",
        "title": "Schema repository",
        "source_kind": "git",
        "access_mode": "agent_read",
        "adapter": "git",
        "engine": "sqlite",
        "location": "../schema",
        "include": ["**/*.sql"],
        **({} if commit else {"revision": "worktree"}),
    }
    (root / "sources" / "ddl.yaml").write_text(dump(doc), encoding="utf-8")
    return root


@pytest.mark.parametrize("commit", [False, True], ids=["worktree", "commit"])
def test_fact_snapshot_and_fact_quote_read_every_name(tmp_path: Path, commit: bool) -> None:
    root = _model(tmp_path, commit)
    runner = CliRunner()
    args = ["snapshot", "--root", str(root), "--source", "ddl", "--date", "2026-12-05"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert result.stdout == "wrote sources/snapshots/ddl@2026-12-05.yaml (5 objects)\n"
    written = yaml.safe_load((root / "sources" / "snapshots" / "ddl@2026-12-05.yaml").read_text())
    assert sorted(f["path"] for f in written["extensions"]["files"]) == sorted(NAMES)
    assert runner.invoke(app, ["check", "--root", str(root)]).exit_code == 0
    pin = next(o["pin"] for o in written["objects"] if o["name"] == "order_details")
    _, _, path, line = read_pin(pin)
    args = ["quote", "--root", str(root), "--source", "ddl", "--path", path, "--line", str(line)]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert yaml.safe_load(result.stdout)["pin"] == pin


def test_fact_snapshot_stops_with_one_line_for_a_name_with_a_line_end(tmp_path: Path) -> None:
    root = _model(tmp_path, False)
    (tmp_path / "schema" / "two\nlines.sql").write_text("CREATE TABLE t (x INT);\n")
    result = CliRunner().invoke(app, ["snapshot", "--root", str(root), "--source", "ddl"])
    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output
    (line,) = result.stderr.splitlines()
    assert line.startswith("'two\\nlines.sql': the file name holds a line end")


def test_a_tab_in_a_name_is_written_09_and_reads_back(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "schema", {"tab\there.sql": "tabbed"}, True)
    (obj,) = GitAdapter().snapshot(_source(repo, True), repo).objects
    assert (obj.pin or "").endswith(":tab%09here.sql:1")
    assert read_pin(obj.pin or "")[2] == "tab\there.sql"


def test_a_name_that_holds_an_escape_is_escaped_once_and_reads_back(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "schema", {"a%20b.sql": "escaped"}, True)
    (obj,) = GitAdapter().snapshot(_source(repo, True), repo).objects
    assert (obj.pin or "").endswith(":a%2520b.sql:1")
    assert read_pin(obj.pin or "")[2] == "a%20b.sql"


def test_the_pin_form_of_a_name_alone_matches_no_file(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "schema", {n: t for n, (t, _) in NAMES.items()}, True)
    with pytest.raises(AdapterError) as raised:
        GitAdapter().snapshot(_source(repo, True, ["Order%20Details.sql"]), repo)
    assert str(raised.value).startswith("no file in ")


def test_a_name_that_is_not_utf8_stops_with_one_line(tmp_path: Path) -> None:
    # committed through the index, so no file system has to store the name
    repo = _repo(tmp_path / "schema", {"ok.sql": "ok"}, False)
    blob = (
        subprocess.run(
            ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
            input=b"CREATE TABLE bad (id INT);\n",
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .strip()
    )
    name = b"caf\xe9.sql"
    subprocess.run(
        [
            b"git",
            b"-C",
            str(repo).encode(),
            b"update-index",
            b"--add",
            b"--cacheinfo",
            b"100644," + blob.encode() + b"," + name,
        ],
        check=True,
        capture_output=True,
    )
    _git(repo, "add", "ok.sql")
    _git(repo, "commit", "-q", "-m", "schema")
    with pytest.raises(AdapterError) as raised:
        GitAdapter().snapshot(_source(repo, True), repo)
    (line,) = str(raised.value).splitlines()
    assert line.startswith("'caf\\udce9.sql': the file name holds a line end")
    assert "is not UTF-8" in line


def test_a_name_that_is_not_utf8_in_the_working_tree(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "schema", {"ok.sql": "ok"}, False)
    try:
        fd = os.open(bytes(repo) + b"/caf\xe9.sql", os.O_CREAT | os.O_WRONLY)
    except OSError:
        pytest.skip("the file system refuses a name that is not UTF-8")
    os.write(fd, b"CREATE TABLE bad (id INT);\n")
    os.close(fd)
    with pytest.raises(AdapterError) as raised:
        GitAdapter().snapshot(_source(repo, False), repo)
    (line,) = str(raised.value).splitlines()
    assert "is not UTF-8" in line


def test_a_merge_resolved_by_hand_and_not_added_is_read_once(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "schema", {"a.sql": "base"}, True)
    _git(repo, "checkout", "-q", "-b", "other")
    (repo / "a.sql").write_text("CREATE TABLE other (id INT);\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "other")
    _git(repo, "checkout", "-q", "-")
    (repo / "a.sql").write_text("CREATE TABLE mine (id INT);\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "mine")
    merge = subprocess.run(["git", "-C", str(repo), "merge", "-q", "other"], capture_output=True)
    assert merge.returncode != 0
    # three stages of a.sql in the index; the file on disk is resolved by hand, not added
    (repo / "a.sql").write_text("CREATE TABLE merged (id INT);\n", encoding="utf-8")
    snap = GitAdapter().snapshot(_source(repo, False), repo)
    assert [o.name for o in snap.objects] == ["merged"]
    assert [f["path"] for f in (snap.extensions or {})["files"]] == ["a.sql"]


@pytest.mark.parametrize("stored", ["NFD", "NFC"])
def test_quote_finds_a_name_composed_or_decomposed(tmp_path: Path, stored: str) -> None:
    name = unicodedata.normalize(stored, "café.sql")
    repo = _repo(tmp_path / "schema", {name: "cafe"}, False)
    _git(repo, "config", "core.precomposeunicode", "false")
    other = unicodedata.normalize("NFC" if stored == "NFD" else "NFD", "café.sql")
    quoted = GitAdapter().quote(_source(repo, False), repo, other, 1)
    assert quoted["quote"] == "CREATE TABLE cafe (id INT);"


def test_quote_finds_a_name_given_in_its_pin_form(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "schema", {n: t for n, (t, _) in NAMES.items()}, True)
    quoted = GitAdapter().quote(_source(repo, True), repo, "Order%20Details.sql", 1)
    assert quoted["quote"] == "CREATE TABLE order_details (id INT);"
    assert quoted["pin"].endswith(":Order%20Details.sql:1")
    # a name as it is comes first: a file named as a pin writes another file is that file
    both = _repo(tmp_path / "both", {"a b.sql": "spaced", "a%20b.sql": "escaped"}, True)
    assert GitAdapter().quote(_source(both, True), both, "a%20b.sql", 1)["quote"] == (
        "CREATE TABLE escaped (id INT);"
    )
    with pytest.raises(AdapterError):
        GitAdapter().quote(_source(repo, True), repo, "Order%2520Details.sql", 1)


def test_git_runs_with_english_messages(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    repo = _repo(tmp_path / "schema", {"a.sql": "a"}, True)
    seen: list[dict[str, str]] = []
    run = subprocess.run

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("env") or {})
        return run(*args, **kwargs)

    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    # a variable set after the module is loaded reaches git: the environment is built per call
    monkeypatch.setenv("FACT_TEST_LATER", "seen")
    monkeypatch.setattr(subprocess, "run", spy)
    GitAdapter().snapshot(_source(repo, True), repo)
    assert seen and all(env.get("LC_ALL") == "C" for env in seen)
    assert all(env.get("FACT_TEST_LATER") == "seen" for env in seen)
