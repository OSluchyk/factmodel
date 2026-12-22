"""docs/article-support-part4.md, the commands and outputs Part 4 of the article shows, cannot
drift from the repository: every command is a line of ``examples/qcew/scripts/part4.sh``, a
setup line or a measurement; every SQL block is a query file; every output block is verbatim
in a file its section names, and the output of a request is the whole output of that request
in the kept run; every YAML block is verbatim in a model file its section names. CI has no BLS
rows, so the answers are checked against the kept runs, not recomputed. What CI does compute
again: the SQL or the refusal of every request, from the layer and the consumer as they are,
the lookup output, the export notes, and every measurement command on the seeded tables."""

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import sqlglot
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.equivalence import harness
from factmodel.export import dbt, ossie
from factmodel.model.loader import load_model
from tests.docs.blocks import FENCE

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "docs" / "article-support-part4.md"
EXAMPLE = ROOT / "examples" / "qcew"
MEASUREMENTS = EXAMPLE / "measurements"
LAYER = "employment-wages"
TAG = "v0.3.2"
SCRIPT_VALUES = {
    "$M": "examples/qcew",
    "$L": LAYER,
    "$TAG": TAG,
    "$OUT": "/tmp/qcew-export",
}
SETUP = {
    "git clone https://github.com/OSluchyk/factmodel",
    "cd factmodel",
    "uv sync",
    "source .venv/bin/activate",
    "bash examples/qcew/scripts/fetch.sh",
    "uv run examples/qcew/scripts/load.sh",
    'export FACT_DSN_QCEW_REAL="duckdb:///$PWD/examples/qcew/qcew.duckdb"',
    "uv run examples/qcew/scripts/part4.sh",
    "uv run examples/qcew/scripts/part4.sh before",
    "uv run python examples/qcew/scripts/check_corpus.py",
}
MEASURE = "uv run python examples/qcew/scripts/measure.py "
ASK = "python3 examples/qcew/scripts/ask.py "
ASK_BEFORE = f"python3 examples/qcew/scripts/ask_before.py {TAG} "
# a request written out: a cell with no row at all, which the corpus does not hold, because its
# reference would read no row
WRITTEN = "--request "
NO_ROW = WRITTEN + "measure=employment_month3 area=10001 industry=2121 ownership=5 year=2025 qtr=1"
LOOKUP = f"fact lookup --root examples/qcew --layer {LAYER}"
needs_duckdb = pytest.mark.skipif(
    importlib.util.find_spec("duckdb") is None, reason="extra [duckdb] not installed"
)
real = os.environ.get("FACT_DSN_QCEW_REAL", "")
needs_published_rows = pytest.mark.skipif(
    not real.startswith("duckdb:///"),
    reason="set FACT_DSN_QCEW_REAL to a database built by examples/qcew/scripts/load.sh",
)


def _module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sections() -> list[tuple[str, list[tuple[str, str]], list[str]]]:
    """(heading, [(language, body)], files named on the From line) per numbered section."""
    out = []
    text = PAGE.read_text(encoding="utf-8")
    for part in re.split(r"^## ", text, flags=re.MULTILINE)[1:]:
        heading = part.splitlines()[0]
        blocks = [(m.group(1), m.group(2)) for m in FENCE.finditer(part)]
        froms = re.findall(r"^From: (.*)$", part, flags=re.MULTILINE)
        assert len(froms) == 1, f"section {heading!r} needs one From line"
        files = [f for f in re.findall(r"`([^`]+)`", froms[0]) if "/" in f]
        out.append((heading, blocks, files))
    return out


def _script() -> str:
    """part4.sh with its variables filled in."""
    text = (EXAMPLE / "scripts" / "part4.sh").read_text(encoding="utf-8")
    for var, value in SCRIPT_VALUES.items():
        text = text.replace(var, value)
    return text


def _commands() -> list[str]:
    return [
        line
        for _, blocks, _ in _sections()
        for language, body in blocks
        if language == "bash"
        for line in body.splitlines()
    ]


def _kept(name: str) -> dict[str, str]:
    """The output of each command of a kept run of part4.sh."""
    text = (MEASUREMENTS / name).read_text(encoding="utf-8")
    out: dict[str, str] = {}
    for chunk in ("\n" + text).split("\n$ ")[1:]:
        command, _, body = chunk.partition("\n")
        assert command not in out, command
        out[command] = body.rstrip("\n") + "\n"
    return out


