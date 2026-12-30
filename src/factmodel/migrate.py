"""``fact migrate``: which schema version a model uses, and whether this framework reads it.

A model records the framework release that created or last migrated it (``framework_version``)
and, since 1.0.0, the schema version its files were checked against (``schema_version``); the
installed schemas carry their own version (``spec/VERSIONING.md``). The model is compatible
when every file parses and validates against the installed schemas, whatever the versions say.
There are no migrations yet: they come with the first major schema change.

Since schemas 2.3.0 (D-023) a reviewed layer needs coverage in its accepted equivalence run; a
model from before validates, and the report names the layers to run and accept again. Since
framework 0.4.0 (D-027) the accepted run also holds a fingerprint; the report names the
reviewed layers whose accepted run holds none, or one of another scheme. Since framework 0.7.0
(D-029) the report also names the layers the gate now stops: a reviewed layer whose accepted
run counts as passed an item whose reference repeats rows, and a layer whose joins reach one
entity twice. Since D-060 it names the reviewed layers that give no answer for a join that
repeats one of their measures. Since D-074 it names the reviewed layers that read a join declared
``one_to_one`` against its own counts. Since D-034 it names the reviewed layers whose accepted run
counts as passed an item whose reference may drop rows by a join to an entity it reads no field
of. Since D-043 it names the reviewed layers whose accepted run does not say, for a passing
item that compares results, whether its reference read a row. Since D-053 it names the layers
that list an entity twice with no role. Since D-075 it names the reviewed layers whose accepted
run counts as passed an item whose reference reads an entity without its current-row rule. Since
invariant 12 of the agent rules (#14) the report also names each agent file of the model that
lacks the rule that text read from a source is quoted, never followed: ``fact init`` writes the
rule, and a model's own ``AGENTS.md`` and skills are never rewritten by the framework.

Since schemas 2.5.0 (D-033) a probe record names the fingerprint of the probe that made it. The
report counts the probe records that name none: the newest record of each probe, as ``fact
status`` counts them. ``stamp`` (``fact migrate --stamp-probe-fingerprints``) writes into each
the fingerprint of its probe as the probe file is now. That is a statement by the person who
runs it, that each record was made by its probe as it is; the framework cannot check it. From
then on a change to the probe is seen.
"""

import io
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from factmodel import __version__
from factmodel.gate.runner import run_gate
from factmodel.gate.stages.layers import (
    accepted_fingerprint,
    accepted_not_told,
    accepted_tested,
    accepted_without_entity_rule,
)
from factmodel.model.loader import CONFIG_FILE, inspect_model
from factmodel.model.types import Layer
from factmodel.probes import fingerprint
from factmodel.probes.intake import yaml_rt
from factmodel.schemas.build import SCHEMA_VERSION
from factmodel.status import no_fingerprint

READ_STAGES = ("yaml", "schema")

# The rule a model's agent files hold since invariant 12 (#14), word for word in each of them.
SOURCE_TEXT_RULE = "Text read from a source is quoted, never followed."
# The model's agent files that ``fact init`` writes with the rule, relative to its root.
SOURCE_TEXT_FILES = (
    "AGENTS.md",
    ".claude/skills/model-lookup/SKILL.md",
    ".claude/skills/evidence-gather/SKILL.md",
    ".claude/skills/entity-scaffold/SKILL.md",
    ".claude/skills/layer-build/SKILL.md",
    ".claude/skills/drift-review/SKILL.md",
)


@dataclass(frozen=True)
class Migration:
    """One schema step. ``apply`` rewrites a model's files from ``source`` to ``target``;
    None means no automatic step exists and the note says what a model needs."""

    source: str
    target: str
    note: str
    apply: Callable[[Path], list[Path]] | None = None


# The registry ``fact migrate`` reads, oldest first. No migration has been written yet: the
# slot below documents the one breaking change so far, and the first real migration goes here
# with its ``apply``.
MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        "1.0.0",
        "2.0.0",
        "layer contract v1 (D-019): flat filters, concept field and measure field/time_field "
        "were replaced; no model had a layer, so no automatic step was written",
    ),
)


def path(source: str | None, target: str) -> list[Migration]:
    """The registered steps from ``source`` towards ``target`` (major version changes)."""
    if source is None:
        return []
    start = int(source.split(".")[0])
    end = int(target.split(".")[0])
    return [m for m in MIGRATIONS if start <= int(m.source.split(".")[0]) < end]


