"""A command that uses the model stops when a file of it does not load or repeats an ID (D-073).

Such a file is not in the model, so ``fact sync`` called its table new, ``fact probe generate``
wrote fewer probes and ``fact export`` ended in a traceback. A finding of the gate that leaves out
no file stops nothing, and the gate, ``fact project`` and ``fact migrate`` keep their reports.

``fact probe intake`` alone goes on when the files fail for empty ``evidence`` lists and nothing
else: it leaves such a list itself, and a later result is what mends it.
"""

import json
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from click.testing import Result
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import load
from factmodel.model import loader
from factmodel.probes import fingerprint

CHINOOK = Path(__file__).parents[1] / "examples" / "chinook"
SOURCE = "chinook-sqlite"
LAYER = "customer-purchases"
DSN = "FACT_DSN_CHINOOK_SQLITE"
INVOICE = "physical/entities/invoice.yaml"
ARTIST = "physical/entities/artist.yaml"
COPY = "physical/entities/zz.yaml"
GENRE = "physical/entities/genre.yaml"
DAY = "2026-10-23"
NAME = "null-rate-genre-name"  # its record is the only evidence of the field
NAME_ID = f"ev-{NAME}-{DAY}"
NO_ROW = {"row_count": 0, "non_null": 0}
ROWS = {"row_count": 8, "non_null": 8}
HEADER = {
    "source": SOURCE,
    "pin": f"sqlite:chinook@{DAY}",
    "environment": "local",
    "data_quality": "synthetic",
    "ran_on": DAY,
}


def _replace(root: Path, name: str, old: str, new: str) -> None:
    path = root / name
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _tab(root: Path) -> None:
    _replace(root, INVOICE, "id: invoice", "\tid: invoice")


def _schema(root: Path) -> None:
    _replace(root, INVOICE, "id: invoice", "id: []")


def _copy(root: Path) -> None:
    shutil.copy(root / INVOICE, root / COPY)


def _empty(root: Path) -> None:
    (root / INVOICE).write_bytes(b"")


def _results(root: Path, *lines: tuple[str, dict[str, int]]) -> str:
    """A results file beside the model, as a run on the shipped example gives it."""
    probes = loader.load_model(CHINOOK).probes
    rows: list[dict[str, Any]] = [HEADER]
    for probe, counts in lines:
        print_ = fingerprint(probes[probe])
        rows.append({"probe": probe, "probe_fingerprint": print_, "measurement": counts})
    path = root.parent / "results.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return f"probe intake {path}"


def _no_evidence(root: Path) -> None:
    """The state ``fact probe intake`` writes: the field has lost its only evidence."""
    result = _run(root, _results(root, (NAME, NO_ROW)))
    assert result.exit_code == 0, result.output
    assert f"  no longer cited genre.Name: {NAME_ID}\n" in result.stdout
    assert "  without evidence genre.Name\n" in result.stdout
    assert _evidence_of_the_name(root) == []


def _evidence_of_the_name(root: Path) -> list[str]:
    fields = load(root / GENRE).data["fields"]
    found: list[str] = next(f["evidence"] for f in fields if f["name"] == "Name")
    return found


# each edit, the file it leaves out and what the line says of that file
EDITS: dict[str, tuple[Callable[[Path], None], str, str]] = {
    "yaml error": (_tab, INVOICE, "does not read: line 2, column 1: found character '\\t'"),
    "schema failure": (_schema, INVOICE, "does not load: line 2, column 1: [] is not of type"),
    "repeated id": (_copy, COPY, "repeats an ID: line 2, column 1: entity 'invoice' also in"),
    "empty file": (_empty, INVOICE, "does not load: line 1, column 1: unknown file kind None"),
    "no evidence": (
        _no_evidence,
        GENRE,
        "does not load: line 28, column 3: [] should be",
    ),
}
NOT_COMPARED = "the model does not load, so what a layer reads is not known"
EVERY_EDIT = pytest.mark.parametrize("edit", list(EDITS))

# {out}: a folder that is not there; {none}: a file that is not there
TABLE = {
    "status": "status",
    "sync": f"sync --source {SOURCE}",
    "draft": f"draft --source {SOURCE}",
    "lookup --entity": "lookup --entity artist",
    "lookup --layer": f"lookup --layer {LAYER}",
    "probe generate": "probe generate",
    "probe render": "probe render --dialect sqlite",
    "export dbt": f"export --target dbt --layer {LAYER} --out {{out}}",
    "export ossie": f"export --target ossie --layer {LAYER} --out {{out}}",
    "equivalence run": f"equivalence run --layer {LAYER}",
    "export-sql": f"export-sql --source {SOURCE}",
}
# the other commands that load the model. Each names something it would fail on, or change, when
# it went on: a file that is not there, a database that is not there
OTHERS = {
    "lookup --hazard": "lookup --hazard H-0001",
    "snapshot": f"snapshot --source {SOURCE}",
    "snapshot --from-export": f"snapshot --source {SOURCE} --from-export {{none}}",
    "draft --snapshot": f"draft --source {SOURCE} --snapshot {{none}}",
    "quote": f"quote --source {SOURCE} --path a.sql --line 1",
    "probe run": f"probe run --source {SOURCE}",
    "probe intake": "probe intake {none}",
    "propose keys": f"propose keys --source {SOURCE} --snapshot {{none}}",
    "propose joins": f"propose joins --source {SOURCE} --snapshot {{none}}",
    "equivalence run --results": f"equivalence run --layer {LAYER} --results {{none}}",
    "equivalence script": f"equivalence script --layer {LAYER} --dialect sqlite",
    "equivalence accept": f"equivalence accept --layer {LAYER}",
    "bench": f"bench --layer {LAYER} --consumer",
    "release": "release --out {out} --version 9.9.9",
}


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv(DSN, raising=False)
    shutil.copytree(CHINOOK, tmp_path / "model")
    return tmp_path / "model"


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _run(root: Path, command: str, *more: str) -> Result:
    words = command.format(out=root.parent / "out", none=root.parent / "none").split()
    return CliRunner().invoke(app, [*words, *more, "--root", str(root)])


