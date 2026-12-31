"""``fact equivalence run --results`` on a file with a line it cannot use: one message with the
file and the line, and nothing written. A row count of any size is a count."""

import json
import re
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from factmodel.cli import app
from factmodel.equivalence import harness
from factmodel.model.loader import load_model

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "chinook"
LAYER = "customer-purchases"
ITEM = "customers-active-by-country-2024"
REPORT = Path("generated") / f"equivalence-{LAYER}.md"
DAY = "2026-12-28"
BIG = "1" + "0" * 309  # a whole number that a float cannot hold
NEW_COUNTS = (*harness.UNMATCHED, harness.UNTOLD)
LONG = "1" + "0" * 5000  # more digits than Python reads
CUT = b'{"item": '
READ = json.dumps({"reference": ITEM, "measurement": {"reference_values": 1}}).encode()
runner = CliRunner()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return Path(shutil.copytree(EXAMPLE, tmp_path / "chinook"))


def _stamp(root: Path) -> bytes:
    text = harness.script(root, load_model(root), LAYER, "sqlite")
    found = re.search(r'\{"fingerprint".*\}', text)
    assert found is not None
    return found.group().encode()


def _run(root: Path, content: bytes) -> Result:
    results = root.parent / "r.jsonl"
    results.write_bytes(content)
    args = ["equivalence", "run", "--layer", LAYER, "--results", str(results)]
    return runner.invoke(app, [*args, "--root", str(root), "--date", DAY])


def _written(root: Path) -> list[bytes]:
    return [(root / path).read_bytes() for path in (REPORT, harness.LAST_RUN)]


def _refused(root: Path, content: bytes, message: str) -> None:
    before = _written(root)
    done = _run(root, content)
    assert isinstance(done.exception, SystemExit), repr(done.exception)
    assert done.exit_code == 1
    assert done.output == f"r.jsonl: {message}\n"
    assert _written(root) == before


def _counts(
    consumer_rows: str, reference_rows: str = "1", names: tuple[str, ...] = harness.OLD_COUNTS
) -> bytes:
    others = ", ".join(f'"{name}": 0' for name in names)
    return (
        f'{{"item": "{ITEM}", "measurement": {{"consumer_rows": {consumer_rows}, '
        f'"reference_rows": {reference_rows}, {others}}}}}'
    ).encode()


def _row(root: Path) -> str:
    lines = (root / REPORT).read_text(encoding="utf-8").splitlines()
    return next(line for line in lines if line.startswith(f"| {ITEM} "))


@pytest.mark.parametrize(
    ("line", "message"),
    [
        pytest.param(CUT, "is not JSON", id="cut"),
        pytest.param(b"Error: no such table", "is not JSON", id="shell message"),
        pytest.param(b"\xff", "is not UTF-8 text", id="not UTF-8"),
        pytest.param(b'{"item":[]}', "holds an item that is not an ID", id="item"),
        pytest.param(b'{"item":5}', "holds an item that is not an ID", id="item number"),
        pytest.param(b'{"reference":{}}', "holds a reference that is not an ID", id="reference"),
        pytest.param(
            f'{{"item": {LONG}}}'.encode(), "holds a number too long to read", id="long number"
        ),
        pytest.param(b"[" * 200_000, "is nested too deep to read", id="deep"),
    ],
)
def test_a_line_that_cannot_be_read_is_named(root: Path, line: bytes, message: str) -> None:
    _refused(root, _stamp(root) + b"\n\n" + line + b"\n", f"line 3 {message}")


def test_a_broken_first_line_is_named(root: Path) -> None:
    _refused(root, CUT + b"\n", "line 1 is not JSON")


@pytest.mark.parametrize("end", [b"\n", b"\r\n"])
def test_the_line_is_the_line_of_the_file(root: Path, end: bytes) -> None:
    content = end.join([_stamp(root), b"", b"", b"  ", CUT, b""])
    _refused(root, content, "line 5 is not JSON")


def test_a_line_separator_inside_a_text_ends_no_line(root: Path) -> None:
    note = '{"note": "a\u2028b\x85c"}'.encode()
    _refused(root, b"\n".join([_stamp(root), note, CUT]), "line 3 is not JSON")


@pytest.mark.parametrize(
    ("consumer_rows", "row"),
    [
        (BIG, f"fail | {BIG} vs 1 rows"),
        ("5", "fail | 5 vs 1 rows"),
        ("5.0", "fail | 5 vs 1 rows"),
        ("1e400", "error | no result"),
        ("true", "error | no result"),
        (f"-{BIG}", "error | no result"),
    ],
)
def test_a_row_count_of_any_size_is_a_count(root: Path, consumer_rows: str, row: str) -> None:
    # a line with a value that is no count is no result, whichever script wrote it
    names = harness.OLD_COUNTS if "no result" in row else NEW_COUNTS
    counts = _counts(consumer_rows, names=names)
    done = _run(root, b"\n".join([_stamp(root), b"", counts, READ, b""]))
    assert done.exception is None or isinstance(done.exception, SystemExit), repr(done.exception)
    assert _row(root) == f"| {ITEM} | same_rows | {row} |  |"


def test_equal_counts_of_any_size_pass(root: Path) -> None:
    _run(root, b"\n".join([_stamp(root), _counts(BIG, BIG, NEW_COUNTS), READ]))
    assert f"| pass | {BIG} vs {BIG} rows |" in _row(root)


def test_a_file_without_a_fingerprint_is_refused_as_before(root: Path) -> None:
    again = "write the script again with fact equivalence script and run it"
    for content in (b"", b"[1]\n", b'{"item": "x"}\n'):
        done = _run(root, content)
        assert done.exit_code == 1
        assert done.output == f"r.jsonl has no fingerprint line; {again}\n"


def test_a_line_that_is_no_result_is_skipped(root: Path) -> None:
    lines = [_stamp(root), _counts("5"), READ]
    first = _run(root, b"\n".join(lines))
    before = _written(root)
    second = _run(root, b"\n".join([*lines, b"[1]", b"7", b'{"other": 1}']))
    assert (second.exit_code, second.output) == (first.exit_code, first.output)
    assert _written(root) == before