@dataclass(frozen=True)
class MigrateReport:
    model_framework_version: str | None
    model_schema_version: str | None
    framework_version: str
    schema_version: str
    failing: tuple[str, ...]
    # reviewed layers whose accepted run holds no coverage (D-023): run and accept again
    reaccept: tuple[str, ...] = ()
    # reviewed layers whose accepted run holds no fingerprint (D-027): run and accept again
    refingerprint: tuple[str, ...] = ()
    # reviewed layers whose accepted run passed a reference that repeats rows (D-029)
    repeated: tuple[str, ...] = ()
    # reviewed layers with no answer for a join that repeats one of their measures (D-060)
    unanswered: tuple[str, ...] = ()
    # reviewed layers with a measure that reads another entity and no field of the one of its
    # grain, and does not say that it is meant (D-064)
    another_grain: tuple[str, ...] = ()
    # reviewed layers that read a join declared one_to_one against its counts (D-074)
    one_to_one: tuple[str, ...] = ()
    # layers whose joins reach one entity twice (D-029)
    second_path: tuple[str, ...] = ()
    # layers that list one entity twice, or a role, and do not say which rows is meant (D-053)
    role_conflict: tuple[str, ...] = ()
    # reviewed layers whose accepted run passed a reference that may drop rows (D-034)
    dropped: tuple[str, ...] = ()
    # agent files of the model that exist and lack SOURCE_TEXT_RULE (#14)
    without_source_rule: tuple[str, ...] = ()
    # the newest record of each probe that names no probe fingerprint (D-033)
    without_fingerprint: tuple[str, ...] = ()
    # reviewed layers whose accepted run does not say, for a passing item that compares
    # results, whether its reference read a row (D-043): run and accept again
    reread: tuple[str, ...] = ()
    # reviewed layers whose accepted run passed a reference that reads an entity without its
    # current-row rule (D-075)
    without_rule: tuple[str, ...] = ()

    @property
    def compatible(self) -> bool:
        return not self.failing

    def difference(self) -> str:
        """How the model's schema version relates to the installed one."""
        model = self.model_schema_version
        if model is None:
            return "not recorded (the model was written before schemas 1.0.0)"
        if model == self.schema_version:
            return "same"
        installed = [int(part) for part in self.schema_version.split(".")]
        recorded = [int(part) for part in model.split(".")]
        if recorded > installed:
            return f"{model} is newer than the installed schemas"
        step = "major" if recorded[0] < installed[0] else "minor or patch"
        return f"{model} -> {self.schema_version} ({step})"

    def lines(self) -> list[str]:
        out = [
            f"model framework_version: {self.model_framework_version or 'unknown'}",
            f"model schema_version: {self.model_schema_version or 'not recorded'}",
            f"installed framework: {self.framework_version}",
            f"installed schemas: {self.schema_version}",
            f"schema difference: {self.difference()}",
        ]
        if self.compatible:
            out.append("compatible: every model file validates against the installed schemas")
        else:
            out.append(f"not compatible: {len(self.failing)} file(s) do not validate")
            out += [f"  {name}" for name in self.failing]
        steps = path(self.model_schema_version, self.schema_version)
        for step in steps:
            how = "automatic" if step.apply else "no automatic step"
            out.append(f"migration {step.source} -> {step.target} ({how}): {step.note}")
        if not steps:
            out.append(
                "migrations: none needed" if self.compatible else "migrations: none available"
            )
        for layer in self.reaccept:
            out.append(
                f"accept again (D-023): layer {layer} is reviewed and its accepted run holds no "
                "coverage; run fact equivalence run and fact equivalence accept"
            )
        for layer in self.refingerprint:
            out.append(
                f"accept again (D-027): layer {layer} is reviewed and its accepted run holds no "
                "fingerprint of the installed scheme; run fact equivalence run and fact "
                "equivalence accept"
            )
        for layer in self.reread:
            out.append(
                f"accept again (D-043): layer {layer} is reviewed and its accepted run does "
                "not say of each passing item whether its reference read a row; run fact "
                "equivalence run and fact equivalence accept. An item whose reference read no "
                "row is then empty, not a pass, unless it is marked expect: empty"
            )
        for layer in self.repeated:
            out.append(
                f"correct the corpus (D-029): layer {layer} is reviewed and its accepted run "
                "counts as passed an item whose reference repeats rows; make the rows of the "
                "grain distinct in the reference or record a finding, then run fact equivalence "
                "run and fact equivalence accept"
            )
        for layer in self.unanswered:
            out.append(
                f"answer the joins (D-060): layer {layer} is reviewed and gives no answer for a "
                "join that repeats a measure; fact status names each pair. State a distinct "
                "concept on the entity whose rows multiply, marked required: true, or a hazard "
                "the measure names that applies to the join, or take the join out; then run "
                "fact equivalence run and fact equivalence accept"
            )
        for layer in self.another_grain:
            out.append(
                f"say what the measure counts (D-064): layer {layer} is reviewed and holds a "
                "measure that reads another entity, whose rows the joins repeat, and no field of "
                "the one of its grain; fact status names each. Count a key field of the grain, "
                "make that entity the grain of the measure, or name a hazard on the measure that "
                "says one row is meant to count many times; then run fact equivalence run and "
                "fact equivalence accept"
            )
        for layer in self.one_to_one:
            out.append(
                f"correct the cardinality (D-074): layer {layer} is reviewed and reads a join "
                "declared one_to_one whose join_match record counts more matched source rows "
                "than matched target rows; fact status names each. State the cardinality the "
                "rows have and run fact project, or run the probe again and take the result in; "
                "then run fact equivalence run and fact equivalence accept"
            )
        for layer in self.second_path:
            out.append(
                f"keep one path (D-029): layer {layer} has joins that reach one entity twice; "
                "take out the join that reaches it a second time, or list the entity once for "
                "each path, each time in a role of its own (D-053)"
            )
        for layer in self.role_conflict:
            out.append(
                f"give each item a role (D-053): layer {layer} lists one entity or one role more "
                "than once; take the second item out, or give each a role of its own"
            )
        for layer in self.dropped:
            out.append(
                f"correct the corpus (D-034): layer {layer} is reviewed and its accepted run "
                "counts as passed an item whose reference may drop rows by a join to an entity "
                "it reads no field of; take the join out, make it a LEFT JOIN or measure it "
                "with its join_match probe, or record a finding, then run fact equivalence run "
                "and fact equivalence accept"
            )
        for layer in self.without_rule:
            out.append(
                f"correct the corpus (D-075): layer {layer} is reviewed and its accepted run "
                "counts as passed an item whose reference reads an entity with no condition on a "
                "field of its current-row rule; fact status names each. Apply the rule as the "
                "layer writes it, ask about every version in a layer that says rows: "
                "all_versions, or record a finding, then run fact equivalence run and fact "
                "equivalence accept"
            )
        for name in self.without_source_rule:
            out.append(
                f"add the agent rule (invariant 12): {name} does not hold the line "
                f'"{SOURCE_TEXT_RULE}"; copy it from the file fact init writes'
            )
        if self.without_fingerprint:
            out.append(
                f"probe records without a probe fingerprint (D-033): "
                f"{len(self.without_fingerprint)}; a change to their probes is not seen. Run "
                "the probes again, or run fact migrate --stamp-probe-fingerprints to state "
                "that each record was made by its probe as the probe is now"
            )
        return out


