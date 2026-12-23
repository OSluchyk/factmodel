"""``python -m factmodel.bench``: the prototype as a command, until it is one of ``fact``."""

import json
from pathlib import Path
from typing import Annotated

import typer

from factmodel import bench
from factmodel.adapters import sql as sql_adapter
from factmodel.adapters.base import AdapterError, dialect_for, today
from factmodel.bench.agents import command_source
from factmodel.equivalence import harness
from factmodel.equivalence.corpus import CorpusError
from factmodel.model.loader import inspect_model
from factmodel.repo import RepoError

LOCAL = ("sqlite", "duckdb")  # engines that are a file on this machine


def main(
    layer: Annotated[str, typer.Option("--layer", help="Layer ID.")],
    source_id: Annotated[str, typer.Option("--source", help="Source to run on.")],
    models: Annotated[list[str], typer.Option("--model", help="A model name; give two.")],
    replay: Annotated[Path | None, typer.Option("--replay", help="Recorded answers.")] = None,
    agent: Annotated[str | None, typer.Option("--agent", help="Command that answers.")] = None,
    record: Annotated[Path | None, typer.Option("--record", help="Keep answers here.")] = None,
    cheap: Annotated[str | None, typer.Option("--cheap", help="The cheap model.")] = None,
    frontier: Annotated[str | None, typer.Option("--frontier", help="The frontier one.")] = None,
    runs: Annotated[int, typer.Option("--runs")] = 5,
    out: Annotated[Path | None, typer.Option("--out", help="Result file (JSON).")] = None,
    any_source: Annotated[bool, typer.Option("--any-source", help="Not a local file.")] = False,
    date: Annotated[str | None, typer.Option("--date", help="YYYY-MM-DD.")] = None,
    root: Annotated[Path, typer.Option("--root")] = Path("."),
) -> None:
    """Ask each model every question of the layer with and without the layer; score the SQL."""
    model = inspect_model(root).model
    source = model.sources.get(source_id)
    try:
        if source is None:
            raise bench.BenchError(f"source {source_id!r} not found")
        if source.engine not in LOCAL and not any_source:
            raise bench.BenchError(
                f"source {source_id} is on {source.engine}: the SQL of an answer runs only on a "
                f"local file ({', '.join(LOCAL)}) unless --any-source is given"
            )
        if (replay is None) == (agent is None):
            raise bench.BenchError("give one of --replay and --agent")
        dialect = dialect_for(source.engine, source.dialect)
        setup = harness.setup(root.resolve(), model, layer)
        answers = bench.recorded_source(replay) if replay else command_source(agent or "")
        if record is not None:
            answers = bench.recording(answers, record)
        sources = dict.fromkeys(models, answers)
        if "consumer" in models:
            sources["consumer"] = bench.consumer_source(root.resolve(), setup, dialect)
        result = bench.run(
            root.resolve(),
            model,
            layer,
            sources=sources,
            url=sql_adapter.connection(source),
            source=source.id,
            dialect=dialect,
            ran_on=date or today(),
            runs=runs,
        )
    except (bench.BenchError, harness.EquivalenceError, CorpusError, AdapterError, RepoError) as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    typer.echo(bench.report(result, cheap=cheap, frontier=frontier))
    if out is not None:
        out.write_text(json.dumps(result.record(), indent=2) + "\n", encoding="utf-8")
        typer.echo(f"wrote {out}")
    if any(c.count("error") == len(result.scored) for c in result.cells):
        typer.echo("a model gave no answer that could be judged: no result", err=True)
        raise typer.Exit(2)


if __name__ == "__main__":
    typer.run(main)
