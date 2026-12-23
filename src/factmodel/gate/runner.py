"""Run the gate: every stage from gate.yaml, one verdict line per stage, one exit code.

A stage that has a check and does not make it for a layer or a file says so with
``GateContext.skip``: the report prints a ``not checked`` line under the stage. Such a line
never changes the verdict of the stage or of the gate."""

import importlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cached_property
from importlib import resources
from pathlib import Path

from factmodel.core.derived import Derived, derive_model, render
from factmodel.io.yaml_strict import Document, loads
from factmodel.model.loader import LoadIssue, LoadResult, Model, inspect_model
from factmodel.model.types import Entity
from factmodel.schemas.build import SCHEMA_VERSION

# Loader stages after which the model is not safe to compute from.
BLOCKING_STAGES = ("yaml", "schema", "derived-not-authored", "references")

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"


@dataclass(frozen=True)
class StageSpec:
    name: str
    module: str
    enabled: bool


def on_one_line(name: str) -> str:
    """A file name as it is printed: a character that is not printable (a line break, a tab,
    another control character) is written as its escape, so the name stays on its line."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in name)


@dataclass(frozen=True)
class NotChecked:
    """A check a stage has and did not make for a layer or a file, with the reason. It is
    printed under the stage, on one line, and never changes a verdict."""

    stage: str
    file: str
    what: str
    why: str

    def __str__(self) -> str:
        return f"not checked: {on_one_line(self.file)}: {self.what} ({self.why})"


@dataclass(frozen=True)
class StageResult:
    name: str
    verdict: str
    issues: tuple[LoadIssue, ...]
    not_checked: tuple[NotChecked, ...] = ()


@dataclass(frozen=True)
class GateReport:
    stages: tuple[StageResult, ...]
    # notes that never fail the gate, for example a schema_version difference
    warnings: tuple[str, ...] = ()
    # lines printed before the verdict that never change it, for example the changes since
    # the previous release
    listed: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return all(stage.verdict == PASS for stage in self.stages)

    @property
    def failed(self) -> list[str]:
        return [stage.name for stage in self.stages if stage.verdict == FAIL]

    @property
    def not_checked(self) -> list[NotChecked]:
        return [note for stage in self.stages for note in stage.not_checked]

    def lines(self) -> Iterator[str]:
        for stage in self.stages:
            count = f" ({len(stage.issues)})" if stage.issues else ""
            note = " (blocked by an earlier stage)" if stage.verdict == SKIP else ""
            yield f"{stage.verdict}  {stage.name}{count}{note}"
            for issue in stage.issues:
                yield f"      {issue}"
            for skipped in stage.not_checked:
                yield f"      {skipped}"
        for warning in self.warnings:
            yield f"WARN  {warning}"
        yield from self.listed
        yield "gate: pass" if self.passed else "gate: fail"


class GateContext:
    """What every stage reads: the loader result, and derived values when they are safe."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.result: LoadResult = inspect_model(self.root, report_not_read=True)
        self.not_checked: list[NotChecked] = []

    @property
    def model(self) -> Model:
        return self.result.model

    @cached_property
    def blocked(self) -> bool:
        return any(issue.stage in BLOCKING_STAGES for issue in self.result.issues)

    @cached_property
    def derived(self) -> Derived | None:
        if self.blocked:
            return None
        return derive_model(self.result.model)

    @cached_property
    def generated(self) -> dict[str, str] | None:
        return render(self.derived) if self.derived is not None else None

    @cached_property
    def entity_files(self) -> dict[str, str]:
        """Entity ID to the path of its file, for entities that loaded."""
        return {f.obj.id: f.path for f in self.result.model.files if isinstance(f.obj, Entity)}

    def documents(self) -> Iterator[tuple[str, Document]]:
        for f in self.result.model.files:
            yield f.path, f.document

    def skip(self, stage: str, file: str, what: str, why: str) -> None:
        """Note a check the stage did not make for a layer or a file."""
        self.not_checked.append(NotChecked(stage, file, what, why))

    def issue(
        self,
        stage: str,
        code: str,
        file: str,
        location: list[str | int],
        message: str,
        hint: str,
    ) -> LoadIssue:
        doc = next((d for name, d in self.documents() if name == file), None)
        line, column = doc.position(location) if doc else (1, 1)
        return LoadIssue(stage, code, file, line, column, message, hint)


def stage_specs() -> list[StageSpec]:
    text = resources.files("factmodel.gate").joinpath("gate.yaml").read_text(encoding="utf-8")
    data = loads(text, "gate.yaml").data
    return [StageSpec(s["name"], s["module"], bool(s["enabled"])) for s in data["stages"]]


def _runner(spec: StageSpec) -> Callable[[GateContext], list[LoadIssue] | None]:
    module = importlib.import_module(spec.module)
    run: Callable[[GateContext], list[LoadIssue] | None] = module.run
    return run


def run_gate(
    root: Path, only: str | None = None, stages: tuple[str, ...] | None = None
) -> GateReport:
    """Run every enabled stage, only the named one, or the listed ones (a release check)."""
    specs = [s for s in stage_specs() if s.enabled]
    if stages is not None:
        specs = [s for s in specs if s.name in stages]
    if only is not None:
        specs = [s for s in specs if s.name == only]
        if not specs:
            raise ValueError(f"unknown or disabled stage {only!r}")
    ctx = GateContext(root)
    results = []
    for spec in specs:
        issues = _runner(spec)(ctx)
        # by file, and for one file in the order the stage said them, each once
        said = dict.fromkeys(n for n in ctx.not_checked if n.stage == spec.name)
        skipped = tuple(sorted(said, key=lambda n: n.file))
        if issues is None:
            results.append(StageResult(spec.name, SKIP, ()))
        else:
            ordered = tuple(sorted(issues, key=lambda i: (i.file, i.line, i.column, i.message)))
            results.append(StageResult(spec.name, FAIL if ordered else PASS, ordered, skipped))
    return GateReport(tuple(results), _version_warnings(ctx))


def _version_warnings(ctx: GateContext) -> tuple[str, ...]:
    """A model whose schema_version differs from the installed schemas while every file
    validates: the gate passes and says so (spec/VERSIONING.md). Nothing rewrites the key."""
    config = ctx.model.config
    recorded = config.schema_version if config is not None else None
    if recorded is None or recorded == SCHEMA_VERSION:
        return ()
    if any(issue.stage in ("yaml", "schema") for issue in ctx.result.issues):
        return ()
    return (
        f"schema_version {recorded} differs from the installed schemas {SCHEMA_VERSION}; "
        "every file validates (see fact migrate)",
    )