def _stops(root: Path, command: str, *more: str, code: int = 1) -> list[str]:
    """The lines on standard error of a command that did nothing else."""
    before = _tree(root)
    result = _run(root, command, *more)
    assert isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == code, result.output
    assert result.stdout == "" and "Traceback" not in result.stderr
    assert _tree(root) == before
    assert not (root.parent / "out").exists()
    return result.stderr.splitlines()


def _stops_on(root: Path, edit: str, command: str, *more: str, code: int = 1) -> None:
    change, file, said = EDITS[edit]
    change(root)
    line, *rest = _stops(root, command, *more, code=code)
    assert rest == ([] if code == 1 else [NOT_COMPARED])
    assert line.startswith(f"the model file {file} {said}")
    assert line.endswith("; nothing is done, run fact check after the fix")


@EVERY_EDIT
@pytest.mark.parametrize("command", list(TABLE))
def test_a_command_stops_and_names_the_file(root: Path, command: str, edit: str) -> None:
    _stops_on(root, edit, TABLE[command])


@pytest.mark.parametrize("command", list(OTHERS))
def test_every_other_command_that_loads_the_model_stops_first(
    root: Path, command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(DSN, f"sqlite:///{root.parent}/none.db")
    _stops_on(root, "yaml error", OTHERS[command])
    assert not (root.parent / "none.db").exists()


def test_bench_asks_no_agent(root: Path) -> None:
    asked = root.parent / "asked"
    script = root.parent / "agent.py"
    script.write_text(f"open({str(asked)!r}, 'w').close()\n", encoding="utf-8")
    agent = f'"{sys.executable}" "{script}"'
    _stops_on(root, "schema failure", f"bench --layer {LAYER} --model m", "--agent", agent)
    assert not asked.exists()


@pytest.mark.parametrize("command", list(TABLE))
def test_a_relationship_key_that_repeats_stops_a_command_too(root: Path, command: str) -> None:
    rule = (root / INVOICE).read_text(encoding="utf-8").partition("\nrelationships:\n")[2]
    only = rule.partition("\nrecords:\n")[0]
    _replace(root, INVOICE, only, f"{only}\n{only}")
    (line,) = _stops(root, TABLE[command])
    assert line.startswith(f"the model file {INVOICE} repeats a relationship key: line ")


def test_each_file_that_is_left_out_has_its_line(root: Path) -> None:
    _tab(root)
    _replace(root, ARTIST, "id: artist", "\tid: artist")
    first, second = _stops(root, "status")
    assert first.startswith(f"the model file {ARTIST} does not read: ")
    assert second.startswith(f"the model file {INVOICE} does not read: ")


def test_a_file_that_is_not_text_does_not_hide_one_that_does_not_load(root: Path) -> None:
    _schema(root)
    (root / ARTIST).write_bytes(b"\xff" + (root / ARTIST).read_bytes())
    first, second = _stops(root, "status")
    assert first.startswith(f"the model file {ARTIST} does not read: ")
    assert "the file is not UTF-8 text" in first
    assert second.startswith(f"the model file {INVOICE} does not load: ")


def test_a_file_with_many_errors_has_one_short_line(root: Path) -> None:
    path = root / INVOICE
    path.write_text(f"kind: entity\nfields: {'x' * 5_000}\nkeys: none\n", encoding="utf-8")
    (line,) = _stops(root, "status")
    assert line.startswith(f"the model file {INVOICE} does not load: ") and len(line) < 600


@EVERY_EDIT
def test_a_comparison_of_two_sources_still_ends_with_exit_2(root: Path, edit: str) -> None:
    _stops_on(root, edit, f"sync --source {SOURCE} --against chinook-ddl", code=2)


# the state fact probe intake writes itself


def test_an_intake_goes_on_where_the_evidence_of_a_fact_is_gone(root: Path) -> None:
    _no_evidence(root)
    result = _run(root, _results(root, (NAME, ROWS)))
    assert result.exit_code == 0, result.output
    assert _evidence_of_the_name(root) == [NAME_ID]
    assert run_gate(root).passed


def _refused(root: Path) -> list[str]:
    return _stops(root, _results(root, (NAME, ROWS)))


def test_an_intake_stops_on_another_file_that_does_not_load(root: Path) -> None:
    _no_evidence(root)
    _replace(root, ARTIST, "id: artist", "\tid: artist")
    (line,) = _refused(root)
    assert line.startswith(f"the model file {ARTIST} does not read: ")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("id: genre", "id: []"),
        # found only in a file that fits its schema
        ("- name: Name\n", "- name: Name\n  path: other.Title\n"),
    ],
)
def test_an_intake_stops_on_a_file_with_one_more_failure(root: Path, old: str, new: str) -> None:
    _no_evidence(root)
    _replace(root, GENRE, old, new)
    (line,) = _refused(root)
    assert line.startswith(f"the model file {GENRE} does not load: ")


