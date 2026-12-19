"""Model text that does not tokenize or does not parse is an issue or a ``not read``, never a
traceback, through every command that reads it; ``fact status`` ends with exit 0.

The grid: each place a model holds SQL text, each broken form, each command. The control form
is a text that tokenizes and does not parse, which every reader handled before.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import typer
from click.testing import Result
from typer.testing import CliRunner

from factmodel.cli import app

CHINOOK = Path(__file__).resolve().parents[1] / "examples" / "chinook"
LAYER = "semantic/customer-purchases/layer.yaml"
CORPUS = "semantic/customer-purchases/corpus/01-customers-genre-1-2024q1.yaml"

# the broken end of each text
FORMS = {
    "unterminated string": "'x",
    "unterminated comment": "/* x",
    "unterminated quoted name": '"x',
    "does not parse": "(",
}


def _scalar(text: str) -> str:
    return json.dumps(text)  # a YAML double-quoted scalar


# place -> (file, old text, new text with {broken} for the broken end)
PLACES = {
    "relationship join": (
        "physical/entities/track.yaml",
        "join: track.GenreId = genre.GenreId",
        "join: {q}",
        "track.GenreId = genre.GenreId AND genre.Name <> {broken}",
    ),
    "concept predicate": (
        LAYER,
        "  field: genre.Name\n",
        "  predicate: {q}\n",
        "genre.Name = {broken}",
    ),
    "measure expression": (
        LAYER,
        "expression: invoice_line.UnitPrice * invoice_line.Quantity",
        "expression: {q}",
        "invoice_line.UnitPrice * {broken}",
    ),
    "current-row rule of a layer": (
        LAYER,
        "- entity: invoice_line\n  current_row_rule: null",
        "- entity: invoice_line\n  current_row_rule: {q}",
        "Quantity = {broken}",
    ),
    "current-row rule of an entity": (
        "physical/entities/invoice_line.yaml",
        "  primary:\n  - InvoiceLineId\n",
        "  primary:\n  - InvoiceLineId\n  current_row_rule: {q}\n",
        "Quantity = {broken}",
    ),
    "reference of a corpus item": (
        CORPUS,
        "reference: SELECT i.CustomerId FROM invoice AS i WHERE",
        "",  # the reference line is replaced whole
        "SELECT i.CustomerId FROM invoice AS i WHERE i.CustomerId = {broken}",
    ),
}

LAYER_ID = ["--layer", "customer-purchases"]
COMMANDS = {
    "check": ["check"],
    "status": ["status"],
    "probe generate": ["probe", "generate"],
    "lookup --layer": ["lookup", *LAYER_ID],
    "equivalence run": ["equivalence", "run", *LAYER_ID, "--source", "chinook-sqlite"],
    "export ossie": ["export", *LAYER_ID, "--target", "ossie", "--out", "out-ossie"],
    "export dbt": ["export", *LAYER_ID, "--target", "dbt", "--out", "out-dbt"],
}


def _copy(tmp: Path, place: str, broken: str) -> Path:
    root = tmp / "examples" / "chinook"
    shutil.copytree(CHINOOK, root)
    rel, old, new, text = PLACES[place]
    path = root / rel
    body = path.read_text(encoding="utf-8")
    assert body.count(old) >= 1, (place, rel)
    if place == "reference of a corpus item":
        # the whole reference line is replaced; the old one is dropped
        lines = [x for x in body.splitlines() if not x.startswith("reference:")]
        lines.append("reference: " + _scalar(text.format(broken=broken)))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        q = _scalar(text.format(broken=broken))
        path.write_text(body.replace(old, new.format(q=q), 1), encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp)], check=True)
    return root


def crashed(result: Result) -> bool:
    """Whether a command ended with a traceback: an exception other than a plain exit."""
    if result.exception is None:
        return False
    return not isinstance(result.exception, SystemExit)


def _verdict(results: dict[str, Result]) -> list[str]:
    """The cells that fail the grid: a traceback anywhere, or fact status not ending with 0."""
    bad = [name for name, result in results.items() if crashed(result)]
    status = results.get("status")
    if status is not None and status.exit_code != 0:
        bad.append("status exit")
    return bad


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("place", PLACES)
def test_text_that_does_not_read_ends_every_command_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str, form: str
) -> None:
    root = _copy(tmp_path, place, FORMS[form])
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FACT_DSN_CHINOOK_SQLITE", "sqlite://")
    runner = CliRunner()
    results = {
        name: runner.invoke(app, [*args, "--root", str(root)]) for name, args in COMMANDS.items()
    }
    shown = {
        name: f"{r.exit_code} {type(r.exception).__name__}: {r.exception}"
        for name, r in results.items()
        if crashed(r)
    }
    assert _verdict(results) == [], shown or results["status"].output


def test_the_grid_fails_a_traceback_and_a_status_that_ends_with_1() -> None:
    """The verdict of the grid: a command that raises fails it, and so does status exit 1."""
    toy = typer.Typer()

    @toy.command()
    def run(how: str) -> None:
        if how == "raise":
            raise ValueError("a text that does not read")
        if how == "exit":
            raise typer.Exit(1)

    runner = CliRunner()
    raised, ended, calm = (runner.invoke(toy, [how]) for how in ("raise", "exit", "calm"))
    assert crashed(raised) and not crashed(ended) and not crashed(calm)
    assert _verdict({"check": raised}) == ["check"]
    assert _verdict({"check": ended, "status": calm}) == []
    assert _verdict({"status": ended}) == ["status exit"]
