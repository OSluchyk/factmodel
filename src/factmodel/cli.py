"""The `fact` command line."""

import errno
import json
import stat
import time
import warnings
from pathlib import Path
from typing import Annotated, Any, NoReturn, cast

import typer
from pydantic import ValidationError
from sqlglot import Dialect

from factmodel import __version__, bench, lookup, migrate, repo, vocabulary
from factmodel import probes as probes_module
from factmodel import propose as propose_module
from factmodel import status as status_module
from factmodel import sync as sync_module
from factmodel.adapters import registry
from factmodel.adapters import sql as sql_adapter
from factmodel.adapters.base import (
    IN_PART,
    AdapterError,
    UnknownDialect,
    dialect_for,
    today,
    warehouse_pin,
    with_date,
)
from factmodel.adapters.export import DECLARED_KEYS_NOT_READ, KEYS_NOT_READ, ExportAdapter
from factmodel.adapters.git import NOT_KNOWN, NOT_READ, PARSER_TYPES, SCHEMAS, GitAdapter
from factmodel.bench.agents import command_source
from factmodel.core import derived
from factmodel.core.drafts import to_facts
from factmodel.equivalence import harness
from factmodel.equivalence.corpus import CorpusError
from factmodel.export import ExportError, warnings_held
from factmodel.export import dbt as export_dbt
from factmodel.export import ossie as export_ossie
from factmodel.gate.runner import BLOCKING_STAGES, run_gate
from factmodel.io.yaml_strict import YamlLoadError, load
from factmodel.model.loader import LeftOutError, Model, ModelFileError, inspect_model, whole_model
from factmodel.model.types import Probe, Snapshot, Source
from factmodel.probes import intake as probe_intake_module
from factmodel.probes import script as probe_script
from factmodel.release import build as release_build
from factmodel.release.check import check as release_check
from factmodel.schemas.build import SCHEMA_VERSION
from factmodel.sync import alignment


def _n(count: int, one: str, many: str | None = None) -> str:
    """A count with its noun, singular for one: ``1 draft``, ``2 drafts``."""
    return f"{count} {one if count == 1 else many or one + 's'}"


class _Commands(typer.core.TyperGroup):
    """The commands of ``fact``. A model file that is not text any reader can take in, does not
    load or repeats an ID stops a command that uses the model: one line per file, exit 1,
    whatever the command (D-073)."""

    def invoke(self, ctx: Any) -> Any:
        try:
            return super().invoke(ctx)
        except ModelFileError as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(1) from error


app = typer.Typer(
    name="fact",
    cls=_Commands,
    help="Build, check and keep current an evidence-grounded model of a data platform.",
    no_args_is_help=True,
    add_completion=False,
)


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"fact {__version__} (schemas {SCHEMA_VERSION})")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            help="Print the version and exit.",
            callback=_print_version,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Build, check and keep current an evidence-grounded model of a data platform."""


RootOption = Annotated[
    Path,
    typer.Option("--root", help="The model repository.", file_okay=False, exists=True),
]


@app.command()
def project(root: RootOption = Path(".")) -> None:
    """Recompute derived values (labels, scope, residue) into generated/."""
    result = inspect_model(root)
    blocking = [issue for issue in result.issues if issue.stage in BLOCKING_STAGES]
    for issue in blocking:
        typer.echo(str(issue), err=True)
    if blocking:
        typer.echo(f"{len(blocking)} issue(s); run fact check for details", err=True)
        raise typer.Exit(1)
    model = result.model
    values = derived.derive_model(model)
    if values is None:
        typer.echo("no profile or model config; see factmodel.yaml", err=True)
        raise typer.Exit(1)
    files = derived.render(values)
    changed = derived.write(model.root, files)
    changed += derived.write_files(model.root, derived.layer_files(model))
    for path in changed:
        typer.echo(f"wrote {path.relative_to(model.root).as_posix()}")
    if not changed:
        typer.echo("generated/ is up to date")


def _wrong_call(line: str) -> NoReturn:
    typer.echo(line, err=True)
    raise typer.Exit(2)


def _stop_on_unknown_dialect(dialect: str) -> None:
    """For the commands that write a script in ``--dialect``. The dialect of a source is checked
    by ``dialect_for``. sqlglot refuses some settings after a comma with an ``AttributeError`` or
    a ``TypeError``."""
    try:
        Dialect.get_or_raise(dialect)
    except (ValueError, AttributeError, TypeError):
        _wrong_call(f"dialect {dialect!r} is not one sqlglot knows; give --dialect one it does")


@app.command()
def check(
    root: RootOption = Path("."),
    stage: Annotated[str | None, typer.Option("--stage", help="Run one stage only.")] = None,
    release: Annotated[
        Path | None, typer.Option("--release", help="Check a release folder instead.")
    ] = None,
    previous: Annotated[
        Path | None, typer.Option("--previous", help="With --release: the previous release.")
    ] = None,
) -> None:
    """Run the gate; exit 0 only when every stage passes."""
    if previous is not None and release is None:
        _wrong_call(
            "--previous is read only with --release: "
            "give the release to check with --release, or leave --previous out"
        )
    if stage is not None and release is not None:
        _wrong_call(
            "--stage is not read with --release: "
            "the gate of a release runs all its stages, leave --stage out"
        )
    try:
        report = release_check(release, previous) if release else run_gate(root, stage)
    except ValueError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    for line in report.lines():
        typer.echo(line)
    if not report.passed:
        raise typer.Exit(1)


@app.command()
def init(
    target: Annotated[Path, typer.Argument(help="Folder for the new model repository.")],
    profile: Annotated[str, typer.Option("--profile", help="Profile ID, for example retail.")],
    model_id: Annotated[str | None, typer.Option("--id", help="Model ID (a slug).")] = None,
    anchor: Annotated[
        str | None,
        typer.Option(
            "--anchor",
            help="Anchor entity ID; default: the profile's subject. Not allowed without one.",
        ),
    ] = None,
) -> None:
    """Create a model repository: config, layout, agent files, CI and generated/."""
    try:
        written = repo.init(target, profile, model_id, anchor)
    except repo.RepoError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    typer.echo(f"created {target} with {_n(len(written), 'file')} (profile {profile})")


source_app = typer.Typer(help="Manage the source registry.", no_args_is_help=True)
app.add_typer(source_app, name="source")


@source_app.command("add")
def source_add(
    source_id: Annotated[str, typer.Option("--id", help="Source ID (a slug).")],
    title: Annotated[str, typer.Option("--title")],
    source_kind: Annotated[str, typer.Option("--kind", help="git, warehouse, api, ...")],
    access_mode: Annotated[str, typer.Option("--access-mode")],
    engine: Annotated[str | None, typer.Option("--engine", help="Warehouse engine.")] = None,
    location: Annotated[str | None, typer.Option("--location")] = None,
    access: Annotated[str | None, typer.Option("--access", help="How access is obtained.")] = None,
    rank: Annotated[int | None, typer.Option("--rank")] = None,
    adapter: Annotated[
        str | None, typer.Option("--adapter", help="Adapter that reads it: export, sql, git, ...")
    ] = None,
    dialect: Annotated[
        str | None, typer.Option("--dialect", help="sqlglot dialect, if the engine has none.")
    ] = None,
    dsn_env: Annotated[
        str | None,
        typer.Option("--dsn-env", help="Environment variable that holds the connection string."),
    ] = None,
    revision: Annotated[str | None, typer.Option("--revision", help="Git revision.")] = None,
    include: Annotated[
        list[str] | None, typer.Option("--include", help="Git path glob; repeat for more.")
    ] = None,
    root: RootOption = Path("."),
) -> None:
    """Register a source: kind, access mode, adapter. Records how to get access, never a secret."""
    fields = {
        "id": source_id,
        "title": title,
        "source_kind": source_kind,
        "access_mode": access_mode,
        "rank": rank,
        "adapter": adapter,
        "engine": engine,
        "dialect": dialect,
        "location": location,
        "dsn_env": dsn_env,
        "revision": revision,
        "include": include or None,
        "access": access,
    }
    try:
        path = repo.add_source(root, fields)
    except repo.RepoError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    typer.echo(f"wrote {path.relative_to(root).as_posix()}")


@app.command()
def demo(
    out: Annotated[
        Path, typer.Option("--out", help="Folder to write the example and its database into.")
    ] = Path("factmodel-demo"),
) -> None:
    """Three questions on the Chinook example: the SQL the schema allows, and the layer's."""
    from factmodel import demo as demo_module

    try:
        lines = demo_module.run(out)
    except demo_module.DemoError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    for line in lines:
        typer.echo(line)