def test_an_intake_stops_on_a_copy_of_a_file_without_evidence(root: Path) -> None:
    _no_evidence(root)
    shutil.copy(root / GENRE, root / COPY)
    (line,) = _refused(root)
    assert line.startswith(f"the model file {COPY} repeats an ID: ")


def test_an_intake_is_taken_in_to_its_end(root: Path) -> None:
    """The first line leaves the entity without evidence, and the next one is of that entity."""
    other = "null-rate-genre-genre-id"
    result = _run(root, _results(root, (NAME, NO_ROW), (other, ROWS)))
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("1 in range, 0 out of range, 0 failed, 0 rejected; ")
    assert _evidence_of_the_name(root) == []
    for probe, counts in ((NAME, NO_ROW), (other, ROWS)):
        (record,) = load(root / "evidence" / "probes" / f"{probe}@{DAY}.yaml").data["records"]
        assert record["measurement"].items() >= counts.items()
    said = next(x for x in result.stdout.splitlines() if "left without evidence" in x)
    assert said.startswith("1 left without evidence, so fact check fails for it")
    assert "every command that uses the model but fact probe intake stops until" in said
    assert "fact probe run and fact probe render stop too" in said


# what stays as it is


def _exit_codes(root: Path) -> dict[str, int]:
    """Of each command of the table on a copy of its own, and no traceback."""
    codes = {}
    for name, command in TABLE.items():
        copy = root.parent / name.replace(" ", "-") / "model"
        shutil.copytree(root, copy)
        result = _run(copy, command)
        assert result.exception is None or isinstance(result.exception, SystemExit), name
        assert "the model file" not in result.output
        codes[name] = result.exit_code
    return codes


# equivalence run has no database to connect to
AS_BEFORE = dict.fromkeys(TABLE, 0) | {"equivalence run": 1}


def test_a_model_that_lacks_nothing_is_used_as_before(root: Path) -> None:
    assert _exit_codes(root) == AS_BEFORE
    assert _run(root, "sync --source chinook-sqlite").stdout.startswith("no_effect 11; ")
    assert _run(root, "probe generate").stdout.startswith("57 probes, ")
    assert f"environment variable {DSN} is not set" in _run(root, TABLE["equivalence run"]).stderr


def test_a_finding_of_the_gate_that_leaves_out_no_file_stops_nothing(root: Path) -> None:
    _replace(root, INVOICE, f"\nsource: {SOURCE}\n", "\nsource: no-such-source\n")
    gate = _run(root, "check")
    assert gate.exit_code == 1 and "[unregistered_source]" in gate.stdout
    assert _exit_codes(root) == AS_BEFORE
    sync = _run(root, "sync --source chinook-sqlite").stdout
    assert sync.startswith("new_fact 1, no_effect 10; ")
    assert _run(root, "probe generate").stdout.startswith("49 probes, ")
    assert _run(root, "migrate").exit_code == 0
    project = _run(root, "project")
    assert project.exit_code == 1 and INVOICE in project.stderr


@EVERY_EDIT
def test_the_gate_project_and_migrate_keep_their_reports(root: Path, edit: str) -> None:
    change, file, _ = EDITS[edit]
    change(root)
    gate = _run(root, "check")
    assert gate.exit_code == 1
    assert f"      {file}:" in gate.stdout and gate.stdout.endswith("gate: fail\n")
    project = _run(root, "project")
    assert project.exit_code == 1 and project.stdout == ""
    assert project.stderr.startswith(f"{file}:")
    assert project.stderr.endswith("issue(s); run fact check for details\n")
    migrate = _run(root, "migrate")
    if edit == "repeated id":  # each of the two files fits its schema
        assert migrate.exit_code == 0
        assert "compatible: every model file validates" in migrate.stdout
    else:
        assert migrate.exit_code == 1
        assert f"not compatible: 1 file(s) do not validate\n  {file}\n" in migrate.stdout
    for result in (gate, project, migrate):
        assert "the model file" not in result.output


def test_the_loader_gives_the_issues_of_a_model_that_lacks_a_file(root: Path) -> None:
    """``inspect_model`` is the reader of the gate: only ``whole_model`` refuses."""
    _schema(root)
    result = loader.inspect_model(root)
    assert [i.file for i in result.left_out()] == [INVOICE]
    with pytest.raises(loader.LeftOutError):
        loader.whole_model(root)
