"""``fact probe render`` and ``fact equivalence script`` refuse a ``--dialect`` that sqlglot does
not know: one line, exit 2, no file. The dialect of a source is in
``tests/adapters/test_unknown_dialect.py``."""

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from factmodel.cli import app

CHINOOK = Path(__file__).resolve().parents[1] / "examples" / "chinook"
RENDER = ["probe", "render"]
SCRIPT = ["equivalence", "script", "--layer", "customer-purchases"]
RENDERED = "probes/scripts/chinook-sqlite"
COMPARED = "equivalence/scripts/customer-purchases"
INTERFACE = "consumers/filter-sql/compile.py"
BOTH = pytest.mark.parametrize(
    "command", [RENDER, SCRIPT], ids=["probe render", "equivalence script"]
)
NOT_KNOWN = [
    "nosuch",
    "postgresql",
    "POSTGRES",
    "../x",
    "postgres, foo=bar",
    "postgres, normalization_strategy = nosuch",
    "nosuch, normalization_strategy = lowercase",
    # sqlglot raises an AttributeError for these three, and a TypeError for the last
    "postgres, normalization_strategy",
    "postgres, normalization_strategy=true",
    "postgres, normalization_strategy=1",
    "postgres, self=x",
]
REGISTERS = """

from sqlglot.dialects.postgres import Postgres


class Shopdb(Postgres):
    pass
"""

_watched: Path | None = None
_written: list[tuple[str, str]] = []
_CHANGES = {
    *("os.mkdir", "os.remove", "os.rename", "os.rmdir", "os.chmod"),
    *("os.link", "os.symlink", "os.truncate", "os.utime"),
}


def _audit(event: str, args: tuple[object, ...]) -> None:
    if _watched is None:
        return
    if event == "open":
        flags = args[2]
        if not isinstance(flags, int) or not flags & (os.O_CREAT | os.O_RDWR | os.O_WRONLY):
            return
    elif event not in _CHANGES:
        return
    for name in args[:2]:
        if isinstance(name, str | bytes):
            path = Path(os.fsdecode(name)).absolute()
            if path.is_relative_to(_watched) and "__pycache__" not in path.parts:
                _written.append((event, str(path)))


@pytest.fixture(scope="module", autouse=True)
def _hook() -> None:
    sys.addaudithook(_audit)  # cannot be taken off; it does nothing while no folder is watched


@pytest.fixture
def root(tmp_path: Path) -> Iterator[Path]:
    global _watched
    yield Path(shutil.copytree(CHINOOK, tmp_path / "chinook")).resolve()
    _watched = None


def _invoke(root: Path, command: list[str], value: str) -> Result:
    """Run the command; ``_written`` then holds each change it made under ``root``, also of a
    file it removed again. The caches of the interpreter are left out."""
    global _watched
    _written.clear()
    _watched = root
    try:
        return CliRunner().invoke(app, [*command, "--dialect", value, "--root", str(root)])
    finally:
        _watched = None


def _assert_refused(root: Path, command: list[str], value: str) -> None:
    result = _invoke(root, command, value)
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    line = f"dialect {value!r} is not one sqlglot knows; give --dialect one it does"
    assert result.stderr == f"{line}\n"
    assert result.stdout == ""
    assert _written == []


@BOTH
@pytest.mark.parametrize("value", NOT_KNOWN)
def test_a_dialect_that_is_not_known_is_one_line_and_no_file(
    root: Path, command: list[str], value: str
) -> None:
    _assert_refused(root, command, value)


@pytest.mark.parametrize(
    ("command", "script"), [(RENDER, RENDERED), (SCRIPT, COMPARED)], ids=["render", "script"]
)
def test_a_script_that_is_there_is_left_alone(root: Path, command: list[str], script: str) -> None:
    saved = root / f"{script}.nosuch.sh"
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text("keep\n", encoding="utf-8")
    _assert_refused(root, command, "nosuch")
    assert saved.read_text(encoding="utf-8") == "keep\n"


def test_probe_render_checks_the_dialect_before_it_reads_the_model(root: Path) -> None:
    (root / "factmodel.yaml").write_text("{ not yaml", encoding="utf-8")
    _assert_refused(root, RENDER, "nosuch")


