"""``fact check`` says what a stage did not check: one ``not checked`` line under the stage for
each check it has and did not make for a layer or a file, with the reason. A line never changes
a verdict or the exit code.

The checks a stage leaves out today: the five checks of an accepted run that read the corpus,
for a corpus named by a pin (``layers``); whether a layer answers for a join with a set of
targets or of an entity to itself (``layers``, in ``test_unanswered_repeat.py``); the look-up of
register IDs in a YAML or Markdown file that is not UTF-8 text (``registers``); and the two
comparisons with the previous release when none is given, or the one of the notes when the
previous release has none (``release``).
"""

import importlib.util
import os
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.equivalence import harness
from factmodel.gate.runner import PASS, SKIP, NotChecked, run_gate
from factmodel.gate.stages import layers
from factmodel.model.loader import load_model
from factmodel.release.build import build
from factmodel.release.check import check
from tests.equivalence import test_harness as toy
from tests.gate.test_gate import FIXTURES
from tests.gate.test_layers import _edit

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ["chinook", "qcew", "tpch"]
CASES = ROOT / "tests" / "fixtures" / "hard-cases"
CONSUMER = "semantic/employment/consumer.yaml"
LAYER = "semantic/employment/layer.yaml"
PIN = "questions@2026-11-30"
DAY = "2026-10-27"
runner = CliRunner()


def _pinned(tmp_path: Path, pin: str | None = PIN) -> Path:
    """The toy model, reviewed, with an accepted run on a corpus kept outside the model."""
    root, url = toy._model(tmp_path)
    outside = tmp_path / "outside"
    shutil.move(root / "semantic" / "employment" / "corpus", outside)
    named = "  location: ../../../outside" + (f"\n  pin: {pin}" if pin else "")
    _edit(root, "  location: corpus", named, CONSUMER)
    _edit(root, "status: draft", "status: reviewed")
    run = {"url": url, "source": "stats-db", "dialect": "sqlite", "ran_on": toy.DAY}
    result = harness.run(root, load_model(root), "employment", corpus=outside, **run)
    harness.write(root, result)
    assert harness.accept(root, "employment")
    return root


def _lines(root: Path) -> list[str]:
    return [str(note) for note in run_gate(root).not_checked]


def test_the_run_of_the_issue_names_the_layer_the_pin_and_each_check(tmp_path: Path) -> None:
    """Chinook: the corpus moved out and named by a pin, a run made with ``--corpus`` and
    accepted, then the corpus folder deleted."""
    spec = importlib.util.spec_from_file_location(
        "chinook_seed_not_checked", ROOT / "examples" / "chinook" / "seed" / "seed.py"
    )
    assert spec and spec.loader
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    url = seed.load_sqlite(tmp_path / "db.sqlite")
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    corpus = tmp_path / "corpus"
    shutil.move(root / "semantic" / "customer-purchases" / "corpus", corpus)
    consumer = "semantic/customer-purchases/consumer.yaml"
    _edit(root, "  location: corpus\n", f"  location: corpus\n  pin: {PIN}\n", consumer)
    layer = ["--root", str(root), "--layer", "customer-purchases"]
    os.environ["FACT_DSN_CHINOOK_SQLITE"] = url
    try:
        ran = runner.invoke(
            app, ["equivalence", "run", *layer, "--corpus", str(corpus), "--date", DAY]
        )
    finally:
        del os.environ["FACT_DSN_CHINOOK_SQLITE"]
    assert ran.exit_code == 0, ran.output
    assert runner.invoke(app, ["equivalence", "accept", *layer]).exit_code == 0
    shutil.rmtree(corpus)
    checked = runner.invoke(app, ["check", "--root", str(root)])
    assert checked.exit_code == 0, checked.output
    out = checked.output.splitlines()
    assert out[-1] == "gate: pass"
    assert not [line for line in out if line.startswith("FAIL")]
    at = out.index("PASS  layers")
    under = out[at + 1 : at + 1 + len(layers.PINNED)]
    file = "semantic/customer-purchases/layer.yaml"
    why = (
        f"(the corpus of layer 'customer-purchases' is named by pin '{PIN}' and the gate does "
        "not open it)"
    )
    assert under == [f"      not checked: {file}: {what} {why}" for what in layers.PINNED]
    assert out[at + 1 + len(layers.PINNED)] == "PASS  registers"
    assert len([line for line in out if "not checked" in line]) == len(layers.PINNED)


