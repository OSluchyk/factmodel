"""`fact snapshot` with an adapter of another package (docs/adapters/packaging.md) whose response
names another source than the one asked: it is refused, and nothing is written."""

import shutil
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

import pytest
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


OWN = {"source": "chinook-sqlite"}


@pytest.mark.parametrize("args", [[], ["--date", "2026-12-29"]], ids=["", "date"])
@pytest.mark.parametrize(
    "response",
    [
        {"source": "chinook-pg"},
        {"source": "not-registered"},
        {"source": "chinook-sqlite2"},
        {"source": "chinook-pg", "pin": None},
        {"source": "chinook-pg", "objects": []},
        {"source": "chinook-pg", "extensions": {"statements_not_read": ["a"]}},
    ],
    ids=["registered", "not registered", "begins the same", "no pin", "no object", "a list"],
)
def test_a_read_of_another_source_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch, response: dict[str, Any], args: list[str]
) -> None:
    before = _files(root)
    code, out, err = _snapshot(root, monkeypatch, *args, **response)
    assert (code, out) == (1, [])
    assert err == [
        "source 'chinook-sqlite': the adapter 'testad' gave a snapshot of the source "
        f"{response['source']!r}; nothing is written"
    ]
    assert _files(root) == before


def test_a_read_of_the_source_asked_is_written(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = _files(root)
    assert _snapshot(root, monkeypatch, **OWN) == (0, [WROTE], [])
    assert set(_files(root)) - set(before) == {FILE}
    assert load(root / FILE).data["source"] == "chinook-sqlite"
    assert _pin(root) == NEW_PIN


def test_after_a_refusal_the_corrected_read_is_the_first_of_the_day(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _snapshot(root, monkeypatch, source="chinook-pg")[0] == 1
    assert _snapshot(root, monkeypatch, **OWN) == (0, [WROTE], [])
    unchanged = WROTE.replace("wrote", "unchanged")
    assert _snapshot(root, monkeypatch, source="chinook-pg")[0] == 1
    assert _snapshot(root, monkeypatch, **OWN) == (0, [unchanged], [])


def test_a_read_that_names_no_source_is_not_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, _, err = _snapshot(root, monkeypatch)
    assert (code, err) == (0, [])
    assert _pin(root) == NEW_PIN
