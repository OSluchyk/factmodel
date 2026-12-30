"""A pin that holds U+0085 (next line) is legal, and its record holds it as the header does, so a
second intake of the same results file writes nothing (D-045 item 2)."""

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.io.yaml_strict import load

ROOT = Path(__file__).resolve().parents[2]
CHINOOK = ROOT / "examples" / "chinook"
RESULTS = CHINOOK / "probes" / "results" / "chinook-sqlite@2026-10-23.jsonl"
RECORD = Path("evidence") / "probes" / "fan-out-album-to-artist@2026-10-23_2.yaml"
runner = CliRunner()


def _tree(root: Path) -> dict[Path, bytes]:
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    "pin",
    [
        "sqlite:a\x85b@2026-10-23",
        "sqlite:a\x85\x85b@2026-10-23",
        # the controls: these were read back as written before
        "sqlite:other@2026-10-23",
        "sqlite:a: b\x85 'c' \"d\" \\ e@2026-10-23",
        "sqlite:a \x85b@2026-10-23",
        "sqlite:a\u2028b@2026-10-23",
        "sqlite:a\u00a0b@2026-10-23",
    ],
)
def test_the_record_holds_the_pin_and_a_second_intake_writes_nothing(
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
    assert load(root / RECORD).data["records"][0]["pin"] == pin

    again = runner.invoke(app, command)
    assert again.exit_code == 0, again.output
    assert "0 files written" in again.output
    assert _tree(root) == after
    check = runner.invoke(app, ["check", "--root", str(root)])
    assert check.exit_code == 0, check.output


def test_a_record_without_a_next_line_is_written_as_before(tmp_path: Path) -> None:
    root = tmp_path / "chinook"
    shutil.copytree(CHINOOK, root)
    before = _tree(root)
    out = runner.invoke(app, ["probe", "intake", str(RESULTS), "--root", str(root)])
    assert out.exit_code == 0, out.output
    assert "0 files written" in out.output
    assert _tree(root) == before