@pytest.mark.parametrize("what", layers.PINNED)
def test_each_check_a_pin_leaves_out_has_its_line(tmp_path: Path, what: str) -> None:
    pinned = run_gate(_pinned(tmp_path / "pinned"))
    assert pinned.passed
    stage = next(s for s in pinned.stages if s.name == "layers")
    assert stage.verdict == PASS
    mine = [n for n in stage.not_checked if n.what == what]
    assert len(mine) == 1
    assert mine[0].stage == "layers" and mine[0].file == LAYER
    assert "'employment'" in mine[0].why and f"'{PIN}'" in mine[0].why
    # the same corpus named without a pin is opened: every check is made
    assert _lines(_pinned(tmp_path / "opened", pin=None)) == []


def test_the_lines_name_the_five_checks_of_the_page() -> None:
    assert [what.rpartition("(")[2] for what in layers.PINNED] == [
        "D-027)",
        "D-021)",
        "D-023)",
        "D-029)",
        "D-034)",
    ]


def test_a_layer_that_is_not_reviewed_has_no_line(tmp_path: Path) -> None:
    """No check of an accepted run is made for a draft layer, with a pin or without."""
    root = _pinned(tmp_path)
    _edit(root, "status: reviewed", "status: draft")
    assert run_gate(root).passed and _lines(root) == []


def test_a_line_stays_under_a_stage_that_fails(tmp_path: Path) -> None:
    root = _pinned(tmp_path)
    _edit(root, "pin: questions@2026-11-30", "pin: questions@2026-12-01", CONSUMER)
    report = run_gate(root)
    assert report.failed == ["layers"]
    assert len(report.not_checked) == len(layers.PINNED)
    assert all("'questions@2026-12-01'" in note.why for note in report.not_checked)
    out = list(report.lines())
    assert out[-1] == "gate: fail"
    at = next(i for i, line in enumerate(out) if line.startswith("FAIL  layers (1)"))
    assert "[stale_accepted]" in out[at + 1] and "not checked: " in out[at + 2]


def test_a_line_changes_no_verdict_and_no_exit_code(tmp_path: Path) -> None:
    root = _pinned(tmp_path)
    report = run_gate(root)
    assert report.not_checked and report.passed and report.failed == []
    assert {s.verdict for s in report.stages} == {PASS}
    assert [line for line in report.lines() if not line.startswith(" ")] == [
        *(f"PASS  {s.name}" for s in report.stages),
        "gate: pass",
    ]
    checked = runner.invoke(app, ["check", "--root", str(root)])
    assert checked.exit_code == 0 and checked.output.endswith("gate: pass\n")
    one = runner.invoke(app, ["check", "--root", str(root), "--stage", "layers"])
    assert one.exit_code == 0 and one.output.count("not checked: ") == len(layers.PINNED)
    other = runner.invoke(app, ["check", "--root", str(root), "--stage", "registers"])
    assert other.exit_code == 0 and "not checked" not in other.output


def test_a_blocked_stage_prints_no_line(tmp_path: Path) -> None:
    root = _pinned(tmp_path)
    _edit(root, "kind: layer", "kind: layer\nkind: layer")
    report = run_gate(root)
    assert next(s for s in report.stages if s.name == "layers").verdict == SKIP
    assert not [n for n in report.not_checked if n.stage == "layers"]


@pytest.mark.parametrize("example", EXAMPLES)
def test_no_example_prints_a_line(example: str) -> None:
    report = run_gate(ROOT / "examples" / example)
    assert report.passed and report.not_checked == []
    assert not [line for line in report.lines() if "not checked" in line]


def test_only_the_fixtures_made_for_it_print_a_line() -> None:
    roots = [FIXTURES / "clean", *sorted(p for p in CASES.iterdir() if p.is_dir())]
    assert len(roots) > 20
    lines = {root.name: len(found) for root in roots if (found := run_gate(root).not_checked)}
    # the cases that show such a line
    assert lines == {"layer-picked-rows-unverified": 1, "layer-picked-rows-kept": 1}