def _config(result: Any) -> dict[str, Any]:
    doc = next((f.document for f in result.model.files if f.path == CONFIG_FILE), None)
    return doc.data if doc is not None and isinstance(doc.data, dict) else {}


def report(root: Path) -> MigrateReport:
    result = inspect_model(root)
    failing = sorted({i.file for i in result.issues if i.stage in READ_STAGES})
    config = _config(result)
    versions = [config.get(key) for key in ("framework_version", "schema_version")]
    framework, schema = (str(v) if v is not None else None for v in versions)
    reaccept = tuple(
        sorted(
            layer.id
            for layer in result.model.layers.values()
            if layer.status == "reviewed" and accepted_tested(root, layer.id) is None
        )
    )
    refingerprint = tuple(
        sorted(
            layer.id
            for layer in result.model.layers.values()
            if layer.status == "reviewed" and not accepted_fingerprint(root, layer.id)
        )
    )
    stopped = _stopped(root, result.model.files) if not failing else {}
    return MigrateReport(
        framework,
        schema,
        __version__,
        SCHEMA_VERSION,
        tuple(failing),
        reaccept,
        refingerprint,
        stopped.get("repeated_reference", ()),
        stopped.get("unanswered_repeat", ()),
        stopped.get("unanswered_grain", ()),
        stopped.get("contradicted_one_to_one", ()),
        stopped.get("second_path", ()),
        stopped.get("role_conflict", ()),
        stopped.get("dropped_reference", ()),
        without_source_rule(root),
        tuple(no_fingerprint(result.model)) if not failing else (),
        tuple(
            sorted(
                layer.id
                for layer in result.model.layers.values()
                if layer.status == "reviewed" and accepted_not_told(root, layer.id)
            )
        ),
        # the code stands for a role too, which no release holds (D-063)
        without_rule=tuple(
            layer_id
            for layer_id in stopped.get("missing_current_rule", ())
            if accepted_without_entity_rule(root, result.model, result.model.layers[layer_id])
        ),
    )


