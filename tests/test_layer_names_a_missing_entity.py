"""A layer that names an entity the model does not hold: each command that works on one layer
says so in one line, and writes nothing."""

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from factmodel.cli import app

CHINOOK = Path(__file__).resolve().parents[1] / "examples" / "chinook"
LAYER = "customer-purchases"
DSN = "FACT_DSN_CHINOOK_SQLITE"
runner = CliRunner()

COMMANDS = {
    "export-dbt": (["export", "--target", "dbt", "--out", "{out}"], 1),
    "export-ossie": (["export", "--target", "ossie", "--out", "{out}"], 1),
    "equivalence-run": (["equivalence", "run"], 1),
    "equivalence-script": (["equivalence", "script", "--dialect", "sqlite"], 1),
    "bench-consumer": (["bench", "--source", "chinook-sqlite", "--consumer"], 2),
    "bench-agent": (["bench", "--model", "m", "--agent", "cat"], 2),
}


def _invoice(root: Path) -> Path:
    return root / "physical" / "entities" / "invoice.yaml"


def _deleted(root: Path) -> None:
    _invoice(root).unlink()


def _folder(root: Path) -> None:
    _invoice(root).unlink()
    _invoice(root).mkdir()


def _dead_link(root: Path) -> None:
    _invoice(root).unlink()
    _invoice(root).symlink_to(root / "not-there.yaml")


ENTRY = "- entity: nosuch\n  current_row_rule: null\n"


def _list(root: Path, line: str, changed: str) -> None:
    path = root / "semantic" / LAYER / "layer.yaml"
    text = path.read_text(encoding="utf-8")
    assert text.count(f"\n{line}") == 1
    path.write_text(text.replace(f"\n{line}", f"\n{changed}"), encoding="utf-8")


def _listed(root: Path) -> None:
    _list(root, "joins:\n", f"{ENTRY}joins:\n")


def _listed_first(root: Path) -> None:
    _list(root, "entities:\n", f"entities:\n{ENTRY}")


CASES: dict[str, tuple[Callable[[Path], None], str]] = {
    "deleted": (_deleted, "invoice"),
    "folder": (_folder, "invoice"),
    "dead-link": (_dead_link, "invoice"),
    "listed": (_listed, "nosuch"),
}


def _copy(tmp_path: Path) -> Path:
    root = tmp_path / "model"
    shutil.copytree(CHINOOK, root)
    return root


def _state(root: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
        for p in root.rglob("*")
    }


def _fact(root: Path, command: str, *more: str) -> Result:
    args = [a.format(out=root.parent / "out") for a in COMMANDS[command][0]]
    return runner.invoke(app, [*args, "--layer", LAYER, "--root", str(root), *more])


@pytest.mark.parametrize("dsn", [None, "sqlite:////not/there/chinook.db"], ids=["no-dsn", "dsn"])
@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("command", COMMANDS)
def test_the_entity_is_named_and_nothing_is_written(
    command: str, case: str, dsn: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if dsn is None:
        monkeypatch.delenv(DSN, raising=False)
    else:
        monkeypatch.setenv(DSN, dsn)
    change, entity = CASES[case]
    root = _copy(tmp_path)
    change(root)
    monkeypatch.chdir(root)  # bench writes below the current folder
    before = _state(root)
    done = _fact(root, command)
    assert done.exit_code == COMMANDS[command][1], done.output
    assert done.stderr == f"layer '{LAYER}': entity '{entity}' not found\n"
    assert done.stdout == ""
    assert _state(root) == before
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("command", "code", "said"),
    [
        ("export-dbt", 0, f"{LAYER} -> dbt: 1 file(s), 0 note(s)\n"),
        ("export-ossie", 0, f"{LAYER} -> ossie: 1 file(s), 6 note(s)\n"),
        ("equivalence-run", 1, f"environment variable {DSN} is not set\n"),
        ("equivalence-script", 0, f"equivalence/scripts/{LAYER}.sqlite.sh\n"),
        ("bench-consumer", 2, f"environment variable {DSN} is not set\n"),
    ],
)
def test_a_layer_whose_entities_are_all_there_is_as_it_was(
    command: str, code: int, said: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(DSN, raising=False)
    root = _copy(tmp_path)
    monkeypatch.chdir(root)
    done = _fact(root, command)
    assert (done.exit_code, done.output) == (code, said)


def test_the_entity_is_named_before_a_join_that_it_holds(tmp_path: Path) -> None:
    """Without ``invoice_line`` its relationships are gone too: the entity is the cause."""
    root = _copy(tmp_path)
    (root / "physical" / "entities" / "invoice_line.yaml").unlink()
    done = _fact(root, "export-dbt")
    assert done.exit_code == 1
    assert done.stderr == f"layer '{LAYER}': entity 'invoice_line' not found\n"


@pytest.mark.parametrize(
    ("command", "more"),
    [
        ("export-dbt", []),
        ("export-ossie", []),
        ("equivalence-script", []),
        ("equivalence-run", ["--source", "chinook-sqlite"]),
        ("bench-consumer", []),
    ],
)
def test_a_missing_first_entity_is_named(
    command: str, more: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(DSN, raising=False)
    root = _copy(tmp_path)
    _listed_first(root)
    monkeypatch.chdir(root)
    before = _state(root)
    done = _fact(root, command, *more)
    assert (done.exit_code, done.stdout) == (COMMANDS[command][1], "")
    assert done.stderr == f"layer '{LAYER}': entity 'nosuch' not found\n"
    assert _state(root) == before
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    "args",
    [["equivalence", "run"], ["bench", "--model", "m", "--agent", "cat"], ["bench", "--consumer"]],
    ids=["equivalence-run", "bench-agent", "bench-consumer"],
)
def test_without_a_source_a_missing_first_entity_leaves_none_to_run_on(
    args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The source of a layer is that of its first entity."""
    root = _copy(tmp_path)
    _listed_first(root)
    monkeypatch.chdir(root)
    done = runner.invoke(app, [*args, "--layer", LAYER, "--root", str(root)])
    assert (done.exit_code, done.output) == (1, "no source to run on; pass --source\n")