# --- registers: a text file that does not read ----------------------------------------------


def test_a_text_file_that_is_not_utf8_is_named_as_not_read(tmp_path: Path) -> None:
    root = tmp_path / "model"
    shutil.copytree(FIXTURES / "clean", root)
    assert _lines(root) == []
    # Latin-1 text that names an ID no register holds: the stage cannot read the file
    (root / "notes.md").write_bytes("Caf\xe9: see F-0099.\n".encode("latin-1"))
    report = run_gate(root)
    assert report.passed
    assert report.not_checked == [
        NotChecked(
            "registers",
            "notes.md",
            "that every register ID named in the file is an entry",
            "the file is not UTF-8 text",
        )
    ]
    out = list(report.lines())
    line = "      not checked: notes.md: that every register ID named in the file is an entry "
    assert out[out.index("PASS  registers") + 1] == line + "(the file is not UTF-8 text)"
    # the same text in UTF-8 is read, and the ID fails the stage
    (root / "notes.md").write_text("Caf\xe9: see F-0099.\n", encoding="utf-8")
    again = run_gate(root)
    assert again.failed == ["registers"] and again.not_checked == []


def test_a_file_the_stage_does_not_read_by_rule_has_no_line(tmp_path: Path) -> None:
    """A file of a folder or a kind the stage never reads is a limit of the page, not a check
    left out."""
    root = tmp_path / "model"
    shutil.copytree(FIXTURES / "clean", root)
    (root / "drafts").mkdir(exist_ok=True)
    (root / "drafts" / "notes.md").write_bytes(b"\xff\xfe F-0099\n")
    (root / "notes.sql").write_bytes(b"\xff\xfe F-0099\n")
    assert run_gate(root).passed and _lines(root) == []


# --- release: the comparisons with the previous release -------------------------------------


def _release(tmp_path: Path, name: str, version: str) -> Path:
    root = tmp_path / name
    if not root.exists():
        shutil.copytree(ROOT / "examples" / "chinook", root, ignore=shutil.ignore_patterns("out"))
    out = tmp_path / f"{name}-{version}"
    build(root, out, version, DAY)
    return out


NOTES = "that RELEASE_NOTES.md keeps every section of the previous release"
IDS = "that every register ID of the previous release is still held"


def test_a_release_checked_without_the_previous_one_says_so(tmp_path: Path) -> None:
    first = _release(tmp_path, "model", "0.1.0")
    alone = check(first)
    assert alone.passed
    why = "no previous release was given with --previous"
    assert alone.not_checked == [
        NotChecked("release", "RELEASE_NOTES.md", NOTES, why),
        NotChecked("release", "registers", IDS, why),
    ]
    cli = runner.invoke(app, ["check", "--release", str(first)])
    assert cli.exit_code == 0 and cli.output.endswith("gate: pass\n")
    out = cli.output.splitlines()
    at = out.index("PASS  release")
    assert out[at + 1] == f"      not checked: RELEASE_NOTES.md: {NOTES} ({why})"
    assert out[at + 2] == f"      not checked: registers: {IDS} ({why})"
    second = _release(tmp_path, "model", "0.2.0")
    # the Chinook example holds no register entry: the comparison of the IDs had nothing to read
    none = NotChecked("release", "registers", IDS, "the previous release gives no register ID")
    both = check(second, previous=first)
    assert both.passed and both.not_checked == [none]
    cli = runner.invoke(app, ["check", "--release", str(second), "--previous", str(first)])
    assert cli.exit_code == 0 and cli.output.count("not checked") == 1


def test_a_previous_release_without_notes_says_so(tmp_path: Path) -> None:
    first = _release(tmp_path, "model", "0.1.0")
    second = _release(tmp_path, "model", "0.2.0")
    (first / "RELEASE_NOTES.md").unlink()
    report = check(second, previous=first)
    assert report.passed
    why = "the previous release has no RELEASE_NOTES.md"
    assert report.not_checked == [
        NotChecked("release", "RELEASE_NOTES.md", NOTES, why),
        NotChecked("release", "registers", IDS, "the previous release gives no register ID"),
    ]
