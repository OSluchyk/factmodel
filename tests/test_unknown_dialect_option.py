"""``fact probe render`` and ``fact equivalence script`` refuse a ``--dialect`` that sqlglot does
not know: one line, exit 2, no file. The dialect of a source is in
``tests/adapters/test_unknown_dialect.py``."""

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app

CHINOOK = Path(__file__).resolve().parents[1] / "examples" / "chinook"
RENDER = ["probe", "render"]
SCRIPT = ["equivalence", "script", "--layer", "customer-purchases"]
NOT_KNOWN = [
    "nosuch",
    "postgresql",
    "POSTGRES",
    "../x",
    "postgres, foo=bar",
    "postgres, normalization_strategy = nosuch",
    "nosuch, normalization_strategy = lowercase",
]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return Path(shutil.copytree(CHINOOK, tmp_path / "chinook"))


def _tree(root: Path) -> dict[str, bytes | None]:
    """Each file with its bytes, and each folder."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
        for path in root.rglob("*")
    }


def _assert_refused(root: Path, command: list[str], value: str) -> None:
    before = _tree(root)
    result = CliRunner().invoke(app, [*command, "--dialect", value, "--root", str(root)])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    line = f"dialect {value!r} is not one sqlglot knows; give --dialect one it does"
    assert result.stderr == f"{line}\n"
    assert result.stdout == ""
    assert _tree(root) == before


@pytest.mark.parametrize("command", [RENDER, SCRIPT], ids=["probe render", "equivalence script"])
@pytest.mark.parametrize("value", NOT_KNOWN)
def test_a_dialect_that_is_not_known_is_one_line_and_no_file(
    root: Path, command: list[str], value: str
) -> None:
    _assert_refused(root, command, value)


@pytest.mark.parametrize(
    "command",
    [
        [*RENDER, "--source", "nosource"],
        ["equivalence", "script", "--layer", "nolayer"],
        [*SCRIPT, "--corpus", "nofolder"],
    ],
    ids=["source", "layer", "corpus"],
)
def test_the_dialect_is_checked_before_the_other_options(root: Path, command: list[str]) -> None:
    _assert_refused(root, command, "nosuch")


@pytest.mark.parametrize("command", [RENDER, SCRIPT], ids=["probe render", "equivalence script"])
def test_the_dialect_is_checked_before_the_model_is_read(root: Path, command: list[str]) -> None:
    (root / "factmodel.yaml").write_text("{ not yaml", encoding="utf-8")
    _assert_refused(root, command, "nosuch")


@pytest.mark.parametrize("value", ["tsql", "", " postgres", "postgres, version=16"])
@pytest.mark.parametrize(
    ("command", "script"),
    [
        (RENDER, "probes/scripts/chinook-sqlite"),
        (SCRIPT, "equivalence/scripts/customer-purchases"),
    ],
    ids=["probe render", "equivalence script"],
)
def test_a_value_sqlglot_takes_still_writes_its_script(
    root: Path, command: list[str], script: str, value: str
) -> None:
    written = root / f"{script}.{value}.sh"
    assert not written.exists()
    result = CliRunner().invoke(app, [*command, "--dialect", value, "--root", str(root)])
    assert result.exit_code == 0, result.output
    assert written.is_file()
