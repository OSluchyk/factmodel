"""Only a line feed, a carriage return or the pair of them ends a line of a file of kept answers.

JSON allows U+0085, U+2028 and U+2029 as themselves inside a text (RFC 8259, section 7), and the
only whitespace it allows between values is the space, the tab and these line ends (section 2).
"""

import importlib.util
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from tests.bench import stub

IN_A_TEXT = ["\x85", "\u2028", "\u2029"]
CONTROL = ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e"]
ROWS = [json.loads(line) for line in stub.KEPT.read_text(encoding="utf-8").split("\n") if line]

Outcome = tuple[int, str, str, dict[Path, bytes]]
Replay = Callable[[str], Outcome]


def _name(char: str) -> str:
    return f"U+{ord(char):04X}"


@pytest.fixture(scope="module")
def db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("line-ends") / "chinook.db"
    seed = stub.ROOT / "seed" / "seed.py"
    spec = importlib.util.spec_from_file_location("chinook_seed_line_ends", seed)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.load_sqlite(path)
    return path


@pytest.fixture
def replay(db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Replay:
    """Exit code, output, error output and written files of a replay of the content."""
    monkeypatch.setenv("FACT_DSN_CHINOOK_SQLITE", f"sqlite:///{db}")
    folders = iter(tmp_path / name for name in ("first", "second"))

    def run(content: str) -> Outcome:
        folder = next(folders)
        folder.mkdir()
        kept, out = folder / "answers.jsonl", folder / "out"
        kept.write_bytes(content.encode())
        args = ["--root", str(stub.ROOT), "--layer", stub.LAYER, "--date", "2026-12-23"]
        args += ["--out", str(out), "--model", ROWS[0]["model"], "--replay", str(kept)]
        done = CliRunner().invoke(app, ["bench", *args])
        files = {p.relative_to(out): p.read_bytes() for p in out.rglob("*") if p.is_file()}
        said = (text.replace(str(folder), "") for text in (done.stdout, done.stderr))
        return done.exit_code, *said, files

    return run


def _lines(char: str = "", *, escaped: bool = True) -> list[str]:
    """The kept answers, with the character in the SQL of the first."""
    first = {**ROWS[0], "sql": f"SELECT 'a{char}b' AS value"}
    return [json.dumps(row, ensure_ascii=escaped) for row in (first, *ROWS[1:])]


def _content(lines: list[str], end: str = "\n") -> str:
    return "".join(line + end for line in lines)


def _assert_no_answer(outcome: Outcome, line: int) -> None:
    code, out, error, files = outcome
    assert (code, out, files) == (2, "", {})
    assert f"answers.jsonl, line {line}: not an answer" in error


@pytest.mark.parametrize("char", [*IN_A_TEXT, "\xa0"], ids=_name)
def test_a_separator_inside_a_text_is_read_as_its_escape(replay: Replay, char: str) -> None:
    itself = _content(_lines(char, escaped=False))
    assert char in itself
    of_escaped = replay(_content(_lines(char)))
    assert of_escaped[0] == 0 and of_escaped[3]
    assert replay(itself) == of_escaped


@pytest.mark.parametrize("char", ["", *IN_A_TEXT], ids=["none", *map(_name, IN_A_TEXT)])
def test_a_separator_inside_a_text_does_not_move_the_number_of_a_line(
    replay: Replay, char: str
) -> None:
    first, _, *rest = _lines(char, escaped=False)
    _assert_no_answer(replay(_content([first, "[1]", *rest])), 2)


@pytest.mark.parametrize("char", [*CONTROL, *IN_A_TEXT], ids=_name)
def test_a_separator_between_values_ends_no_line_and_is_no_blank(replay: Replay, char: str) -> None:
    first, *rest = _lines()
    _assert_no_answer(replay(_content([first + char, *rest])), 1)
    _assert_no_answer(replay(_content([first, char, *rest])), 2)


@pytest.mark.parametrize("char", CONTROL, ids=_name)
def test_a_control_character_inside_a_text_stays_refused(replay: Replay, char: str) -> None:
    content = _content(_lines("\xa0", escaped=False)).replace("\xa0", char)
    _assert_no_answer(replay(content), 1)


@pytest.mark.parametrize(
    "end",
    ["\r\n", "\r", "\n\n", "\n \t\n", "\n\xa0\n"],
    ids=["CR LF", "CR", "empty", "tab", "nbsp"],
)
def test_each_line_end_and_a_blank_line_are_read_as_a_line_feed(replay: Replay, end: str) -> None:
    line_feed = replay(_content(_lines()))
    assert line_feed[0] == 0 and line_feed[3]
    assert replay(_content(_lines(), end)) == line_feed
