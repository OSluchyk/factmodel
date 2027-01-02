"""Only a line feed, a carriage return or the pair of them ends a line of a results file.

JSON allows U+0085, U+2028 and U+2029 as themselves inside a text (RFC 8259, section 7), and the
only whitespace it allows between values is the space, the tab and these line ends (section 2).
"""

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from tests.probes.helpers import EXPECTED, build_model

HEADER = {
    "source": "shop",
    "pin": "sqlite:shop@2026-10-23",
    "environment": "local",
    "data_quality": "synthetic",
    "ran_on": "2026-10-23",
}
PROBES = ["row-count-customer", "row-count-order", "fan-out-order-to-customer"]
ROWS = [HEADER, *({"probe": probe, "measurement": EXPECTED[probe]} for probe in PROBES)]
LINES = [json.dumps(row) for row in ROWS]

IN_A_TEXT = ["\x85", "\u2028", "\u2029"]
CONTROL = ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e"]

Outcome = tuple[int, str, str, dict[Path, bytes]]


@pytest.fixture(scope="module")
def model(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A small model with its probes and no result; a test takes a copy."""
    root = build_model(tmp_path_factory.mktemp("line-ends"))
    assert CliRunner().invoke(app, ["probe", "generate", "--root", str(root)]).exit_code == 0
    return root


def _name(char: str) -> str:
    return f"U+{ord(char):04X}"


def _intake(model: Path, tmp_path: Path, content: str) -> Outcome:
    """Exit code, output, error output and changed files of an intake on a fresh model."""
    root = tmp_path / "model"
    shutil.rmtree(root, ignore_errors=True)
    shutil.copytree(model, root)
    before = _files(root)
    results = tmp_path / "r.jsonl"
    results.write_bytes(content.encode())
    done = CliRunner().invoke(app, ["probe", "intake", "--root", str(root), str(results)])
    after = _files(root)
    assert before.keys() <= after.keys()
    changed = {path: data for path, data in after.items() if before.get(path) != data}
    return done.exit_code, done.stdout, done.stderr, changed


def _files(root: Path) -> dict[Path, bytes]:
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _with(char: str, where: str, *, escaped: bool) -> str:
    """The results file with the character in the pin of the header or in an error text."""
    header, first = ROWS[:2]
    if where == "pin":
        header = {**HEADER, "pin": f"sqlite:shop{char}@2026-10-23"}
    else:
        first = {"probe": PROBES[0], "error": f"lost{char}connection"}
    changed = [json.dumps(row, ensure_ascii=escaped) for row in (header, first)]
    content = "\n".join([*changed, *LINES[2:], ""])
    assert (char in content) is not escaped
    return content


def _assert_not_json(outcome: Outcome) -> None:
    code, _, error, changed = outcome
    assert code == 1
    assert error.count("\n") == 1
    assert "r.jsonl: " in error
    assert error.endswith(" is not JSON\n")
    assert changed == {}


@pytest.mark.parametrize("where", ["pin", "error"])
@pytest.mark.parametrize("char", [*IN_A_TEXT, "\xa0"], ids=_name)
def test_a_separator_inside_a_text_is_taken_as_its_escape(
    model: Path, tmp_path: Path, char: str, where: str
) -> None:
    escaped = _intake(model, tmp_path, _with(char, where, escaped=True))
    assert escaped[0] == 0
    assert _intake(model, tmp_path, _with(char, where, escaped=False)) == escaped


@pytest.mark.parametrize("char", [*CONTROL, *IN_A_TEXT], ids=_name)
def test_a_separator_between_values_ends_no_line(model: Path, tmp_path: Path, char: str) -> None:
    _assert_not_json(_intake(model, tmp_path, "\n".join([LINES[0] + char, *LINES[1:], ""])))


@pytest.mark.parametrize("char", CONTROL, ids=_name)
def test_a_control_character_inside_a_text_stays_refused(
    model: Path, tmp_path: Path, char: str
) -> None:
    content = _with("\xa0", "error", escaped=False).replace("\xa0", char)
    _assert_not_json(_intake(model, tmp_path, content))


@pytest.mark.parametrize(
    "content",
    [
        "\r\n".join([*LINES, ""]),
        "\r".join([*LINES, ""]),
        "\n\n".join([*LINES, ""]),
        "\n".join(LINES),
    ],
    ids=["CR LF", "CR", "blank lines", "no end at the end"],
)
def test_each_line_end_is_taken_as_a_line_feed(model: Path, tmp_path: Path, content: str) -> None:
    line_feed = _intake(model, tmp_path, "\n".join([*LINES, ""]))
    assert line_feed[0] == 0
    assert "3 in range, 0 out of range, 0 failed, 0 rejected" in line_feed[1]
    assert line_feed[3]
    assert _intake(model, tmp_path, content) == line_feed
