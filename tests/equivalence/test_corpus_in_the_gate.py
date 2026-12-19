"""The gate and the corpus of a reviewed layer: a corpus item that does not read is an issue, in
every form, and a corpus named by a pin is not opened, wherever it is and whatever state it is in.
"""

import os
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.equivalence import harness
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model
from tests.equivalence import test_harness as toy
from tests.gate.test_layers import _edit

runner = CliRunner()
CONSUMER = "semantic/employment/consumer.yaml"
BROKEN = {
    "not YAML": "{ this is not an item",
    "no item": '{"id": "x"}',
    "a list": "[1, 2]",
    "empty": "",
}


def _accepted(tmp_path: Path) -> tuple[Path, str]:
    root, url = toy._model(tmp_path)
    _edit(root, "status: draft", "status: reviewed")
    harness.write(root, toy._run(root, url))
    harness.accept(root, "employment")
    assert run_gate(root).passed
    return root, url


def _codes(root: Path) -> list[tuple[str, str]]:
    report = run_gate(root)
    return [(s.name, i.code) for s in report.stages for i in s.issues]


@pytest.mark.parametrize("form", BROKEN)
def test_a_corpus_item_that_does_not_read_is_an_issue(tmp_path: Path, form: str) -> None:
    root, url = _accepted(tmp_path)
    item = root / "semantic" / "employment" / "corpus" / "total-2024.yaml"
    item.write_text(BROKEN[form], encoding="utf-8")
    assert _codes(root) == [("layers", "stale_accepted")]
    message = next(i.message for s in run_gate(root).stages for i in s.issues)
    assert "does not read" in message and "total-2024.yaml" in message
    checked = runner.invoke(app, ["check", "--root", str(root)])
    assert checked.exit_code == 1 and isinstance(checked.exception, SystemExit)
    assert "does not read" in checked.output and checked.output.endswith("gate: fail\n")
    if form == "not YAML":
        assert "total-2024.yaml:1:" in message  # the place in the file
    os.environ["FACT_TEST_STATS_DSN"] = url
    try:
        run = runner.invoke(
            app, ["equivalence", "run", "--root", str(root), "--layer", "employment"]
        )
    finally:
        del os.environ["FACT_TEST_STATS_DSN"]
    assert run.exit_code == 1 and isinstance(run.exception, SystemExit), run.output
    assert "total-2024.yaml" in run.output and "Traceback" not in run.output


@pytest.fixture
def opened() -> Iterator[list[str]]:
    """Every path the process opens while the test runs."""
    paths: list[str] = []
    on = [True]

    def hook(event: str, args: tuple[object, ...]) -> None:
        if on[0] and event == "open" and isinstance(args[0], str | os.PathLike):
            paths.append(os.fspath(args[0]))

    sys.addaudithook(hook)
    yield paths
    on[0] = False  # an audit hook cannot be removed


@pytest.mark.parametrize("where", ["absolute", "relative"])
def test_the_gate_does_not_open_a_corpus_named_by_a_pin(
    tmp_path: Path, where: str, opened: list[str]
) -> None:
    root, url = toy._model(tmp_path)
    outside = tmp_path / "outside"
    shutil.move(root / "semantic" / "employment" / "corpus", outside)
    location = str(outside) if where == "absolute" else "../../../outside"
    pinned = f"  location: {location}\n  pin: questions@2026-11-30"
    _edit(root, "  location: corpus", pinned, CONSUMER)
    _edit(root, "status: draft", "status: reviewed")
    run = {"url": url, "source": "stats-db", "dialect": "sqlite", "ran_on": toy.DAY}
    model = load_model(root)
    harness.write(root, harness.run(root, model, "employment", corpus=outside, **run))
    assert harness.accept(root, "employment")
    item = sorted(outside.glob("total-*.yaml"))[0]
    text = item.read_text(encoding="utf-8")
    states = {
        "as run": lambda: None,
        "changed": lambda: item.write_text(text.replace("SUM(", "MAX("), encoding="utf-8"),
        "broken": lambda: item.write_text("{ this is not an item", encoding="utf-8"),
        "gone": lambda: shutil.rmtree(outside),
    }
    for state, change in states.items():
        change()
        opened.clear()
        assert _codes(root) == [], state
        assert not [p for p in opened if str(outside) in str(Path(p).resolve())], state


def test_the_gate_compares_a_corpus_outside_without_a_pin(tmp_path: Path) -> None:
    root, url = toy._model(tmp_path)
    outside = tmp_path / "outside"
    shutil.move(root / "semantic" / "employment" / "corpus", outside)
    _edit(root, "  location: corpus", "  location: ../../../outside", CONSUMER)
    _edit(root, "status: draft", "status: reviewed")
    harness.write(root, toy._run(root, url))
    assert harness.accept(root, "employment")
    assert run_gate(root).passed
    item = sorted(outside.glob("total-*.yaml"))[0]
    item.write_text(item.read_text(encoding="utf-8").replace("SUM(", "MAX("), encoding="utf-8")
    assert _codes(root) == [("layers", "stale_accepted")]