AFTER = _kept("run-part4.log")
BEFORE = _kept("run-part4-before.log")


def test_page_has_the_seven_sections() -> None:
    headings = [h for h, _, _ in _sections()]
    assert [h.split(".")[0] for h in headings] == [str(n) for n in range(1, 8)]
    text = PAGE.read_text(encoding="utf-8")
    assert "\u2014" not in text and "\u2013" not in text
    # "before" is the output of a named tag, and the page says which
    assert f'Where it says\n"before", the output is that of tag `{TAG}`' in text
    assert "It is not an agent" in text


def test_page_is_outside_the_navigation() -> None:
    assert "article-support" not in (ROOT / "mkdocs.yml").read_text(encoding="utf-8")


def test_every_command_is_a_script_line_a_setup_line_or_a_measurement() -> None:
    script = _script()
    names = {p.stem for p in MEASUREMENTS.glob("*.sql")}
    for line in _commands():
        if line in SETUP:
            continue
        if line.startswith(MEASURE):
            assert line.removeprefix(MEASURE) in names, line
            continue
        assert f"run {line}\n" in script, line


def test_the_kept_runs_hold_every_line_of_the_script_and_nothing_else() -> None:
    lines = [
        line.strip().removeprefix("run ")
        for line in _script().splitlines()
        if line.strip().startswith("run ")
    ]
    before = [line for line in lines if line.startswith(ASK_BEFORE)]
    assert list(BEFORE) == before and len(before) == 6
    assert list(AFTER) == [line for line in lines if line not in before]


def test_every_block_is_verbatim_in_a_file_of_its_section() -> None:
    for heading, blocks, files in _sections():
        texts = {f: (ROOT / f).read_text(encoding="utf-8") for f in files}
        assert texts, heading
        for language, body in blocks:
            if language == "bash":
                continue
            if language == "sql":
                assert body in [t for f, t in texts.items() if f.endswith(".sql")], heading
            elif language == "yaml":
                assert any(body in t for f, t in texts.items() if f.endswith(".yaml")), body[:60]
            else:
                # a whole output file, or lines one after the other of a kept run or result
                whole = body in [t for f, t in texts.items() if f.endswith(".txt")]
                kept = "\n".join(t for f, t in texts.items() if f.endswith((".log", ".jsonl")))
                assert whole or body in kept, (heading, body.splitlines()[0])


def test_every_output_follows_its_own_command() -> None:
    """The block after a measurement is its output file; the block after a request is the
    whole output of that request in the kept run; after the lookup, lines of its output."""
    seen = 0
    for _, blocks, _ in _sections():
        last: list[str] = []
        for language, body in blocks:
            if language == "bash":
                last = body.splitlines()
                continue
            command = last[-1] if last else ""
            if command.startswith(MEASURE):
                name = command.removeprefix(MEASURE)
                if language == "sql":
                    assert body == (MEASUREMENTS / f"{name}.sql").read_text(encoding="utf-8"), name
                    continue
                if language == "text":
                    assert body == (MEASUREMENTS / f"{name}.txt").read_text(encoding="utf-8"), name
            elif language == "text" and command.startswith(ASK_BEFORE):
                assert body == BEFORE[command], command
                seen += 1
            elif language == "text" and command == LOOKUP:
                assert body in AFTER[command], command
            elif language == "text" and command in AFTER:
                assert body == AFTER[command], command
                seen += 1
            if language == "text":
                last = []
    assert seen >= 22


def test_the_requests_compile_to_the_sql_of_the_kept_run() -> None:
    """No BLS rows in CI: the SQL of a request, or its refusal, is computed again from the
    layer and the consumer as they are and compared with the kept run."""
    model = load_model(EXAMPLE)
    setup = harness.setup(EXAMPLE, model, LAYER)
    compile_request = harness.load_compile(EXAMPLE, setup.consumer)
    items = {item.id: item for item in setup.items}
    asked = [c for c in AFTER if c.startswith(ASK)]
    assert len(asked) == 15 and {c for c in _commands() if c.startswith(ASK)} == set(asked)
    refused = 0
    for command in asked:
        name = command.removeprefix(ASK)
        written = name.startswith(WRITTEN)
        asks: dict[str, Any] = (
            dict(pair.split("=", 1) for pair in name.removeprefix(WRITTEN).split())
            if written
            else items[name].request
        )
        lines = AFTER[command].splitlines()
        request = ", ".join(f"{k} {v}" for k, v in asks.items())
        assert lines[0] == f"request:   {request}", command
        try:
            neutral = compile_request(asks, setup.layer)
        except ValueError as reason:
            assert lines[1:] == [f"refused:   {reason}"], command
            refused += 1
            continue
        assert lines[1] == "sql:       " + sqlglot.transpile(neutral, write="duckdb")[0], command
        assert lines[2].startswith("columns:   value") or " value, " in lines[2], command
        assert lines[-1].startswith("answer:    " if written else "same:      yes"), command
    assert refused == 2  # a level over several quarters, and a level that ended
    assert [c for c in asked if c.removeprefix(ASK).startswith(WRITTEN)] == [ASK + NO_ROW]