@pytest.mark.parametrize("source", ["nosource", "chinook-pg"])
def test_probe_render_checks_the_dialect_when_the_source_has_no_probe(
    root: Path, source: str
) -> None:
    _assert_refused(root, [*RENDER, "--source", source], "nosuch")


@pytest.mark.parametrize("probes", ["none", "all excluded"])
def test_probe_render_checks_the_dialect_when_it_has_no_sql_to_write(
    root: Path, probes: str
) -> None:
    for path in (root / "probes").glob("*.yaml"):
        if probes == "none":
            path.unlink()
        else:
            with path.open("a", encoding="utf-8") as file:
                file.write("\nunsupported_on_dialect: [nosuch]\n")
    _assert_refused(root, RENDER, "nosuch")


def test_equivalence_script_checks_the_dialect_when_the_corpus_is_empty(
    root: Path, tmp_path: Path
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    _assert_refused(root, [*SCRIPT, "--corpus", str(empty)], "nosuch")


def test_equivalence_script_checks_the_dialect_when_no_reference_parses(
    root: Path, tmp_path: Path
) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "one.yaml").write_text(
        "id: one\nrequest: {ask: value}\nreference: SELECT FROM WHERE ((\nmode: same_rows\n",
        encoding="utf-8",
    )
    command = [*SCRIPT, "--corpus", str(corpus)]
    assert _invoke(root, command, "sqlite").exit_code == 0
    _assert_refused(root, command, "nosuch")


@pytest.mark.parametrize("case", ["layer", "corpus", "model"])
def test_an_error_of_the_setup_is_said_before_the_dialect(root: Path, case: str) -> None:
    command = SCRIPT
    if case == "layer":
        command = ["equivalence", "script", "--layer", "nolayer"]
    elif case == "corpus":
        command = [*SCRIPT, "--corpus", "nofolder"]
    else:
        (root / "factmodel.yaml").write_text("{ not yaml", encoding="utf-8")
    known = _invoke(root, command, "sqlite")
    result = _invoke(root, command, "nosuch")
    assert result.exit_code == known.exit_code == 1
    assert result.output == known.output != ""
    assert "--dialect" not in result.output


@pytest.mark.parametrize("error", [TypeError, ValueError, AttributeError])
def test_an_error_of_the_consumer_is_not_taken_for_the_dialect(
    root: Path, error: type[Exception]
) -> None:
    (root / INTERFACE).write_text(f"raise {error.__name__}('of the consumer')\n", encoding="utf-8")
    result = _invoke(root, SCRIPT, "nosuch")
    assert result.exit_code == 1
    assert type(result.exception) is error
    assert str(result.exception) == "of the consumer"
    assert result.output == ""


def test_a_dialect_the_consumer_registers_is_known(root: Path) -> None:
    """In a process of its own: a class that one test registers stays known to the next."""
    with (root / INTERFACE).open("a", encoding="utf-8") as file:
        file.write(REGISTERS)
    code = (
        "import sys\nfrom sqlglot import Dialect\nfrom factmodel.cli import app\n"
        "assert Dialect.get('shopdb') is None\napp(sys.argv[1:])\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, *SCRIPT, "--dialect", "shopdb", "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode, done.stderr) == (0, "")
    assert done.stdout == f"{COMPARED}.shopdb.sh\n"
    text = (root / f"{COMPARED}.shopdb.sh").read_text(encoding="utf-8")
    assert text.count("\nrun_item ") == 29
    assert text.count("\nrun_reference ") == 31


@pytest.mark.parametrize(
    "value", ["tsql", "", " postgres", "postgres, normalization_strategy=lowercase"]
)
@pytest.mark.parametrize(
    ("command", "script"), [(RENDER, RENDERED), (SCRIPT, COMPARED)], ids=["render", "script"]
)
def test_a_value_sqlglot_takes_still_writes_its_script(
    root: Path, command: list[str], script: str, value: str
) -> None:
    written = root / f"{script}.{value}.sh"
    assert not written.exists()
    result = _invoke(root, command, value)
    assert result.exit_code == 0, result.output
    assert written.is_file()
    assert any(path == str(written) for _, path in _written)  # the trace sees a write
