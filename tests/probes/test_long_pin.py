"""A pin has no limit of length, and its record holds it as the header does also when it is longer
than a line and holds characters that YAML writes as escapes, so a second intake of the same
results file writes nothing (D-045 item 2)."""

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.io.yaml_strict import load, loads
from factmodel.probes.intake import _dump

ROOT = Path(__file__).resolve().parents[2]
CHINOOK = ROOT / "examples" / "chinook"
RESULTS = CHINOOK / "probes" / "results" / "chinook-sqlite@2026-10-23.jsonl"
RECORD = Path("evidence") / "probes" / "fan-out-album-to-artist@2026-10-23_2.yaml"
TAIL = "d e@2026-10-23"
runner = CliRunner()


def _tree(root: Path) -> dict[Path, bytes]:
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    "pin",
    [
        pytest.param("s" + "\x01" * 1023 + TAIL, id="control-character"),
        pytest.param("s" + "\ufeff" * 682 + TAIL, id="byte-order-mark"),
        pytest.param("s" + "\t" * 2046 + TAIL, id="tabs"),
        pytest.param("s" + "\x7f" * 1023 + TAIL, id="delete"),
        pytest.param("s" + "a" * 4092 + "\t" + TAIL, id="one-tab"),
        pytest.param("s" + "\x85" * 2046 + TAIL, id="next-line"),
        # the controls: these were read back as written before
        pytest.param("s" + "\x01" * 1022 + TAIL, id="control-one-character-less"),
        pytest.param("s" + "a" * 5000 + TAIL, id="control-letters"),
        pytest.param("s" + "\x01" * 1023 + "de@2026-10-23", id="control-no-space"),
        pytest.param("sqlite:other@2026-10-23", id="control-short"),
    ],
)
def test_the_record_holds_a_long_pin_and_a_second_intake_writes_nothing(
    tmp_path: Path, pin: str
) -> None:
    root = tmp_path / "chinook"
    shutil.copytree(CHINOOK, root)
    header, first = RESULTS.read_text(encoding="utf-8").splitlines()[:2]
    results = tmp_path / "results.jsonl"
    text = json.dumps({**json.loads(header), "pin": pin}) + "\n" + first + "\n"
    results.write_text(text, encoding="utf-8")
    command = ["probe", "intake", str(results), "--root", str(root)]

    before = _tree(root)
    out = runner.invoke(app, command)
    assert out.exit_code == 0, out.output
    after = _tree(root)
    assert after.keys() - before.keys() == {RECORD}
    # compared outside the assert: pytest takes minutes to show how two such texts differ
    same = load(root / RECORD).data["records"][0]["pin"] == pin
    assert same

    again = runner.invoke(app, command)
    assert again.exit_code == 0, again.output
    assert "0 files written" in again.output
    assert _tree(root) == after
    check = runner.invoke(app, ["check", "--root", str(root)])
    assert check.exit_code == 0, check.output


@pytest.mark.parametrize("character", ["\x01", "\t", "\x7f", "\x85", "\u2028", "\ufeff", "\\", '"'])
@pytest.mark.parametrize("length", [1500, 4090, 4096, 9000, 20000])
def test_a_text_of_any_length_reads_back_as_written(character: str, length: int) -> None:
    for pin in (
        "s" + character * length + TAIL,
        "s" + "a" * length + character + TAIL,
        "s" + f"{character} a" * (length // 3) + TAIL,
    ):
        same = loads(_dump({"pin": pin}, wide=True), "record").data["pin"] == pin
        assert same