@app.command("migrate")
def migrate_command(
    root: RootOption = Path("."),
    stamp: Annotated[
        bool,
        typer.Option(
            "--stamp-probe-fingerprints",
            help="Write into each probe record without a fingerprint the fingerprint of its "
            "probe as it is now: you state that the record was made by that probe (D-033).",
        ),
    ] = False,
) -> None:
    """Report the model's framework version, the installed schema version, and compatibility."""
    if stamp:
        try:
            stamped, left = migrate.stamp(root)
        except migrate.StampRefused as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(1) from error
        typer.echo(f"{_n(len(stamped), 'probe record')} stamped with the fingerprint of its probe")
        for record_id in stamped:
            typer.echo(f"  {record_id}")
        if left:
            typer.echo(
                f"{_n(len(left), 'probe record')} not stamped: not found under records of a "
                "file; add probe_fingerprint to each by hand"
            )
        for record_id in left:
            typer.echo(f"  {record_id}")
    result = migrate.report(root)
    for line in result.lines():
        typer.echo(line)
    if not result.compatible:
        raise typer.Exit(1)


@app.command("status")
def status_command(root: RootOption = Path(".")) -> None:
    """Open findings and escalations, fired triggers, stale evidence, layers, next actions."""
    for line in status_module.status(root).lines():
        typer.echo(line)


@app.command("adapters")
def adapters_command() -> None:
    """List installed adapters, the engines they read and their default dialects."""
    installed = registry.adapters()
    defaults = vocabulary.text_map("engine_dialect")
    for name in sorted({*installed, *registry.BUILT_IN}):
        adapter = installed.get(name)
        if adapter is None:
            typer.echo(f"{name}  not installed")
            continue
        engines = adapter.engines()
        listed = sorted(defaults) if engines == ["*"] else engines
        dialects = ", ".join(f"{e}={adapter.default_dialect(e)}" for e in listed)
        typer.echo(f"{name}  engines: {', '.join(engines)}  default dialects: {dialects}")


def _source(root: Path, source_id: str) -> Source:
    try:
        return repo.source_of(root, source_id)
    except repo.RepoError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error


@app.command("export-sql")
def export_sql(
    source_id: Annotated[str, typer.Option("--source", help="Source ID.")],
    root: RootOption = Path("."),
) -> None:
    """Print the SQL the owner runs to export a source's metadata (agents read, people run)."""
    source = _source(root, source_id)
    typer.echo(ExportAdapter().export_sql(source))


UNREAD_SHOWN = 10  # places of statements not read that the refusal of an empty read names


def _holds_an_object(source_id: str, snap: Snapshot, ddl: bool) -> None:
    """Refuse a read that holds neither a table nor a view (D-072). ``ddl``: the adapter is of
    the class of the built-in ``git`` one, so the statements it could not read are named here,
    since no snapshot is left that lists them. Nothing else of the response is printed: the
    schema lets an adapter of another package, which may take the name ``git`` too, leave
    ``source`` out and write any value under ``extensions``."""
    if snap.objects:
        return
    said = (
        f"source {source_id!r}: the read holds no object, neither a table nor a view; "
        "no snapshot was written and current_pin is kept. Usual causes: a wrong address or "
        "schema, or a user without rights"
    )
    unread = (snap.extensions or {}).get(NOT_READ) if ddl else None
    if isinstance(unread, list) and unread and all(isinstance(p, str) for p in unread):
        # a file name may hold a character that moves the cursor of a terminal
        shown = [p if p.isprintable() else repr(p) for p in unread[:UNREAD_SHOWN]]
        more = len(unread) - UNREAD_SHOWN
        said += (
            f"\n{len(unread)} {'statement was' if len(unread) == 1 else 'statements were'} "
            f"not read: {', '.join(shown)}{f' and {more} more' if more > 0 else ''}"
        )
    raise AdapterError(said)