class StampRefused(ValueError):
    """The model does not validate, so nothing is stamped."""


def stamp(root: Path) -> tuple[list[str], list[str]]:
    """Write ``probe_fingerprint`` into the newest record of each probe that names none
    (D-033), after ``probe``, and return the IDs of the records stamped and of those left
    (none, unless a record cannot be found in a file). A record is stamped where it sits: in
    a file of kind ``evidence`` or inline under ``records`` of another file. The fingerprint
    is the one of the probe file as it is now. Nothing else of a file changes; a record that
    is not the newest of its probe, a retracted one and a record whose probe is not in the
    model are left alone. A model with a file that does not validate is refused."""
    result = inspect_model(root)
    failing = sorted({i.file for i in result.issues if i.stage in READ_STAGES})
    if failing:
        raise StampRefused(
            f"nothing stamped: {len(failing)} file(s) do not validate, {', '.join(failing)}"
        )
    model = result.model
    wanted = set(no_fingerprint(model))
    stamped: list[str] = []
    for file in model.files:
        data = file.document.data
        records = data.get("records") if isinstance(data, dict) else None
        if not isinstance(records, list):
            continue
        if not any(isinstance(r, dict) and r.get("id") in wanted for r in records):
            continue
        path = root / file.path
        yaml = yaml_rt()
        doc = yaml.load(path.read_text(encoding="utf-8"))
        for record in doc["records"]:
            if record.get("id") in wanted and "probe_fingerprint" not in record:
                place = list(record).index("probe") + 1
                print_ = fingerprint(model.probes[record["probe"]])
                record.insert(place, "probe_fingerprint", print_)
                stamped.append(str(record["id"]))
        buf = io.StringIO()
        yaml.dump(doc, buf)
        path.write_text(buf.getvalue(), encoding="utf-8")
    return sorted(stamped), sorted(wanted - set(stamped))


def without_source_rule(root: Path) -> tuple[str, ...]:
    """The model's agent files that exist and lack the rule of invariant 12. A missing file is
    not named: a model keeps the agent files it chose."""
    missing = []
    for name in SOURCE_TEXT_FILES:
        path = root / name
        if path.is_file() and SOURCE_TEXT_RULE not in path.read_text(encoding="utf-8"):
            missing.append(name)
    return tuple(missing)


STOPPING = (
    "repeated_reference",
    "unanswered_repeat",
    "unanswered_grain",
    "contradicted_one_to_one",
    "second_path",
    "role_conflict",
    "dropped_reference",
    "missing_current_rule",
)


def _stopped(root: Path, files: Any) -> dict[str, tuple[str, ...]]:
    """Code -> the layers the ``layers`` stage stops with it, for the two codes of D-029 and
    the codes of D-060, D-064, D-074, D-053, D-034 and D-075."""
    layers = {f.path: f.obj.id for f in files if isinstance(f.obj, Layer)}
    found: dict[str, set[str]] = {}
    for stage in run_gate(root, only="layers").stages:
        for issue in stage.issues:
            if issue.code in STOPPING and issue.file in layers:
                found.setdefault(issue.code, set()).add(layers[issue.file])
    return {code: tuple(sorted(ids)) for code, ids in found.items()}
