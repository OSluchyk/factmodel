"""`fact snapshot` with an adapter of another package (docs/adapters/packaging.md): the schema
lets a response leave `source` out and hold any value under `extensions`, so the command names
the snapshot by the source it was asked for, refuses the read of another source, and counts
only lists."""

import itertools
import shutil
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

import pytest
from pydantic import model_serializer
from typer.testing import CliRunner

from factmodel.adapters import registry
from factmodel.cli import app
from factmodel.io.yaml_strict import load
from factmodel.model.types import Snapshot

CHINOOK = Path(__file__).resolve().parents[2] / "examples" / "chinook"
DAY = "2026-12-28"
FILE = f"sources/snapshots/chinook-sqlite@{DAY}.yaml"
WROTE = f"wrote {FILE} (1 object)"
OLD_PIN = "sqlite:chinook@2026-10-23"
NEW_PIN = f"sqlite:chinook@{DAY}"
# each key the command reports, with its line for a list of two entries
LINES = {
    "types_from_parser": "2 columns keep the parser's type text (extensions.types_from_parser)",
    "statements_not_read": (
        "2 statements the snapshot does not hold (extensions.statements_not_read)"
    ),
    "keys_not_read": "2 foreign keys the snapshot does not hold (extensions.keys_not_read)",
    "read_in_part": "2 tables and columns read in part (extensions.read_in_part)",
    "types_not_known": (
        "2 columns of a type no file creates and sqlglot does not know (extensions.types_not_known)"
    ),
    "schemas_read_as_one": "2 schemas read as one (extensions.schemas_read_as_one)",
}
NO_LISTS: list[Any] = [3, 1.5, True, "abc", {"a": 1, "b": 2}]

runner = CliRunner()
RESPONSE: dict[str, Any] = {}


