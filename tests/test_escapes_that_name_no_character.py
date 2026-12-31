r"""An escape in a double-quoted YAML text that names no character, such as ``"\UFFFFFFFF"``.

Python refuses it with an error that depends on its version: above ``\U7FFFFFFF`` Python 3.12 has
an OverflowError where later versions have a ValueError. Each one is a file that does not read, so
these tests prove the most on Python 3.12.
"""

import shutil
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.io import yaml_strict
from factmodel.io.yaml_strict import NotReadError, YamlLoadError, loads

CHINOOK = Path(__file__).parents[1] / "examples" / "chinook"
ADDED = "physical/entities/zz.yaml"
HINT = "check the file is valid YAML"
NO_CHARACTER = {
    "the last value": 'zz: "\\UFFFFFFFF"\n',
    "the first value above 7FFFFFFF": 'zz: "\\U80000000"\n',
    "a key": '"\\UFFFFFFFF": 1\n',
    "in a list": 'a: 1\nb:\n  - "x\\U80000000y"\n',
    "7FFFFFFF": 'zz: "\\U7FFFFFFF"\n',
    "the first value above the last character": 'zz: "\\U00110000"\n',
}
EVERY_FORM = pytest.mark.parametrize("text", list(NO_CHARACTER.values()), ids=list(NO_CHARACTER))
COMMANDS = (["status"], ["project"], ["lookup", "--entity", "Album"])


@pytest.fixture
def root(tmp_path: Path) -> Path:
    shutil.copytree(CHINOOK, tmp_path / "model")
    return tmp_path / "model"


def _run(root: Path, *command: str) -> Result:
    result = CliRunner().invoke(app, [*command, "--root", str(root)])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    assert "Traceback" not in result.output
    return result


@EVERY_FORM
def test_the_loader_says_it_as_a_file_that_does_not_read(text: str) -> None:
    with pytest.raises(NotReadError) as caught:
        loads(text, "f.yaml")
    assert str(caught.value).startswith("f.yaml:1:1: a value cannot be read: ")
    assert caught.value.hint == HINT


@EVERY_FORM
def test_the_gate_names_the_file(root: Path, text: str) -> None:
    (root / ADDED).write_text(text, encoding="utf-8")
    result = _run(root, "check")
    assert result.exit_code == 1 and result.stderr == ""
    out = result.stdout.splitlines()
    found = out[out.index("FAIL  yaml (1)") + 1].strip()
    assert found.startswith(f"{ADDED}:") and found.endswith(f"[yaml] (fix: {HINT})")
    assert out[-1] == "gate: fail"


@EVERY_FORM
@pytest.mark.parametrize("command", COMMANDS, ids=" ".join)
def test_a_command_stops_with_one_line_that_names_the_file(
    root: Path, command: list[str], text: str
) -> None:
    (root / ADDED).write_text(text, encoding="utf-8")
    result = _run(root, *command)
    assert result.exit_code == 1 and result.stdout == ""
    (line,) = result.stderr.splitlines()
    assert line.startswith(f"the model file {ADDED} does not read: ")
    assert line.endswith("; nothing is done, run fact check after the fix")


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ('zz: "\\U0010FFFF"\n', "\U0010ffff"),
        ("zz: '\\UFFFFFFFF'\n", "\\UFFFFFFFF"),
        ("zz: \\UFFFFFFFF\n", "\\UFFFFFFFF"),
        ('zz: "\\uD800"\n', "\ud800"),
    ],
    ids=["the last character", "single quotes", "no quotes", "half of a pair"],
)
def test_a_text_that_reads_keeps_its_value(text: str, value: str) -> None:
    assert loads(text).data == {"zz": value}


def test_an_escape_that_is_too_short_keeps_its_place() -> None:
    with pytest.raises(YamlLoadError) as caught:
        loads('zz: "\\UFFFF"\n', "f.yaml")
    assert not isinstance(caught.value, NotReadError)
    assert (caught.value.line, caught.value.column) == (1, 8)


@pytest.mark.parametrize("stop", [KeyboardInterrupt, MemoryError])
def test_an_error_that_is_not_about_the_text_passes_through(
    stop: type[BaseException], monkeypatch: pytest.MonkeyPatch
) -> None:
    def stops(node: object) -> None:
        raise stop

    monkeypatch.setattr(yaml_strict, "plain", stops)
    with pytest.raises(stop):
        loads("a: 1\n")
