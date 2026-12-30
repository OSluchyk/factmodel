"""`fact probe intake` names a results file that is not UTF-8 text, and writes nothing."""

import json
import shutil
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.io.yaml_strict import load
from tests.probes.helpers import EXPECTED, build_model

HEADER = {
    "source": "shop",
    "pin": "sqlite:shop@2026-10-23",
    "environment": "local",
    "data_quality": "synthetic",
    "ran_on": "2026-10-23",
}
PROBES = ["row-count-customer", "row-count-order"]
MEASURED = [{"probe": probe, "measurement": EXPECTED[probe]} for probe in PROBES]
E_ACUTE = "\u00e9"


def _lines(*rows: object) -> bytes:
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode()


GOOD = _lines(HEADER, *MEASURED)
FAILED = {"probe": PROBES[0], "error": f"caf{E_ACUTE}"}

NOT_UTF8 = {
    "header": GOOD.replace(b'"sqlite:', b'"\xffsqlite:', 1),
    "later line": _lines(HEADER, MEASURED[0]) + b'{"probe": "\xff"}\n',
    "end of the last line": GOOD.removesuffix(b"\n") + b"\xff\n",
    "Latin-1": _lines(HEADER) + json.dumps(FAILED, ensure_ascii=False).encode("latin-1") + b"\n",
    "UTF-16": GOOD.decode().encode("utf-16"),
    "cut inside a character": GOOD + E_ACUTE.encode()[:1],
    "encoded surrogate": _lines(HEADER) + b'{"probe": "\xed\xa0\x80"}\n',
    "one byte": b"\xff",
}


@pytest.fixture(scope="module")
def model(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A small model with its probes and no result; a test takes a copy."""
    root = build_model(tmp_path_factory.mktemp("not-utf8"))
    assert CliRunner().invoke(app, ["probe", "generate", "--root", str(root)]).exit_code == 0
    return root


def _files(root: Path) -> dict[Path, bytes]:
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _intake(model: Path, tmp_path: Path, content: bytes) -> tuple[Result, Path, bool]:
    """The outcome of an intake on a fresh model, the results file, and whether a file of the
    model changed."""
    root = tmp_path / "model"
    shutil.copytree(model, root)
    before = _files(root)
    results = tmp_path / "r.jsonl"
    results.write_bytes(content)
    done = CliRunner().invoke(app, ["probe", "intake", "--root", str(root), str(results)])
    return done, results, _files(root) != before


@pytest.mark.parametrize("content", NOT_UTF8.values(), ids=NOT_UTF8.keys())
def test_a_results_file_that_is_not_utf8_is_named_and_nothing_is_written(
    model: Path, tmp_path: Path, content: bytes
) -> None:
    done, results, changed = _intake(model, tmp_path, content)
    assert done.exit_code == 1
    assert done.stdout == ""
    assert done.stderr == f"{results}: not UTF-8 text, so not a results file\n"
    assert not changed


def test_the_file_is_named_by_the_path_as_given(
    model: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "model"
    shutil.copytree(model, root)
    (tmp_path / "r.jsonl").write_bytes(NOT_UTF8["header"])
    monkeypatch.chdir(tmp_path)
    done = CliRunner().invoke(app, ["probe", "intake", "--root", str(root), "r.jsonl"])
    assert done.exit_code == 1
    assert done.stderr == "r.jsonl: not UTF-8 text, so not a results file\n"


def test_a_character_outside_ascii_is_read_as_utf8(model: Path, tmp_path: Path) -> None:
    pin = f"sqlite:caf{E_ACUTE}@2026-10-23"
    done, _, _ = _intake(model, tmp_path, _lines({**HEADER, "pin": pin}, FAILED, MEASURED[1]))
    assert done.exit_code == 0, done.output
    assert "1 in range, 0 out of range, 1 failed, 0 rejected" in done.stdout
    (record,) = (tmp_path / "model" / "evidence" / "probes").glob("*.yaml")
    assert load(record).data["records"][0]["pin"] == pin


def test_a_byte_order_mark_is_utf8_text_and_stays_refused_as_not_json(
    model: Path, tmp_path: Path
) -> None:
    done, results, changed = _intake(model, tmp_path, b"\xef\xbb\xbf" + GOOD)
    assert done.exit_code == 1
    assert done.stderr == f"{results}: line 1 is not JSON\n"
    assert not changed