@app.command("snapshot")
def snapshot_command(
    source_id: Annotated[str, typer.Option("--source", help="Source ID.")],
    from_export: Annotated[
        Path | None, typer.Option("--from-export", help="Folder with exported views.")
    ] = None,
    date: Annotated[str | None, typer.Option("--date", help="Date read, YYYY-MM-DD.")] = None,
    root: RootOption = Path("."),
) -> None:
    """Read a source's metadata through its adapter into sources/snapshots/; set current_pin.

    A second, different read on the same day gets the next file and pin suffix (_2, _3, ...).
    A read with no table and no view writes nothing, keeps current_pin and exits 1."""
    source = _source(root, source_id)
    ddl = False
    try:
        if from_export is not None:
            snap = ExportAdapter().read(from_export, source)
        else:
            adapter = registry.get(source.adapter)
            ddl = type(adapter) is GitAdapter
            snap = adapter.snapshot(source, root.resolve())
        if date is not None:
            snap = with_date(snap, date)
        _holds_an_object(source.id, snap, ddl)
        path, changed, snap = repo.write_snapshot(root, snap)
        if snap.pin is not None:
            repo.set_current_pin(root, source.id, snap.pin)
    except (AdapterError, repo.RepoError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    except ValidationError as error:
        # what the source holds does not fit the snapshot schema: one line per error, with the
        # value refused (not for a missing key, whose input is the object that lacks it)
        for e in error.errors():
            where = ".".join(str(k) for k in e["loc"])
            value = e.get("input")
            said = f"{value!r}: " if isinstance(value, str | int | float | bool) else ""
            typer.echo(f"snapshot {where}: {said}{e['msg']}", err=True)
        raise typer.Exit(1) from error
    rel = path.relative_to(root).as_posix()
    count = len(snap.objects)
    objects = f"{count} object" if count == 1 else f"{count} objects"
    typer.echo(f"{'wrote' if changed else 'unchanged'} {rel} ({objects})")
    extensions = snap.extensions or {}
    kept = extensions.get(PARSER_TYPES) or []
    if kept:
        typer.echo(
            f"{len(kept)} {'column keeps' if len(kept) == 1 else 'columns keep'} the parser's "
            f"type text (extensions.{PARSER_TYPES})"
        )
    unread = extensions.get(NOT_READ) or []
    if unread:
        # a table or view that gave no object, a change to a table's columns, or a key the
        # snapshot cannot hold
        typer.echo(
            f"{len(unread)} {'statement' if len(unread) == 1 else 'statements'} the snapshot "
            f"does not hold (extensions.{NOT_READ})"
        )
    lost = extensions.get(KEYS_NOT_READ) or []
    if lost:
        # a foreign key name used twice in one schema with two targets, or a key whose target
        # columns are not found
        typer.echo(
            f"{len(lost)} foreign {'key' if len(lost) == 1 else 'keys'} the snapshot does not "
            f"hold (extensions.{KEYS_NOT_READ})"
        )
    declared = extensions.get(DECLARED_KEYS_NOT_READ) or []
    if declared:
        # a key the views list without its columns
        typer.echo(
            f"{len(declared)} primary or unique {'key' if len(declared) == 1 else 'keys'} the "
            f"snapshot does not hold (extensions.{DECLARED_KEYS_NOT_READ})"
        )
    partly = extensions.get(IN_PART) or []
    if partly:
        # a column cut to what sqlglot reads, or a table that lost an item or was read by items
        typer.echo(
            f"{len(partly)} {'table or column' if len(partly) == 1 else 'tables and columns'} "
            f"read in part (extensions.{IN_PART})"
        )
    unknown = extensions.get(NOT_KNOWN) or []
    if unknown:
        # a type no file creates and sqlglot does not know: the class `other` says nothing
        typer.echo(
            f"{len(unknown)} {'column' if len(unknown) == 1 else 'columns'} of a type no file "
            f"creates and sqlglot does not know (extensions.{NOT_KNOWN})"
        )
    schemas = extensions.get(SCHEMAS) or []
    if schemas:
        # a name stands without its schema, so the objects of all of them are read as of one
        typer.echo(f"{len(schemas)} schemas read as one (extensions.{SCHEMAS})")


@app.command("draft")
def draft_command(
    source_id: Annotated[str, typer.Option("--source", help="Source ID.")],
    snapshot: Annotated[
        Path | None, typer.Option("--snapshot", help="Snapshot file; default: the latest.")
    ] = None,
    root: RootOption = Path("."),
) -> None:
    """Turn a snapshot into entity drafts under drafts/ (never physical/)."""
    _source(root, source_id)
    try:
        snap = repo.snapshot_to_use(root, source_id, snapshot)
        drafts = to_facts(snap)
        changed = repo.write_drafts(root, drafts)
    except (ValueError, repo.RepoError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    typer.echo(f"{_n(len(drafts), 'draft')}, {len(changed)} written")
    # a draft with no field, which the entity schema refuses once the draft is copied into the
    # model: the snapshot says why when it lists the object (a view of a star, a table every
    # column of which was left out), and a table may have no column at all. The schema lets the
    # snapshot hold any value there: only a text in a list is the name of an object
    partly = (snap.extensions or {}).get(IN_PART)
    names = partly if isinstance(partly, list) else []
    listed = {name for name in names if isinstance(name, str)}
    empty = [d for d in drafts if not d.document.get("fields")]
    for said in (True, False):
        paths = [d.path for d in empty if (d.document["physical_name"] in listed) is said]
        if paths:
            why = f" (extensions.{IN_PART})" if said else ""
            typer.echo(
                f"{_n(len(paths), 'draft holds', 'drafts hold')} no field{why}: {', '.join(paths)}"
            )


@app.command("quote")
def quote_command(
    source_id: Annotated[str, typer.Option("--source", help="A git source ID.")],
    path: Annotated[str, typer.Option("--path", help="File path in the repository.")],
    line: Annotated[int, typer.Option("--line", min=1, help="First line to quote.")],
    lines: Annotated[int, typer.Option("--lines", min=1, help="Number of lines.")] = 1,
    root: RootOption = Path("."),
) -> None:
    """Print an evidence record that quotes a text file in a git source, pinned to its version."""
    source = _source(root, source_id)
    try:
        record = GitAdapter().quote(source, root.resolve(), path, line, lines)
    except AdapterError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    typer.echo(repo.dump_yaml({"id": "ev-<name>", **record}).rstrip())


@app.command("sync")
def sync_command(
    source_id: Annotated[str, typer.Option("--source", help="Source ID.")],
    against: Annotated[
        str | None,
        typer.Option(
            "--against",
            help="A second source that describes the same objects: compare the latest "
            "snapshot of each and write generated/alignment/<source>--<against>.md.",
        ),
    ] = None,
    fail_on: Annotated[
        str | None,
        typer.Option(
            "--fail-on",
            help="With --against: exit 1 on a difference that is not recorded as meant. "
            "none (default), used (a field a reviewed layer reads) or any.",
        ),
    ] = None,
    root: RootOption = Path("."),
) -> None:
    """Compare the latest snapshot with the previous one and the model; draft, open, fire.

    With --against, compare two sources that describe the same objects instead.
    """
    if against is not None:
        _align(root, source_id, against, "none" if fail_on is None else fail_on)
        return
    if fail_on is not None:
        typer.echo("--fail-on applies with --against only", err=True)
        raise typer.Exit(2)
    _source(root, source_id)
    try:
        result = sync_module.sync(root.resolve(), source_id)
    except ValueError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    counts: dict[str, int] = {}
    for item in result.items:
        counts[item.drift_class] = counts.get(item.drift_class, 0) + 1
    summary = ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "no drift"
    typer.echo(f"{summary}; {_n(len(result.written), 'file')} written")
    for path in result.written:
        typer.echo(f"  {path.relative_to(root.resolve()).as_posix()}")


def _align(root: Path, a_id: str, b_id: str, fail_on: str) -> None:
    """``fact sync --against``: exit 2 when the comparison cannot run, 1 when it fails."""
    if fail_on not in alignment.FAIL_ON:
        typer.echo(
            f"unknown --fail-on {fail_on!r}; one of {', '.join(alignment.FAIL_ON)}", err=True
        )
        raise typer.Exit(2)
    try:
        for source_id in (a_id, b_id):
            repo.source_of(root, source_id)
        result = alignment.align(root.resolve(), a_id, b_id)
    except LeftOutError as error:
        typer.echo(str(error), err=True)
        typer.echo("the model does not load, so what a layer reads is not known", err=True)
        raise typer.Exit(2) from error
    except (repo.RepoError, alignment.AlignmentError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    typer.echo(f"{alignment.summary(result)}; {_n(len(result.written), 'file')} written")
    for path in result.written:
        typer.echo(f"  {path.relative_to(root.resolve()).as_posix()}")
    failing = result.failing(fail_on)
    if failing:
        typer.echo(
            f"--fail-on {fail_on}: {_n(len(failing), 'difference')} not recorded as meant",
            err=True,
        )
        for item in failing:
            typer.echo(f"  {result.key(item)}", err=True)
        raise typer.Exit(1)


probe_app = typer.Typer(help="Generate, render, run and take in data probes.", no_args_is_help=True)
app.add_typer(probe_app, name="probe")


def _dialects(model: Any) -> dict[str, str]:
    out = {}
    for source in model.sources.values():
        try:
            out[source.id] = dialect_for(source.engine, source.dialect)
        except UnknownDialect as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(1) from error
        except AdapterError:
            continue
    return out


@probe_app.command("generate")
def probe_generate(
    source_id: Annotated[str | None, typer.Option("--source", help="Only this source.")] = None,
    probe_set: Annotated[
        str | None,
        typer.Option("--set", help="volatile: only the probes a maintenance pack re-runs."),
    ] = None,
    root: RootOption = Path("."),
) -> None:
    """Write probes/<probe-id>.yaml for every fact data can confirm, and remove the files it
    wrote before for facts that get no such probe now."""
    if probe_set not in (None, "volatile"):
        typer.echo(f"unknown set {probe_set!r}; the only set is volatile", err=True)
        raise typer.Exit(2)
    model = whole_model(root).model
    entities = {
        k: e for k, e in model.entities.items() if source_id is None or e.source == source_id
    }
    if source_id is not None and source_id not in model.sources and not entities:
        _source(root, source_id)  # ends the command with the line of an unknown source
    layers = {
        k: layer
        for k, layer in model.layers.items()
        if source_id is None or any(entities.get(e.entity) for e in layer.entities)
    }
    kept: list[probes_module.Kept] = []
    docs, skipped = probes_module.generate(
        entities,
        model.sources,
        _dialects(model),
        layers=layers,
        known=model.entities,
        by_hand=probes_module.written_by_hand(root / "probes"),
        existing=model.probes,
        kept=kept,
        known_layers=model.layers,
    )
    if probe_set == "volatile":
        docs = [d for d in docs if d.get("volatile")]
    changed = 0
    for doc in docs:
        changed += repo.write_text_if_changed(
            root / "probes" / f"{doc['id']}.yaml",
            probes_module.GENERATED_HEADER + "\n" + repo.dump_yaml(doc),
        )
    typer.echo(f"{_n(len(docs), 'probe')}, {changed} written, {_n(len(skipped), 'fact')} skipped")
    for item in skipped:
        typer.echo(f"  skipped {item.fact}: {item.reason}")
    for one in kept:
        if one.by == one.id:
            typer.echo(f"  kept probes/{one.id}.yaml: {one.reason}")
        else:
            typer.echo(f"  kept probes/{one.by}.yaml: it {one.reason}; {one.id} is not written")
    _remove_old_probes(model, source_id, probe_set == "volatile")


def _remove_old_probes(model: Model, source_id: str | None, volatile: bool) -> None:
    """Remove the generated files of facts that get no such probe now, and name each (#237).
    ``source_id`` and ``volatile`` limit the files as they limit the ones the command writes."""
    generated = {
        file.obj.id: file.path
        for file in model.files
        if isinstance(file.obj, Probe) and probes_module.is_generated(model.root / file.path)
    }
    old = [
        item
        for item in probes_module.written_before(
            model.entities,
            model.sources,
            _dialects(model),
            model.layers,
            model.probes,
            generated,
        )
        if source_id is None or _source_of(model, item.probe) == source_id
        if item.probe.volatile or not volatile
    ]
    for item in old:
        path = generated[item.probe.id]
        (model.root / path).unlink()
        typer.echo(f"  removed {path}: {item.reason}")


def _source_of(model: Any, probe: Probe) -> str | None:
    entity = model.entities.get(probe.entity or "")
    return entity.source if entity is not None else None


def _probes_by_source(model: Any, source_id: str | None) -> dict[str, list[Probe]]:
    grouped: dict[str, list[Probe]] = {}
    for probe in model.probes.values():
        owner = _source_of(model, probe)
        if owner and (source_id is None or owner == source_id):
            grouped.setdefault(owner, []).append(probe)
    return grouped


def _no_probe_to_run(model: Any, source_id: str, dialect: str, probes: list[Probe]) -> str:
    """Why a run for the source has nothing to run."""
    if probes:
        return (
            f"no probe to run for source '{source_id}': "
            f"none of its {_n(len(probes), 'probe')} is supported on dialect '{dialect}'"
        )
    if any(entity.source == source_id for entity in model.entities.values()):
        return (
            f"no probe to run for source '{source_id}': no probe of the model tests an entity "
            "bound to it; run fact probe generate"
        )
    return f"no probe to run for source '{source_id}': no entity of the model is bound to it"


@probe_app.command("render")
def probe_render(
    dialect: Annotated[str, typer.Option("--dialect", help="sqlglot dialect, e.g. postgres.")],
    source_id: Annotated[str | None, typer.Option("--source", help="Only this source.")] = None,
    root: RootOption = Path("."),
) -> None:
    """Write probes/scripts/<source>.<dialect>.sh, plain shell the owner reads, then runs."""
    _stop_on_unknown_dialect(dialect)
    model = whole_model(root).model
    for owner, probes in sorted(_probes_by_source(model, source_id).items()):
        text, skipped = probe_script.script(owner, dialect, probes)
        path = root / "probes" / "scripts" / f"{owner}.{dialect}.sh"
        repo.write_text_if_changed(path, text)
        path.chmod(0o755)
        note = f", {len(skipped)} not rendered" if skipped else ""
        typer.echo(f"{path.relative_to(root).as_posix()}: {_n(len(probes), 'probe')}{note}")


def _counts_of(path: Path) -> set[str]:
    """The probes for which a results file holds a result line (a ``measurement``).

    A file that is not there holds none, and a line that does not read holds none.
    """
    try:
        # read_text turns CR LF and CR into a line feed. str.splitlines would also end a line at
        # U+0085, U+2028 and others, which JSON takes inside a text or nowhere
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    held: set[str] = set()
    for line in text.split("\n"):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and "measurement" in row and isinstance(row.get("probe"), str):
            held.add(row["probe"])
    return held


@probe_app.command("run")
def probe_run(
    source_id: Annotated[str, typer.Option("--source", help="A source with a dsn_env.")],
    environment: Annotated[str, typer.Option("--environment")] = "prod",
    data_quality: Annotated[str, typer.Option("--data-quality")] = "unknown",
    date: Annotated[str | None, typer.Option("--date", help="YYYY-MM-DD.")] = None,
    root: RootOption = Path("."),
) -> None:
    """Run a source's probes through the sql adapter (counts only); write probes/results/."""
    day = today() if date is None else date
    options = {
        "--environment": ("environment", environment),
        "--data-quality": ("data_quality", data_quality),
        "--date": ("ran_on", day),
    }
    wrong = [
        f"{option} {why}"
        for option, (key, value) in options.items()
        if (why := probe_intake_module.refused(key, value))
    ]
    if wrong:
        # intake would refuse the header, after every query was run
        _wrong_call("\n".join(wrong))
    source = _source(root, source_id)
    model = whole_model(root).model
    try:
        url = sql_adapter.connection(source)
        dialect = dialect_for(source.engine, source.dialect)
    except AdapterError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    probes = sorted(_probes_by_source(model, source_id).get(source_id, []), key=lambda p: p.id)
    queries = [(p.id, sql) for p in probes if (sql := probes_module.render(p, dialect))]
    if not queries:
        # a file with a header and no result would replace the results of an earlier run
        typer.echo(
            f"{_no_probe_to_run(model, source_id, dialect, probes)}; no file written", err=True
        )
        raise typer.Exit(1)
    header = {
        "source": source.id,
        "pin": warehouse_pin(source.engine or dialect, sql_adapter.target_of(source, url), day),
        "environment": environment,
        "data_quality": data_quality,
        "ran_on": day,
    }
    if why := probe_intake_module.refused("pin", header["pin"]):
        # the pin is built from the source, so no option is wrong
        typer.echo(
            f"source {source.id}: its location or database name gives a pin that no evidence "
            f"record can hold: {why}; no probe run, no file written",
            err=True,
        )
        raise typer.Exit(1)
    prints = {p.id: probes_module.fingerprint(p) for p in probes}
    measured = sql_adapter.measure(url, queries)
    # D-033: each line says which version of the probe made it
    results = [
        {"probe": r["probe"], "probe_fingerprint": prints[r["probe"]]}
        | {k: v for k, v in r.items() if k != "probe"}
        for r in measured
    ]
    rows = [header, *results]
    path = root / "probes" / "results" / f"{source.id}@{day}.jsonl"
    failed = sum(1 for r in rows[1:] if "error" in r)
    if failed == len(results):
        # a file of error lines only would replace the counts of an earlier run of the day
        typer.echo(
            f"{_n(len(queries), 'probe')} run, {failed} failed: no probe returned a result, "
            f"check that the database {source.dsn_env} names can be reached; no file written",
            err=True,
        )
        raise typer.Exit(1)
    name = path.relative_to(root).as_posix()
    broken = [str(r["probe"]) for r in results if "error" in r]
    kept = _counts_of(path).intersection(broken)
    if kept:
        # D-044: the file of the day holds a count for a probe that failed now
        typer.echo(
            f"{_n(len(queries), 'probe')} run, {failed} failed: {name} holds a count of an "
            f"earlier run for {len(kept)} of the failed; no file written",
            err=True,
        )
        for probe_id in broken:
            note = ": its count is kept" if probe_id in kept else ""
            typer.echo(f"  failed {probe_id}{note}", err=True)
        raise typer.Exit(1)
    repo.write_text_if_changed(path, "".join(json.dumps(r, sort_keys=False) + "\n" for r in rows))
    typer.echo(f"{_n(len(queries), 'probe')} run, {failed} failed: {name}")
    if broken:
        # D-044: a run in which a probe failed is not a success, whatever it wrote
        for probe_id in broken:
            typer.echo(f"  failed {probe_id}", err=True)
        raise typer.Exit(1)


@probe_app.command("intake")
def probe_intake(
    results: Annotated[Path, typer.Argument(help="A results file (JSON lines).")],
    root: RootOption = Path("."),
) -> None:
    """Turn probe results into evidence; cite in-range results, open findings for results out
    of range. A probe that read no row confirms nothing, and a result made by another version
    of the probe is rejected."""
    try:
        out = probe_intake_module.intake(root.resolve(), results)
    except probe_intake_module.IntakeError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    typer.echo(
        f"{len(out.confirmed)} in range, {len(out.out_of_range)} out of range, "
        f"{len(out.failed)} failed, {len(out.rejected)} rejected; "
        f"{_n(len(out.written), 'file')} written"
    )
    if out.read_no_row:
        typer.echo(
            f"{len(out.read_no_row)} read no row: each record is inferred and confirms nothing"
        )
    for probe_id in out.read_no_row:
        typer.echo(f"  read no row {probe_id}")
    if out.not_compared:
        typer.echo(
            f"{len(out.not_compared)} rollup with parents that had no value to compare: "
            "the result says nothing of these parents"
        )
    for line in out.not_compared:
        typer.echo(f"  not compared {line}")
    if out.no_fingerprint:
        typer.echo(
            f"{len(out.no_fingerprint)} without a probe fingerprint: a later change to the "
            "probe is not seen for these records; render or run the probes with this version"
        )
    if out.beside:
        typer.echo(
            f"{len(out.beside)} on data the model does not count as representative, beside a "
            "record on data it counts: these results do not speak for their probes (D-039)"
        )
    if out.second:
        typer.echo(
            f"{len(out.second)} beside a record of the same day made by another run (another "
            "source, pin, environment, data quality or version of the probe): that record is "
            "kept (D-045)"
        )
    for line in out.second:
        typer.echo(f"  beside {line}")
    if out.beside_retracted:
        typer.echo(
            f"{len(out.beside_retracted)} beside a retracted record of the same run, with "
            "other counts: the retracted record is kept as it is"
        )
    for line in out.beside_retracted:
        typer.echo(f"  beside {line}")
    if out.uncited:
        typer.echo(
            f"{_n(len(out.uncited), 'citation')} removed: the record under that ID read no row "
            "or is out of range, so it does not confirm the fact that cited it"
        )
    for line in out.uncited:
        typer.echo(f"  no longer cited {line}")
    if out.without_evidence:
        typer.echo(
            f"{len(out.without_evidence)} left without evidence, so fact check fails for it, "
            "and every command that uses the model but fact probe intake stops until the fact has "
            "evidence (D-073): cite other evidence, mark a relationship unresolved, or take in a "
            "result that confirms it from a run made while the model loaded, because fact probe "
            "run and fact probe render stop too"
        )
    for fact in out.without_evidence:
        typer.echo(f"  without evidence {fact}")
    for reason in out.rejected:
        typer.echo(f"  rejected {reason}")


equivalence_app = typer.Typer(
    help="Prove a layer: run its consumer on the corpus and compare with the references.",
    no_args_is_help=True,
)
app.add_typer(equivalence_app, name="equivalence")
LayerOption = Annotated[str, typer.Option("--layer", help="Layer ID.")]


def _layer_source(model: Any, layer_id: str, source_id: str | None) -> Source:
    if source_id is not None:
        source = model.sources.get(source_id)
    else:
        layer = model.layers.get(layer_id)
        entity = model.entities.get(layer.entities[0].entity) if layer else None
        source = model.sources.get(entity.source) if entity is not None else None
    if source is None:
        typer.echo("no source to run on; pass --source", err=True)
        raise typer.Exit(1)
    return cast(Source, source)


@equivalence_app.command("run")
def equivalence_run(
    layer_id: LayerOption,
    corpus: Annotated[Path | None, typer.Option("--corpus", help="Another corpus folder.")] = None,
    source_id: Annotated[
        str | None, typer.Option("--source", help="Source to run on; default: the layer's.")
    ] = None,
    results: Annotated[
        Path | None, typer.Option("--results", help="Output of fact equivalence script.")
    ] = None,
    date: Annotated[str | None, typer.Option("--date", help="YYYY-MM-DD.")] = None,
    root: RootOption = Path("."),
) -> None:
    """Compile every corpus item, compare it with its reference, write the report and last run."""
    model = whole_model(root).model
    source = _layer_source(model, layer_id, source_id)
    day = date or today()
    try:
        dialect = dialect_for(source.engine, source.dialect)
        if results is not None:
            result = harness.from_results(
                root.resolve(),
                model,
                layer_id,
                results,
                source=source.id,
                dialect=dialect,
                ran_on=day,
                corpus=corpus,
            )
        else:
            # checked when a comparison will run a query; a corpus compared as text alone
            # reads no row for its verdict and goes on with any value (its record of whether
            # a reference read a row is left out)
            needed = harness.compares_rows(root.resolve(), model, layer_id, corpus)
            url = sql_adapter.connection(source) if needed else sql_adapter.dsn(source)
            result = harness.run(
                root.resolve(),
                model,
                layer_id,
                url=url,
                source=source.id,
                dialect=dialect,
                ran_on=day,
                corpus=corpus,
            )
    except (AdapterError, harness.EquivalenceError, CorpusError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    harness.write(root.resolve(), result)
    total = result.counts()["all"]
    empty = f", {total['empty']} empty" if "empty" in total else ""
    typer.echo(
        f"{layer_id}: {total['pass']} pass, {total['fail']} fail, {total['error']} error"
        f"{empty} of {len(result.items)}"
    )
    typer.echo(
        f"share {result.share():.3f}, threshold {result.threshold}: "
        f"{'proven' if result.proven() else 'not proven'}"
    )
    if result.no_row():
        typer.echo(
            f"references that read no row: {len(result.no_row())} of {len(result.items)} items "
            f"({', '.join(result.no_row())})"
        )
    if result.empty():
        typer.echo(
            f"empty, not a pass (D-043): {', '.join(result.empty())}; ask a question the data "
            "answers, or mark the item expect: empty when no value is the right answer"
        )
    if result.picked is not None and result.picked.unverified:
        typer.echo(
            f"unverified (D-062): {', '.join(result.picked.unverified)}; the trace cannot tell "
            "whether the reference reads only the rows of an entity that its join picks"
        )
    if result.roles is not None and result.roles.unverified:
        typer.echo(
            f"unverified (D-063): {', '.join(result.roles.unverified)}; the trace cannot tell "
            "whether the reference reads only the rows that the current-row rule of a role leaves"
        )
    if result.ruled is not None and result.ruled.unverified:
        typer.echo(
            f"unverified (D-075): {', '.join(result.ruled.unverified)}; the trace cannot tell "
            "whether the reference reads only the rows of an entity that its current-row rule "
            "leaves"
        )
    if result.regressions:
        typer.echo(f"regressions against the accepted run: {', '.join(result.regressions)}")
    if result.unexplained():
        typer.echo(f"unexplained failures: {', '.join(result.unexplained())}")
    if not result.proven():
        raise typer.Exit(1)


@equivalence_app.command("accept")
def equivalence_accept(layer_id: LayerOption, root: RootOption = Path(".")) -> None:
    """Accept the layer's last run (an owner step): copy it into equivalence/accepted.json."""
    try:
        changed = harness.accept(root.resolve(), layer_id)
    except harness.EquivalenceError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    typer.echo(f"{layer_id}: {'accepted' if changed else 'already accepted'}")


@equivalence_app.command("script")
def equivalence_script(
    layer_id: LayerOption,
    dialect: Annotated[str, typer.Option("--dialect", help="sqlglot dialect, e.g. postgres.")],
    corpus: Annotated[Path | None, typer.Option("--corpus", help="Another corpus folder.")] = None,
    root: RootOption = Path("."),
) -> None:
    """Write equivalence/scripts/<layer>.<dialect>.sh for an owner-run live comparison."""
    model = whole_model(root).model
    try:
        text = harness.script(
            root.resolve(),
            model,
            layer_id,
            dialect,
            corpus,
            on_import=lambda: _stop_on_unknown_dialect(dialect),
        )
    except (harness.EquivalenceError, CorpusError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    path = root / "equivalence" / "scripts" / f"{layer_id}.{dialect}.sh"
    repo.write_text_if_changed(path, text)
    path.chmod(0o755)
    typer.echo(path.relative_to(root).as_posix())


LOCAL_ENGINES = ("sqlite", "duckdb")  # engines that are a file on this machine


@app.command("bench")
def bench_command(
    layer_id: LayerOption,
    models: Annotated[
        list[str] | None,
        typer.Option("--model", help="A model to ask; repeat it for a second one."),
    ] = None,
    agent: Annotated[
        str | None,
        typer.Option("--agent", help="The command that asks a model: JSON in, JSON out."),
    ] = None,
    replay: Annotated[
        Path | None, typer.Option("--replay", help="Answers kept by an earlier run, asked again.")
    ] = None,
    consumer: Annotated[
        bool, typer.Option("--consumer", help="Also ask the consumer of the layer.")
    ] = False,
    cheap: Annotated[str | None, typer.Option("--cheap", help="The cheap model.")] = None,
    frontier: Annotated[str | None, typer.Option("--frontier", help="The frontier model.")] = None,
    runs: Annotated[int, typer.Option("--runs", help="Times each question is asked.")] = 5,
    source_id: Annotated[
        str | None, typer.Option("--source", help="Source to run on; default: the layer's.")
    ] = None,
    any_source: Annotated[
        bool,
        typer.Option("--any-source", help="Run the SQL of an answer on a source that is no file."),
    ] = False,
    out: Annotated[Path | None, typer.Option("--out", help="Another folder to write to.")] = None,
    date: Annotated[str | None, typer.Option("--date", help="YYYY-MM-DD.")] = None,
    root: RootOption = Path("."),
) -> None:
    """Ask each model the questions of a layer with the schema alone and with the layer, run
    the SQL it gives and compare the rows with the corpus references."""
    model = whole_model(root).model
    day = date or today()
    names = list(models or [])
    base = out if out is not None else root
    kept = part = None
    try:
        if layer_id not in model.layers:
            raise bench.BenchError(f"layer {layer_id!r} not found")
        if source_id is not None and source_id not in model.sources:
            raise bench.BenchError(f"source {source_id!r} not found")
        if agent is not None and replay is not None:
            raise bench.BenchError("give --agent or --replay, not both")
        if names and agent is None and replay is None:
            raise bench.BenchError("--model needs --agent (to ask it) or --replay (its answers)")
        if not names and not consumer:
            raise bench.BenchError("nothing to ask: name a --model, or pass --consumer")
        if bench.CONSUMER in names:
            raise bench.BenchError(f"{bench.CONSUMER!r} names the consumer of the layer")
        if len(set(names)) != len(names):
            raise bench.BenchError("a --model is named twice")
        missing = [m for m in (cheap, frontier) if m is not None and m not in names]
        if missing:
            raise bench.BenchError(f"{', '.join(missing)} is not one of the models asked")
        source = _layer_source(model, layer_id, source_id)
        if source.engine not in LOCAL_ENGINES and not any_source:
            raise bench.BenchError(
                f"source {source.id} is on {source.engine}: the SQL of an answer runs only on a "
                f"local file ({', '.join(LOCAL_ENGINES)}) unless --any-source is given"
            )
        dialect = dialect_for(source.engine, source.dialect)
        setup = harness.setup(root.resolve(), model, layer_id)
        url = sql_adapter.connection(source)
        sources: dict[str, bench.Source] = {}
        if replay is not None:
            sources = dict.fromkeys(names, bench.recorded_source(replay))
        elif agent is not None:
            asks = command_source(agent)
            # answers go to a file of their own first: the answers of an earlier run of the
            # day are replaced only by a run that came to its end
            kept = bench.answers_path(base, layer_id, source.id, day)
            part = kept.with_name(kept.name + ".part")
            part.parent.mkdir(parents=True, exist_ok=True)
            part.write_text("", encoding="utf-8")
            sources = dict.fromkeys(names, bench.recording(asks, part))
        if consumer:
            sources[bench.CONSUMER] = bench.consumer_source(root.resolve(), setup, dialect)
        result = bench.run(
            root.resolve(),
            model,
            layer_id,
            sources=sources,
            url=url,
            source=source.id,
            dialect=dialect,
            ran_on=day,
            runs=runs,
        )
        if kept is not None and part is not None:
            part.replace(kept)
    except (
        AdapterError,
        bench.BenchError,
        harness.EquivalenceError,
        CorpusError,
        repo.RepoError,
        OSError,
    ) as error:
        if part is not None and part.is_file() and not part.read_bytes():
            part.unlink()
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    typer.echo(bench.report(result, cheap=cheap, frontier=frontier))
    written = bench.result_path(base, layer_id, source.id, day)
    bench.write(written, result)
    typer.echo(f"wrote {written}")
    if result.incomplete():
        typer.echo(
            "not every answer could be judged (error) for " + ", ".join(result.incomplete()),
            err=True,
        )
        raise typer.Exit(1)


@app.command("release")
def release_command(
    out: Annotated[Path, typer.Option("--out", help="Folder for the release.")],
    version: Annotated[str, typer.Option("--version", help="Release version, e.g. 0.1.0.")],
    date: Annotated[str | None, typer.Option("--date", help="YYYY-MM-DD.")] = None,
    previous: Annotated[
        Path | None,
        typer.Option(
            "--previous",
            help="The previous release: the notes list what changed for a consumer since it.",
        ),
    ] = None,
    root: RootOption = Path("."),
) -> None:
    """Build the readable release copy: complete partition, VERSION, append-only notes."""
    try:
        result = release_build.build(root, out, version, date, previous)
    except release_build.ReleaseError as error:
        typer.echo(f"release refused: {error}", err=True)
        raise typer.Exit(1) from error
    typer.echo(
        f"release {version}: {result.count('export')} exported, {result.count('project')} "
        f"projected, {result.count('refuse')} refused -> {out}"
    )
    if result.changes_written:
        typer.echo(f"the notes of {version} list the changes since {previous}")
    elif result.changes_not_compared is not None:
        typer.echo(
            f"the notes of {version} say that the changes since {previous} were not compared: "
            f"{result.changes_not_compared}"
        )
    elif result.changes_skipped is not None:
        typer.echo(f"the changes since {previous} are not written: {result.changes_skipped}")


@app.command("lookup")
def lookup_command(
    layer: Annotated[str | None, typer.Option("--layer", help="A layer ID.")] = None,
    entity: Annotated[str | None, typer.Option("--entity", help="An entity ID.")] = None,
    hazard: Annotated[str | None, typer.Option("--hazard", help="A hazard ID.")] = None,
    root: RootOption = Path("."),
) -> None:
    """Print a layer (joins resolved), an entity or a hazard from a model or a release."""
    model = whole_model(root).model
    try:
        if layer:
            lines = lookup.layer(model, layer)
        elif entity:
            lines = lookup.entity(model, entity)
        elif hazard:
            lines = lookup.hazard(model, hazard)
        else:
            raise lookup.LookupError_("name --layer, --entity or --hazard")
    except lookup.LookupError_ as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    for line in lines:
        typer.echo(line)


@app.command("export")
def export_command(
    target: Annotated[str, typer.Option("--target", help="ossie or dbt.")],
    layer: Annotated[str, typer.Option("--layer", help="Layer ID.")],
    out: Annotated[Path, typer.Option("--out", help="Folder for the exported files.")],
    spec_version: Annotated[
        str | None,
        typer.Option(
            "--spec-version",
            help=f"Ossie only: the core specification version, one of "
            f"{', '.join(export_ossie.SPECS)}; default {export_ossie.DEFAULT_VERSION}.",
        ),
    ] = None,
    root: RootOption = Path("."),
) -> None:
    """Export a layer to another tool; what the target cannot hold is listed, never dropped."""
    exporters = {"ossie": export_ossie, "dbt": export_dbt}
    if target not in exporters or target not in vocabulary.load()["export_target"]:
        typer.echo(f"unknown target {target!r}; one of {', '.join(sorted(exporters))}", err=True)
        raise typer.Exit(2)
    if spec_version is not None and target != "ossie":
        typer.echo("--spec-version applies to --target ossie only", err=True)
        raise typer.Exit(2)
    try:
        with warnings_held():
            model = whole_model(root).model
            if target == "ossie":
                version = spec_version or export_ossie.DEFAULT_VERSION
                result = export_ossie.export(model, layer, version)
            else:
                result = exporters[target].export(model, layer)
    except ExportError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    out.mkdir(parents=True, exist_ok=True)
    for name, text in result.files.items():
        repo.write_text_if_changed(out / name, text)
    notes = "".join(f"- {w}\n" for w in result.warnings) or "- none\n"
    repo.write_text_if_changed(
        out / "EXPORT_NOTES.md",
        f"# Export notes: layer {layer} to {target}\n\nWhat the target cannot hold:\n\n{notes}",
    )
    typer.echo(f"{layer} -> {target}: {len(result.files)} file(s), {len(result.warnings)} note(s)")
    for note in result.left_out:
        typer.echo(note, err=True)


propose_app = typer.Typer(
    help="Propose keys and joins measured on data (counts only); candidates go to drafts/.",
    no_args_is_help=True,
)
app.add_typer(propose_app, name="propose")


def _propose_setup(
    root: Path, source_id: str, snapshot: Path | None, date: str | None, data_quality: str
) -> tuple[Snapshot, propose_module.Session, str, str]:
    if data_quality not in vocabulary.load()["data_quality"]:
        typer.echo(f"unknown data quality {data_quality!r}", err=True)
        raise typer.Exit(2)
    source = _source(root, source_id)
    try:
        snap = repo.snapshot_to_use(root, source_id, snapshot)
        url = sql_adapter.connection(source)
        dialect = dialect_for(source.engine, source.dialect)
    except (AdapterError, repo.RepoError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    day = date or today()
    pin = warehouse_pin(source.engine or dialect, sql_adapter.target_of(source, url), day)
    session = propose_module.Session(run=lambda q: sql_adapter.measure(url, q), dialect=dialect)
    return snap, session, pin, day


def _has_keys_draft(path: Path) -> bool:
    """Path.is_file() can hide a lookup error even when the draft is there."""
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except OSError as error:
        if error.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
            return False
        raise


def _keys_draft(path: Path) -> dict[str, list[list[Any]]]:
    """The candidate keys of a keys draft, none when no file is found there. A file that is
    found and cannot be used raises KeysDraftError: a run that took it for absent would write a
    joins draft without its pairs."""
    try:
        doc = load(path).data if _has_keys_draft(path) else None
    except YamlLoadError as error:
        # of a file that is not UTF-8 text the reader does not know the place
        text = not isinstance(error.__cause__, UnicodeDecodeError)
        place = f"line {error.line}, column {error.column}: " if text else ""
        raise propose_module.KeysDraftError(
            f"{place}{error.message} (fix: {error.hint})"
        ) from error
    except OSError as error:
        why = f" ({error.strerror})" if error.strerror else ""
        raise propose_module.KeysDraftError(f"the file cannot be opened{why}") from error
    except Exception as error:  # the YAML library lets some errors of its own through
        said = " ".join(f"{type(error).__name__}: {error}".split())
        said = f"{said[:240]}..." if len(said) > 240 else said
        raise propose_module.KeysDraftError(f"the YAML reader fails on it ({said})") from error
    return propose_module.keys_from_document(doc)


def _show(warned: list[warnings.WarningMessage]) -> None:
    for w in warned:
        warnings.showwarning(w.message, w.category, w.filename, w.lineno)


def _stop_when_nothing_was_measured(
    root: Path, source_id: str, session: propose_module.Session
) -> None:
    """End the command when every query of the run failed: a draft without a candidate would
    replace the draft of an earlier run."""
    if not session.queries or len(session.failed) < session.queries:
        return
    typer.echo(
        f"{_n(session.queries, 'query', 'queries')} run, {len(session.failed)} failed: "
        "no query returned a result, check that the database "
        f"{_source(root, source_id).dsn_env} names can be reached; no file written",
        err=True,
    )
    raise typer.Exit(1)


def _queries_run(session: propose_module.Session) -> str:
    """The number of queries of a run, and how many of them failed when any did."""
    failed = f", {len(session.failed)} failed" if session.failed else ""
    return _n(session.queries, "query", "queries") + failed


def _write_proposal(root: Path, source_id: str, name: str, doc: dict[str, Any]) -> str:
    path = root / "drafts" / source_id / name
    changed = repo.write_text_if_changed(path, propose_module.HEADER + "\n" + repo.dump_yaml(doc))
    return f"{'wrote' if changed else 'unchanged'} {path.relative_to(root).as_posix()}"


SnapshotOption = Annotated[
    Path | None, typer.Option("--snapshot", help="Snapshot file; default: the latest.")
]
EnvironmentOption = Annotated[str, typer.Option("--environment")]
DataQualityOption = Annotated[
    str, typer.Option("--data-quality", help="representative, synthetic or unknown.")
]
DateOption = Annotated[str | None, typer.Option("--date", help="YYYY-MM-DD.")]


@propose_app.command("keys")
def propose_keys_command(
    source_id: Annotated[str, typer.Option("--source", help="A source with a dsn_env.")],
    snapshot: SnapshotOption = None,
    max_columns: Annotated[
        int, typer.Option("--max-columns", min=1, max=2, help="Try single columns, or pairs too.")
    ] = 2,
    named: Annotated[
        list[str] | None,
        typer.Option(
            "--key",
            help="Also measure a named key, <table>:<column>,<column>,... Repeatable.",
        ),
    ] = None,
    environment: EnvironmentOption = "prod",
    data_quality: DataQualityOption = "unknown",
    date: DateOption = None,
    root: RootOption = Path("."),
) -> None:
    """Measure which columns and column pairs are unique and never null in every table
    without a primary key; write the candidates to drafts/<source>/keys.yaml.

    The search stops at pairs. A longer key is measured when it is named with --key: the
    command says whether the column list is unique, with its duplicate and row counts (D-024).
    """
    snap, session, pin, day = _propose_setup(root, source_id, snapshot, date, data_quality)
    start = time.perf_counter()
    try:
        wanted = [propose_module.parse_named_key(text) for text in named or []]
        candidates, skipped = propose_module.propose_keys(snap, session, max_columns)
        measured = propose_module.measure_named_keys(snap, session, wanted)
    except ValueError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    _stop_when_nothing_was_measured(root, source_id, session)
    meta = {"environment": environment, "data_quality": data_quality}
    doc = propose_module.keys_document(
        snap, candidates, skipped, session, pin, day, meta, max_columns, measured
    )
    tables = len([o for o in snap.objects if o.object_type == "table"])
    note = _write_proposal(root, source_id, propose_module.KEYS_FILE, doc)
    typer.echo(
        f"{_n(tables, 'table')}, {_n(len(candidates), 'key candidate')}, "
        f"{_queries_run(session)}, "
        f"{time.perf_counter() - start:.1f} s: {note}"
    )
    for item in skipped:
        typer.echo(f"  skipped {item}")
    if session.by_type:
        typer.echo(f"  {propose_module.type_line(session)}")
    for key in measured:
        verdict = "unique" if key.unique else "not unique"
        nulls = key.row_count - key.non_null
        typer.echo(
            f"  named key {key.object} ({', '.join(key.fields)}): {verdict}, "
            f"{_n(key.duplicate_rows, 'duplicate row')}, {_n(key.row_count, 'row')}"
            + (f", {_n(nulls, 'row')} with a null" if nulls else "")
        )


@propose_app.command("joins")
def propose_joins_command(
    source_id: Annotated[str, typer.Option("--source", help="A source with a dsn_env.")],
    snapshot: SnapshotOption = None,
    threshold: Annotated[
        float, typer.Option("--threshold", min=0.0, max=1.0, help="Least inclusion share.")
    ] = 0.999,
    duplicate_share: Annotated[
        float,
        typer.Option(
            "--duplicate-share",
            min=0.0,
            max=1.0,
            help="Largest share of duplicate rows of a target that repeats and is still "
            "measured; such a target is listed apart, never proposed.",
        ),
    ] = propose_module.DUPLICATE_SHARE,
    environment: EnvironmentOption = "prod",
    data_quality: DataQualityOption = "unknown",
    date: DateOption = None,
    root: RootOption = Path("."),
) -> None:
    """Measure, for every type-compatible column pair across tables, the share of the source
    column's distinct values that exist in a unique target column; write the candidates at or
    above the threshold to drafts/<source>/joins.yaml. An inclusion to a target that repeats
    a little, or whose rows follow each other in time as versions do, is listed apart, and the
    table of such rows is named. So is an inclusion that uses only the low end of the target
    key, as any column of small numbers does."""
    keys_path = root / "drafts" / source_id / propose_module.KEYS_FILE
    # The YAML library warns in several lines, of an anchor used twice for example. The line for
    # a keys draft that cannot be used stands without them; in the other cases they are shown
    # after the measurement or after the error that stops it.
    try:
        with warnings.catch_warnings(record=True) as warned:
            snap, session, pin, day = _propose_setup(root, source_id, snapshot, date, data_quality)
            keys = _keys_draft(keys_path)
            start = time.perf_counter()
            try:
                candidates, skipped = propose_module.propose_joins(
                    snap, session, threshold, keys, duplicate_share
                )
            except propose_module.KeysDraftError:
                raise
            except ValueError as error:
                typer.echo(str(error), err=True)
                raise typer.Exit(2) from error
    except propose_module.KeysDraftError as error:
        typer.echo(
            f"the keys draft {keys_path.relative_to(root).as_posix()} does not read: {error}; "
            "mend the file, or remove it and run `fact propose keys` again",
            err=True,
        )
        raise typer.Exit(1) from error
    except BaseException:
        _show(warned)
        raise
    _show(warned)
    _stop_when_nothing_was_measured(root, source_id, session)
    meta = {"environment": environment, "data_quality": data_quality}
    doc = propose_module.joins_document(
        snap, candidates, skipped, session, pin, day, meta, threshold
    )
    tables = len([o for o in snap.objects if o.object_type == "table"])
    note = _write_proposal(root, source_id, propose_module.JOINS_FILE, doc)
    typer.echo(
        f"{_n(tables, 'table')}, {_n(len(candidates), 'join candidate')}, "
        f"{_queries_run(session)}, "
        f"{time.perf_counter() - start:.1f} s: {note}"
    )
    if session.low:
        typer.echo(f"  {propose_module.low_line(session)}")
    for item in skipped:
        typer.echo(f"  skipped {item}")
    if session.by_type:
        typer.echo(f"  {propose_module.type_line(session)}")
    for table, column, non_null, distinct in session.not_unique:
        typer.echo(
            f"  skipped target {table}.{column}: not unique, "
            f"{_n(non_null - distinct, 'duplicate row')} of {non_null}; no join to it is proposed"
        )
    for line in propose_module.repeat_lines(session):
        typer.echo(f"  {line}")