class _Adapter:
    name = "testad"

    def engines(self) -> list[str]:
        return ["sqlite"]

    def default_dialect(self, engine: str) -> str:
        return "sqlite"

    def snapshot(self, source: Any, model_root: Path) -> Snapshot:
        field = {"name": "artist_id", "type": "INTEGER", "type_class": "integer", "nullable": False}
        return Snapshot.model_validate(
            {
                "kind": "snapshot",
                "engine": "sqlite",
                "target": "chinook",
                "taken_on": DAY,
                "pin": NEW_PIN,
                "objects": [{"name": "artist", "object_type": "table", "fields": [field]}],
                **RESPONSE,
            }
        )


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of Chinook whose source chinook-sqlite is read by the adapter of the package."""
    points = [
        *registry._entry_points(),
        EntryPoint(name="testad", value=f"{__name__}:_Adapter", group=registry.GROUP),
    ]
    monkeypatch.setattr(registry, "_entry_points", lambda: points)
    copy = tmp_path / "chinook"
    shutil.copytree(CHINOOK, copy)
    path = copy / "sources" / "chinook-sqlite.yaml"
    text = path.read_text(encoding="utf-8")
    assert "adapter: sql\n" in text
    path.write_text(text.replace("adapter: sql\n", "adapter: testad\n"), encoding="utf-8")
    assert _pin(copy) == OLD_PIN
    return copy


def _snapshot(
    root: Path, monkeypatch: pytest.MonkeyPatch, *args: str, **response: Any
) -> tuple[int, list[str], list[str]]:
    """Run the command on this response: the exit code, the lines on stdout and on stderr."""
    monkeypatch.setitem(globals(), "RESPONSE", response)
    called = ["snapshot", "--root", str(root), "--source", "chinook-sqlite", *args]
    result = runner.invoke(app, called)
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    return result.exit_code, result.stdout.splitlines(), result.stderr.splitlines()


def _pin(root: Path) -> Any:
    return load(root / "sources" / "chinook-sqlite.yaml").data["current_pin"]


def _files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in (root / "sources").rglob("*")
        if path.is_file()
    }


@pytest.mark.parametrize("response", [{}, {"source": None}], ids=["left out", "null"])
def test_a_read_that_names_no_source_is_of_the_source_asked(
    root: Path, monkeypatch: pytest.MonkeyPatch, response: dict[str, Any]
) -> None:
    before = _files(root)
    assert _snapshot(root, monkeypatch, **response) == (0, [WROTE], [])
    assert set(_files(root)) - set(before) == {FILE}
    assert load(root / FILE).data["source"] == "chinook-sqlite"
    assert _pin(root) == NEW_PIN
    unchanged = WROTE.replace("wrote", "unchanged")
    assert _snapshot(root, monkeypatch, **response) == (0, [unchanged], [])
    # the same read with its source named is the same file
    assert _snapshot(root, monkeypatch, source="chinook-sqlite") == (0, [unchanged], [])


@pytest.mark.parametrize("args", [[], ["--date", "2026-12-29"]], ids=["", "date"])
def test_a_read_of_another_source_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    before = _files(root)
    code, out, err = _snapshot(root, monkeypatch, *args, source="chinook-pg")
    assert (code, out) == (1, [])
    assert err == [
        "source 'chinook-sqlite': the adapter 'testad' gave a snapshot of the source "
        "'chinook-pg'; nothing is written"
    ]
    assert _files(root) == before


@pytest.mark.parametrize(("key", "value"), list(itertools.product(LINES, NO_LISTS)), ids=repr)
def test_a_value_that_is_no_list_is_not_counted(
    root: Path, monkeypatch: pytest.MonkeyPatch, key: str, value: Any
) -> None:
    response = {"source": "chinook-sqlite", "extensions": {key: value}}
    assert _snapshot(root, monkeypatch, **response) == (0, [WROTE], [])
    held = load(root / FILE).data["extensions"]
    assert held == {key: value} and type(held[key]) is type(value)
    assert _pin(root) == NEW_PIN


@pytest.mark.parametrize("key", LINES)
def test_a_list_beside_values_that_are_none_is_counted(
    root: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    others = dict(zip([k for k in LINES if k != key], NO_LISTS, strict=True))
    response = {"source": "chinook-sqlite", "extensions": {**others, key: ["a", "b"]}}
    assert _snapshot(root, monkeypatch, **response) == (0, [WROTE, LINES[key]], [])


def test_every_list_has_its_line(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    response = {"source": "chinook-sqlite", "extensions": {key: ["a", "b"] for key in LINES}}
    assert _snapshot(root, monkeypatch, **response) == (0, [WROTE, *LINES.values()], [])


@pytest.mark.parametrize("value", [("a", "b"), {"a", "b"}], ids=["tuple", "set"])
def test_what_the_file_holds_as_a_list_is_counted(
    root: Path, monkeypatch: pytest.MonkeyPatch, value: Any
) -> None:
    response = {"source": "chinook-sqlite", "extensions": {"read_in_part": value}}
    assert _snapshot(root, monkeypatch, **response) == (0, [WROTE, LINES["read_in_part"]], [])
    assert sorted(load(root / FILE).data["extensions"]["read_in_part"]) == ["a", "b"]


# texts of one line, of several, and with separators of lines and paragraphs
TEXTS = ["a b", "a\nb\n", "a\r\nb", "a\u2028b", "a\u2029b", "a\tb", "3", "- a", "\u0416 \U0001f600"]


@pytest.mark.parametrize("value", TEXTS, ids=ascii)
def test_a_text_reads_back_as_the_adapter_gave_it(
    root: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    response = {"source": "chinook-sqlite", "extensions": {"statements_not_read": value}}
    assert _snapshot(root, monkeypatch, **response) == (0, [WROTE], [])
    assert load(root / FILE).data["extensions"] == {"statements_not_read": value}
    assert _pin(root) == NEW_PIN


@pytest.mark.parametrize(
    ("value", "folded"),
    [
        ("a\x85b", "a b"),
        (
            "CREATE TABLE report_" + "x" * 36 + "\tAS SELECT 1",
            "CREATE TABLE report_" + "x" * 36 + "\t AS SELECT 1",
        ),
        ("CREATE TABLE " + "x" * 41 + "  AS SELECT 1", "CREATE TABLE " + "x" * 41 + " AS SELECT 1"),
    ],
    ids=["next line", "tab where the line is broken", "two spaces where the line is broken"],
)
def test_a_text_that_the_yaml_writer_folds_is_not_counted(
    root: Path, monkeypatch: pytest.MonkeyPatch, value: str, folded: str
) -> None:
    """The writer of the YAML files folds some texts, such as these, so they may read back
    changed; the changelog and the packaging page promise nothing about it. The
    read is written, without a line, and the other values of this response are as given."""
    extensions = {"statements_not_read": value, "read_in_part": ["a", "b"], "other": "a b"}
    response = {"source": "chinook-sqlite", "extensions": extensions}
    assert _snapshot(root, monkeypatch, **response) == (0, [WROTE, LINES["read_in_part"]], [])
    held = load(root / FILE).data["extensions"]
    assert held["statements_not_read"] in (value, folded)
    assert {**held, "statements_not_read": value} == extensions
    assert _pin(root) == NEW_PIN


def test_an_empty_read_of_another_source_names_both(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _files(root)
    code, out, err = _snapshot(root, monkeypatch, source="chinook-pg", objects=[])
    assert (code, out, len(err)) == (1, [], 1)
    assert "'chinook-sqlite'" in err[0] and "'chinook-pg'" in err[0]
    assert _files(root) == before


class _Compact(Snapshot):
    """A response of a class whose dump leaves out the keys that hold nothing."""

    @model_serializer(mode="wrap")
    def _filled(self, handler: Any) -> dict[str, Any]:
        return {key: value for key, value in handler(self).items() if value is not None}


def test_a_response_whose_dump_has_no_extensions(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain = _Adapter.snapshot

    def compact(self: _Adapter, source: Any, model_root: Path) -> Snapshot:
        return _Compact.model_validate(plain(self, source, model_root).model_dump(by_alias=True))

    monkeypatch.setattr(_Adapter, "snapshot", compact)
    assert _snapshot(root, monkeypatch) == (0, [WROTE], [])
    assert load(root / FILE).data["source"] == "chinook-sqlite"