def test_the_tag_of_the_before_run_answers_a_dash_cell_with_a_zero() -> None:
    # what the page says about the tag, in the kept run: 0 establishments and no counter for a
    # '-' cell, and no value with 0 withheld cells for its employment
    def answer(item: str) -> list[str]:
        return BEFORE[ASK_BEFORE + item].splitlines()[-2:]

    assert all(body.startswith(f"tag:       {TAG}\n") for body in BEFORE.values())
    assert answer("new-castle-unclassified-establishments-2025q1") == [
        "columns:   value",
        "answer:    [(0,)]",
    ]
    assert answer("new-castle-unclassified-2025q1") == [
        "columns:   value, suppressed_cells",
        "answer:    [(None, 0)]",
    ]
    after = AFTER[ASK + "new-castle-unclassified-establishments-2025q1"].splitlines()
    assert after[2:4] == ["columns:   value, no_record_cells", "answer:    [(None, 1)]"]
    none = AFTER[ASK + NO_ROW].splitlines()
    assert none[3:] == ["answer:    [(None, None, None)]"]  # no row is not a counted row
    assert BEFORE[ASK_BEFORE + NO_ROW].splitlines()[-1] == "answer:    [(None, None)]"


def test_the_lookup_and_the_export_notes_are_those_of_the_kept_run() -> None:
    cli = CliRunner().invoke(app, ["lookup", "--root", str(EXAMPLE), "--layer", LAYER])
    assert cli.exit_code == 0 and cli.output == AFTER[LOOKUP]
    model = load_model(EXAMPLE)
    notes = {"dbt": dbt.export(model, LAYER).warnings, "ossie": ossie.export(model, LAYER).warnings}
    for target, warnings in notes.items():
        made = f"fact export --target {target} --root examples/qcew --layer {LAYER}"
        made += f" --out /tmp/qcew-export/{target}"
        assert AFTER[made] == f"{LAYER} -> {target}: 1 file(s), {len(warnings)} note(s)\n"
        shown = AFTER[f"grep employment_month3 /tmp/qcew-export/{target}/EXPORT_NOTES.md"]
        mine = [f"- {w}" for w in warnings if "employment_month3" in w]
        assert sorted(shown.splitlines()) == sorted(mine) and len(mine) == 4


@needs_duckdb
@pytest.mark.filterwarnings("ignore")
def test_measurement_commands_run_on_the_seeded_tables(tmp_path: Path) -> None:

    seed = _module("qcew_seed_page4", EXAMPLE / "seed" / "seed.py")
    tool = _module("qcew_measure_page4", EXAMPLE / "scripts" / "measure.py")
    seed.load_duckdb(tmp_path / "seeded.duckdb")
    names = [c.removeprefix(MEASURE) for c in _commands() if c.startswith(MEASURE)]
    assert len(names) == len(set(names)) == 7
    conn = tool.connect(str(tmp_path / "seeded.duckdb"))
    try:
        for name in names:
            got = tool.run(conn, name).splitlines()
            shown = (MEASUREMENTS / f"{name}.txt").read_text(encoding="utf-8").splitlines()
            columns = [c.strip() for c in shown[0].split("|")]
            assert [c.strip() for c in got[0].split("|")] == columns, name
    finally:
        conn.close()


@needs_published_rows
def test_the_published_rows_give_the_kept_run_again() -> None:
    """With the database of load.sh: every request of the page, now, gives its kept output."""
    for command, kept in AFTER.items():
        if not command.startswith(ASK):
            continue
        script = EXAMPLE / "scripts" / "ask.py"
        done = subprocess.run(
            [sys.executable, str(script), *command.removeprefix(ASK).split()],
            capture_output=True,
            text=True,
            check=True,
            cwd=ROOT,
        )
        assert done.stdout == kept, command
