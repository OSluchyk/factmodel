"""Only a line feed, a carriage return or the pair of them ends a line of the results file in
which ``fact probe run`` looks for the counts of an earlier run (D-044).

JSON allows U+0085, U+2028 and U+2029 as themselves inside a text (RFC 8259, section 7), and the
only whitespace it allows between values is the space, the tab and these line ends (section 2).
"""

import json
import shutil
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from tests.probes.helpers import EXPECTED, build_model, create_sqlite

DAY = "2026-10-23"
FILE = Path("probes", "results", f"shop@{DAY}.jsonl")
FAILED = sorted(p for p in EXPECTED if "customer-version" in p)

IN_A_TEXT = ["\x85", "\u2028", "\u2029"]
CONTROL = ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e"]

Outcome = tuple[int, str, str, bytes]


def _name(char: str) -> str:
    return f"U+{ord(char):04X}"


def _probe(command: str, root: Path, *more: str) -> tuple[int, str, str]:
    done = CliRunner().invoke(app, ["probe", command, "--root", str(root), *more])
    return done.exit_code, done.stdout, done.stderr


@pytest.fixture(scope="module")
def shop(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A folder with a model, the results file of the day, and a database that has since lost
    the table of three probes; a test takes a copy."""
    folder = tmp_path_factory.mktemp("line-ends-of-the-day")
    root = build_model(folder)
    dsn = create_sqlite(folder / "shop.db")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("FACT_TEST_SHOP_DSN", dsn)
        assert _probe("generate", root)[0] == 0
        assert _probe("run", root, "--source", "shop", "--date", DAY)[0] == 0
    with sqlite3.connect(folder / "shop.db") as conn:
        conn.execute('DROP TABLE "CustomerVersion"')
    return root


def _again(shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str) -> Outcome:
    """What a run says when the file of the day holds the content, and the file after it."""
    root = tmp_path / "model"
    shutil.rmtree(root, ignore_errors=True)
    shutil.copytree(shop, root)
    (root / FILE).write_bytes(content.encode(errors="surrogateescape"))
    monkeypatch.setenv("FACT_TEST_SHOP_DSN", f"sqlite:///{shop.parent / 'shop.db'}")
    said = _probe("run", root, "--source", "shop", "--date", DAY)
    return *said, (root / FILE).read_bytes()


def _lines(shop: Path, note: str = "", *, escaped: bool = True, after: str = "") -> list[str]:
    """The lines of the day, with a note in, or a text after, each line of a probe that fails."""
    lines = []
    for line in (shop / FILE).read_text(encoding="utf-8").split("\n")[:-1]:
        row = json.loads(line)
        if row.get("probe") in FAILED:
            if note:
                row["note"] = f"a{note}b"
            line = json.dumps(row, ensure_ascii=escaped) + after
        lines.append(line)
    return lines


def _content(lines: list[str], end: str = "\n") -> str:
    return "".join(line + end for line in lines)


def _assert_kept(outcome: Outcome, content: str) -> None:
    code, out, error, after = outcome
    assert (code, out) == (1, "")
    assert error.split("\n")[1:-1] == [f"  failed {p}: its count is kept" for p in FAILED]
    assert after == content.encode(errors="surrogateescape")


def _assert_replaced(outcome: Outcome) -> None:
    code, out, error, after = outcome
    assert code == 1
    assert out == f"{len(EXPECTED)} probes run, {len(FAILED)} failed: {FILE.as_posix()}\n"
    assert error == "".join(f"  failed {probe}\n" for probe in FAILED)
    rows = [json.loads(line) for line in after.decode().split("\n")[1:-1]]
    assert sorted(row["probe"] for row in rows if "error" in row) == FAILED


@pytest.mark.parametrize("char", [*IN_A_TEXT, "\xa0"], ids=_name)
def test_a_separator_inside_a_text_is_read_as_its_escape(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, char: str
) -> None:
    escaped = _content(_lines(shop, char))
    itself = _content(_lines(shop, char, escaped=False))
    assert char not in escaped and itself.count(char) == len(FAILED)
    of_escaped = _again(shop, tmp_path, monkeypatch, escaped)
    of_itself = _again(shop, tmp_path, monkeypatch, itself)
    _assert_kept(of_escaped, escaped)
    _assert_kept(of_itself, itself)
    assert of_itself[:3] == of_escaped[:3]


@pytest.mark.parametrize("char", [*CONTROL, *IN_A_TEXT], ids=_name)
def test_a_line_with_a_separator_after_its_object_is_no_count(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, char: str
) -> None:
    content = _content(_lines(shop, after=char))
    _assert_replaced(_again(shop, tmp_path, monkeypatch, content))


@pytest.mark.parametrize("char", CONTROL, ids=_name)
def test_a_line_with_a_control_character_inside_a_text_is_no_count(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, char: str
) -> None:
    content = _content(_lines(shop, "\xa0", escaped=False)).replace("\xa0", char)
    _assert_replaced(_again(shop, tmp_path, monkeypatch, content))


@pytest.mark.parametrize(
    "end", ["\n", "\r\n", "\r", "\n\n"], ids=["LF", "CR LF", "CR", "blank lines"]
)
def test_each_line_end_keeps_the_counts(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    content = _content(_lines(shop), end)
    _assert_kept(_again(shop, tmp_path, monkeypatch, content), content)


def test_a_line_that_is_no_utf_8_text_takes_no_count_of_another_line(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = _content(["\udcff", *_lines(shop)])
    _assert_kept(_again(shop, tmp_path, monkeypatch, content), content)
