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
    "after a line that is not JSON": b"not json\n\xff\n",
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


@pytest.mark.parametrize(
    "argument",
    [
        "r.jsonl",
        "./r.jsonl",
        "./folder//r.jsonl",
        "folder/../r.jsonl",
        "a name \u0444\u0430\u0439\u043b.jsonl",
        "a: b.jsonl",
        "Traceback.jsonl",
        "UnicodeDecodeError.jsonl",
        "line\nfeed.jsonl",
        "carriage\rreturn.jsonl",
    ],
    ids=ascii,
)
def test_the_file_is_named_as_the_message_on_json_names_it(
    model: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argument: str
) -> None:
    root = tmp_path / "model"
    shutil.copytree(model, root)
    before = _files(root)
    (tmp_path / "folder").mkdir()
    monkeypatch.chdir(tmp_path)

    def message(content: bytes) -> str:
        Path(argument).write_bytes(content)
        done = CliRunner().invoke(app, ["probe", "intake", "--root", str(root), argument])
        assert done.exit_code == 1
        assert done.stdout == ""
        return done.stderr

    not_json = ": line 1 is not JSON\n"
    control = message(b"not json\n")
    assert control.endswith(not_json)
    named = control.removesuffix(not_json)
    assert message(b"\xff") == f"{named}: not UTF-8 text, so not a results file\n"
    assert _files(root) == before


def test_a_model_that_does_not_load_is_reported_before_the_results_file(
    model: Path, tmp_path: Path
) -> None:
    root = tmp_path / "model"
    shutil.copytree(model, root)
    next((root / "physical" / "entities").glob("*.yaml")).write_bytes(b"")
    results = tmp_path / "r.jsonl"
    results.write_bytes(b"\xff")
    done = CliRunner().invoke(app, ["probe", "intake", "--root", str(root), str(results)])
    assert done.exit_code == 1
    assert "UTF-8" not in done.stderr
    assert "physical/entities/" in done.stderr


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
