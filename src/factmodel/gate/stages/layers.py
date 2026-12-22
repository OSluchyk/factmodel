"""Gate stage `layers`: a semantic layer that breaks its contract (D-019).

The loader already checks that the IDs a layer names exist (stage `references`). This stage
checks what a consumer relies on: the consumer exists; current-row rules match the entities;
joins are resolved relationships between entities the layer reads; concepts and measures parse
and use only the layer's fields; every inherited hazard is listed; a measure that excludes
suppressed cells names its companion; a reviewed layer has an accepted equivalence run.

D-038: the fields a measure is not aggregated over are fields of its grain; each rule of no
value names a predicate concept over the measure's grain entity and another measure of that
entity as its companion, each once in the measure; a ``companion`` key beside the rules names
the companion of one of them.

D-021: the verdict of an accepted run follows from its items. The stage computes it again from
the items, with the harness's own functions, and a run that says another thing than its items
give proves nothing: the D-023 and D-029 checks against it are skipped.

The coverage of the run follows from its items and the references of the corpus in the same
way, and is computed again where the stage opens the corpus.

D-023: every ``untested`` entry names an element of the layer, once. A reviewed layer's
accepted run holds coverage; every enforced element (entities, evaluated joins, field concepts,
measures) that no passing item uses has an ``untested`` entry; and no entry names an enforced
element that a passing item uses.

D-027: a reviewed layer's accepted run holds the fingerprint of the files it read, and the
fingerprint of the files now is the same. When it is not, the run no longer describes the
layer and the D-023 checks against it are skipped.

D-034: the accepted run of a reviewed layer may not count as passed an item whose reference may
drop rows by a join to an entity it reads no field of (``dropped_reference``).
"""

import json
from collections.abc import Callable, Iterator
from pathlib import Path

from factmodel.core import fan_out
from factmodel.equivalence import fingerprint as prints
from factmodel.equivalence import harness
from factmodel.equivalence import trace as tracing
from factmodel.equivalence.corpus import CorpusError, read_corpus
from factmodel.gate.runner import GateContext
from factmodel.model import joins
from factmodel.model import uses as layer_uses
from factmodel.model.loader import LoadIssue, Model
from factmodel.model.types import Hazard, Layer, Measure

STAGE = "layers"
HINTS = {
    "missing_consumer": "add semantic/<layer-id>/consumer.yaml with this id, listing the layer",
    "current_row_rule": "copy the entity's current_row_rule exactly (null when it has none)",
    "unknown_concept": "name a concept of this layer",
    "unresolved_join": "resolve the relationship first; a layer never joins an unresolved link",
    "join_outside_layer": "list both ends of the join under entities",
    "repeated_reference": (
        "make the rows of the grain distinct in the reference before the aggregate, or record a "
        "finding on the item; then run fact equivalence run and fact equivalence accept (D-029)"
    ),
    "dropped_reference": (
        "take the join out of the reference, make it a LEFT JOIN, or run the join_match probe "
        "of the relationship where every row finds a partner; or record a finding on the item; "
        "then run fact equivalence run and fact equivalence accept (D-034)"
    ),
    "second_path": (
        "keep one path to the entity: a layer names a field as <entity>.<field> and cannot say "
        "which of two roles it means (D-029)"
    ),
    "outside_layer": "read only entities the layer lists under entities",
    "bad_expression": "write <entity>.<field> columns of the layer's entities (D-017 form)",
    "missing_hazard": "list the hazard under hazards; the layer inherits it",
    "measure_hazard": "list the measure's hazards under the layer's hazards too",
    "missing_companion": "name the measure that counts the suppressed cells in companion",
    "missing_evidence": "cite an existing evidence record",
    "not_accepted": "run fact equivalence run and fact equivalence accept, or keep status draft",
    "unknown_untested": "name an element of this layer, once, with its kind (D-023)",
    "no_coverage": (
        "run fact equivalence run and fact equivalence accept again: the accepted run predates "
        "coverage, or the layer changed since (D-023)"
    ),
    "missing_reason": (
        "add a corpus item that passes and uses the element, remove the element, or add an "
        "untested entry with the reason (D-023)"
    ),
    "stale_untested": "a passing item uses the element now: remove its untested entry (D-023)",
    "no_fingerprint": (
        "run fact equivalence run and fact equivalence accept again: the accepted run predates "
        "fingerprints, or this framework fingerprints by another scheme (D-027)"
    ),
    "stale_accepted": (
        "the files changed since the accepted run: run fact equivalence run and fact "
        "equivalence accept again. Every file in the folder of the consumer's interface counts, "
        "tracked by git or not (D-027)"
    ),
    "inconsistent_accepted": (
        "run fact equivalence run and fact equivalence accept again; equivalence/accepted.json "
        "is written by fact equivalence accept only, never by hand (D-021)"
    ),
    "bad_values_table": "give every row one value per column, or name a layer entity's fields",
    "bad_rollup": (
        "name a resolved single-target hierarchy, a grain field and a predicate concept (D-020)"
    ),
    "bad_non_additive": "name fields of the measure's grain in non_additive_over (D-038)",
    "bad_no_value_rule": (
        "in each no_value_when rule name a predicate concept over the measure's grain entity "
        "and another measure of that entity as companion, each once in the measure; a companion "
        "key beside the rules names the companion of one of them (D-038)"
    ),
}
ACCEPTED = Path("equivalence") / "accepted.json"
Issue = Callable[[str, list[str | int], str], LoadIssue]


def _runs(root: Path) -> dict[str, dict[str, object]]:
    path = root / ACCEPTED
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    layers = (data.get("layers") or {}) if isinstance(data, dict) else {}
    return {k: v for k, v in layers.items() if isinstance(v, dict)}


def _accepted(root: Path) -> set[str]:
    """Layers whose accepted equivalence run proved them (D-021)."""
    return {k for k, v in _runs(root).items() if v.get("proven") is True}


def accepted_tested(root: Path, layer_id: str) -> set[tuple[str, str]] | None:
    """(kind, id) of the elements a passing item uses in the layer's accepted run; None when
    that run holds no coverage of the D-023 form."""
    coverage = _runs(root).get(layer_id, {}).get("coverage")
    if not isinstance(coverage, dict) or not isinstance(coverage.get("tested"), list):
        return None
    return {tracing.parse_label(str(label)) for label in coverage["tested"]}


def accepted_fingerprint(root: Path, layer_id: str) -> bool:
    """Whether the layer's accepted run holds a fingerprint of the installed scheme (D-027)."""
    return prints.unusable(_runs(root).get(layer_id, {}).get("fingerprint")) is None


def _untested(ctx: GateContext, layer: Layer, issue: Issue) -> Iterator[LoadIssue]:
    """D-023 checks: entries name elements of the layer; a reviewed layer explains every
    enforced element that its accepted run does not test."""
    forms = {(kind, element_id): form for kind, element_id, form in tracing.forms(layer, ctx.model)}
    seen: set[tuple[str, str]] = set()
    entries = layer.untested or []
    for i, entry in enumerate(entries):
        key = (entry.kind, entry.id)
        if key not in forms:
            yield issue(
                "unknown_untested",
                ["untested", i],
                f"{entry.kind} {entry.id!r} is not in the layer",
            )
        elif key in seen:
            yield issue(
                "unknown_untested", ["untested", i], f"{entry.kind} {entry.id!r} is listed twice"
            )
        seen.add(key)
    if layer.status != "reviewed" or layer.id not in _accepted(ctx.root):
        return
    stale = list(_fingerprint(ctx, layer, issue))
    if stale:
        yield from stale
        return
    contradicted = list(_consistent(ctx, layer, issue))
    if contradicted:
        yield from contradicted
        return
    yield from _repeated_references(ctx, layer, issue)
    tested = accepted_tested(ctx.root, layer.id)
    if tested is None:
        message = f"the accepted run of {layer.id!r} holds no coverage (D-023)"
        yield issue("no_coverage", ["status"], message)
        return
    enforced = {
        k
        for k, form in forms.items()
        if tracing.evaluated(k[0], form) and tracing.enforced(k[0], form)
    }
    for kind, element_id in sorted(enforced - tested - seen):
        message = (
            f"no passing corpus item uses {kind} {element_id!r} and no untested entry says why"
        )
        yield issue("missing_reason", ["untested"] if entries else ["id"], message)
    for i, entry in enumerate(entries):
        key = (entry.kind, entry.id)
        if key in enforced and key in tested:
            message = f"a passing corpus item uses {entry.kind} {entry.id!r}"
            yield issue("stale_untested", ["untested", i], message)


def _consistent(ctx: GateContext, layer: Layer, issue: Issue) -> Iterator[LoadIssue]:
    """D-021: the accepted run says what its items give. The corpus gives the item ids, the
    modes and which items carry a known gap or a finding; a corpus named by a pin is not
    opened, and then the run is compared with its own items only. Regressions are not
    computed again: they need the run before this one.

    D-023: the coverage of the run is what its items give too. It is computed again from the
    references of the corpus, so for a corpus named by a pin it is taken as written."""
    folder = prints.corpus_folder(ctx.root, ctx.model, layer)
    corpus = None
    if not prints.pinned(ctx.model, layer):
        try:
            corpus = read_corpus(folder) if folder is not None and folder.is_dir() else []
        except CorpusError:
            return  # the fingerprint check has said that the corpus does not read
    run = _runs(ctx.root).get(layer.id, {})
    threshold = harness.threshold_of(ctx.model.consumers.get(layer.consumer))
    found = harness.disagreements(run, layer.id, threshold, corpus)
    if not found and corpus is not None:
        found = harness.coverage_disagreements(run, layer, ctx.model, corpus)
    for what in found:
        message = f"the accepted run of {layer.id!r} contradicts itself: {what}"
        yield issue("inconsistent_accepted", ["status"], message)


def _repeated_references(ctx: GateContext, layer: Layer, issue: Issue) -> Iterator[LoadIssue]:
    """D-029: the accepted run may not count as passed an item whose reference aggregates a
    measure where a join repeats the rows of its grain. D-034: nor one whose reference joins an
    entity it reads no field of by an inner join the model does not show to keep every row.
    Files only: the corpus text, the outcomes of the accepted run and, for D-034, the newest
    ``join_match`` results. A corpus named by a pin is not opened."""
    folder = prints.corpus_folder(ctx.root, ctx.model, layer)
    if prints.pinned(ctx.model, layer) or folder is None or not folder.is_dir():
        return
    items = _runs(ctx.root).get(layer.id, {}).get("items")
    passed = (
        {k for k, v in items.items() if isinstance(v, dict) and v.get("outcome") == "pass"}
        if isinstance(items, dict)
        else set()
    )
    try:
        corpus = read_corpus(folder)
    except CorpusError:
        return  # the fingerprint check has said that the corpus does not read
    dropped = []
    for item in corpus:
        if item.id not in passed:
            continue
        traced = tracing.trace(item.reference, layer, ctx.model)
        if traced.repeated:
            message = (
                f"the accepted run counts {item.id!r} as passed, and its reference repeats "
                f"rows: {'; '.join(traced.repeated)}"
            )
            yield issue("repeated_reference", ["status"], message)
        if traced.dropped:
            message = (
                f"the accepted run counts {item.id!r} as passed, and its reference may drop "
                f"rows: {'; '.join(traced.dropped)}"
            )
            dropped.append(issue("dropped_reference", ["status"], message))
    yield from dropped


def _fingerprint(ctx: GateContext, layer: Layer, issue: Issue) -> Iterator[LoadIssue]:
    """D-027: the accepted run proves the files as they were when it was made."""
    run = _runs(ctx.root).get(layer.id, {})
    recorded = run.get("fingerprint")
    why = prints.unusable(recorded)
    if why is not None:
        message = f"the accepted run of {layer.id!r} {why} (D-027)"
        yield issue("no_fingerprint", ["status"], message)
        return
    assert isinstance(recorded, dict)
    try:
        skip = prints.skipped(ctx.model, layer.id)
        # a corpus named by a pin is held by its pin only, and the gate does not open it
        current = prints.fingerprint(ctx.root, ctx.model, layer.id, read="corpus" not in skip)
        parts = prints.differing(recorded, current, skip)
        named = prints.named(ctx.root, ctx.model, layer.id, run, parts) if parts else ""
    except CorpusError as error:
        message = (
            f"the corpus of {layer.id!r} does not read, so the accepted run cannot match it: "
            f"{error}"
        )
        yield issue("stale_accepted", ["status"], message)
        return
    if parts:
        message = f"the accepted run of {layer.id!r} was made on other files: {named} changed"
        yield issue("stale_accepted", ["status"], message)


def _fields(model: Model, entity: str) -> set[str]:
    found = model.entities.get(entity)
    return {f.path or f.name for f in found.fields} if found is not None else set()


def _no_value_rules(layer: Layer, measure: Measure, i: int, issue: Issue) -> Iterator[LoadIssue]:
    """D-038: what a consumer relies on when it applies the rules of no value of a measure in
    one read of the measure's grain entity and names a column after each companion."""
    rules = measure.no_value_when or []
    concepts = {c.id: c for c in layer.concepts or []}
    measures = {m.id: m for m in layer.measures or []}
    entity = measure.grain.entity
    seen_concepts: set[str] = set()
    seen_companions: set[str] = set()
    for j, rule in enumerate(rules):
        loc: list[str | int] = ["measures", i, "no_value_when", j]
        concept = concepts.get(rule.concept)
        if concept is None or concept.predicate is None:
            message = f"concept {rule.concept!r} is not a predicate concept of the layer"
            yield issue("bad_no_value_rule", [*loc, "concept"], message)
        else:
            try:
                read = {name for name, _ in layer_uses.columns(concept.predicate, "predicate")}
            except joins.JoinError:
                read = set()  # the predicate does not read: bad_expression says so
            if read - {entity}:
                others = ", ".join(sorted(read - {entity}))
                message = (
                    f"the predicate of {rule.concept!r} reads {others}; measure {measure.id!r} "
                    f"is at {entity}"
                )
                yield issue("bad_no_value_rule", [*loc, "concept"], message)
        if rule.concept in seen_concepts:
            message = f"concept {rule.concept!r} is named by two rules of measure {measure.id!r}"
            yield issue("bad_no_value_rule", [*loc, "concept"], message)
        seen_concepts.add(rule.concept)
        companion = measures.get(rule.companion)
        if companion is None or companion.id == measure.id or companion.grain.entity != entity:
            message = f"companion {rule.companion!r} is not another measure at {entity}"
            yield issue("bad_no_value_rule", [*loc, "companion"], message)
        if rule.companion in seen_companions:
            message = (
                f"companion {rule.companion!r} is named by two rules of measure {measure.id!r}"
            )
            yield issue("bad_no_value_rule", [*loc, "companion"], message)
        seen_companions.add(rule.companion)
    if rules and measure.companion is not None and measure.companion not in seen_companions:
        message = (
            f"companion {measure.companion!r} of measure {measure.id!r} is the companion of "
            "none of its no_value_when rules"
        )
        yield issue("bad_no_value_rule", ["measures", i, "companion"], message)


# the parts of a layer whose fields pass on their hazards to it; join, rollup, current-row and
# values-table fields do not
HAZARD_KINDS = frozenset(
    {
        "concept field",
        "concept distinct",
        "concept predicate",
        "measure expression",
        "measure grain",
        "measure time",
    }
)


def inherited_hazards(model: Model, layer: Layer) -> dict[str, str]:
    """Active hazards the layer inherits, with the fact each comes from."""
    entities = {e.entity for e in layer.entities}
    used = {
        (use.entity, use.address)
        for use in layer_uses.read(layer, model.entities).uses
        if use.kind in HAZARD_KINDS
    }
    found: dict[str, str] = {}
    for entity_id in sorted(entities):
        entity = model.entities.get(entity_id)
        if entity is None:
            continue
        for hazard in entity.hazards or []:
            found.setdefault(hazard, entity_id)
        for fld in entity.fields:
            if (entity_id, fld.path or fld.name) in used:
                for hazard in fld.hazards or []:
                    found.setdefault(hazard, f"{entity_id}.{fld.path or fld.name}")
    for ref in layer.joins or []:
        pair = model.relationships.get(ref)
        if pair is not None:
            for hazard in pair[1].hazards or []:
                found.setdefault(hazard, ref)
    for register in model.hazards.values():
        if _active(register):
            for ref in register.applies_to:
                if ref in entities or ref in (layer.joins or []):
                    found.setdefault(register.id, ref)
    return {h: src for h, src in found.items() if h in model.hazards and _active(model.hazards[h])}


def _active(hazard: Hazard) -> bool:
    return hazard.status == "active"


def _check(ctx: GateContext, layer: Layer, path: str) -> Iterator[LoadIssue]:
    model = ctx.model

    def issue(code: str, loc: list[str | int], message: str) -> LoadIssue:
        return ctx.issue(STAGE, code, path, loc, message, HINTS[code])

    consumer = model.consumers.get(layer.consumer)
    if consumer is None or layer.id not in consumer.layers:
        yield issue("missing_consumer", ["consumer"], f"no consumer {layer.consumer!r} lists it")
    entities = {e.entity for e in layer.entities}
    concepts = {c.id for c in layer.concepts or []}
    for i, item in enumerate(layer.entities):
        entity = model.entities.get(item.entity)
        if entity is not None and item.current_row_rule != entity.keys.current_row_rule:
            message = f"current_row_rule of {item.entity!r} differs from the entity's"
            yield issue("current_row_rule", ["entities", i, "current_row_rule"], message)
        for j, ref in enumerate(item.default_filters or []):
            if ref not in concepts:
                loc: list[str | int] = ["entities", i, "default_filters", j]
                yield issue("unknown_concept", loc, f"concept {ref!r} not in this layer")
    for i, ref in enumerate(layer.joins or []):
        pair = model.relationships.get(ref)
        if pair is None:
            continue
        source, rel = pair
        if rel.status is not None:
            yield issue("unresolved_join", ["joins", i], f"relationship {ref!r} is unresolved")
        ends = {source.id, *rel.targets}
        if not ends <= entities:
            missing = ", ".join(sorted(ends - entities))
            yield issue("join_outside_layer", ["joins", i], f"{ref!r} reaches {missing}")

    for ref, entity_id in fan_out.second_paths(model, layer):
        i = (layer.joins or []).index(ref)
        again = "itself" if model.relationships[ref][0].id == entity_id else "a second time"
        message = f"{ref!r} reaches {entity_id!r} {again}: the layer reads it in two roles"
        yield issue("second_path", ["joins", i], message)

    def expression(loc: list[str | int], text: str) -> Iterator[LoadIssue]:
        try:
            columns = layer_uses.columns(text, str(loc[-1]))
        except joins.JoinError as error:
            yield issue("bad_expression", loc, f"{text!r}: {error}")
            return
        for entity, address in columns:
            if entity not in entities:
                yield issue("outside_layer", loc, f"{entity!r} is not among the layer's entities")
            elif address not in _fields(model, entity):
                yield issue("bad_expression", loc, f"{entity}.{address} is not a field")

    def within(loc: list[str | int], ref: str) -> Iterator[LoadIssue]:
        entity = layer_uses.split(ref)[0]
        if entity not in entities:
            yield issue("outside_layer", loc, f"{entity!r} is not among the layer's entities")

    for i, concept in enumerate(layer.concepts or []):
        if concept.field:
            yield from within(["concepts", i, "field"], concept.field)
        for j, ref in enumerate(concept.distinct or []):
            yield from within(["concepts", i, "distinct", j], ref)
        if concept.predicate:
            yield from expression(["concepts", i, "predicate"], concept.predicate)
        table = concept.values_table
        if table is not None:
            loc = ["concepts", i, "values_table"]
            for j, row in enumerate(table.rows or []):
                if len(row) != len(table.columns):
                    message = f"row {j} has {len(row)} values for {len(table.columns)} columns"
                    yield issue("bad_values_table", [*loc, "rows", j], message)
            if table.entity is not None:
                if table.entity not in entities:
                    message = f"{table.entity!r} is not among the layer's entities"
                    yield issue("outside_layer", [*loc, "entity"], message)
                else:
                    absent = [c for c in table.columns if c not in _fields(model, table.entity)]
                    if absent:
                        message = f"{table.entity} has no field {', '.join(absent)}"
                        yield issue("bad_values_table", [*loc, "columns"], message)
    measures = {m.id for m in layer.measures or []}
    listed = set(layer.hazards or [])
    for i, measure in enumerate(layer.measures or []):
        yield from expression(["measures", i, "expression"], measure.expression)
        if measure.grain.entity not in entities:
            yield from within(["measures", i, "grain", "entity"], f"{measure.grain.entity}.x")
        if measure.time:
            yield from within(["measures", i, "time", "field"], measure.time.field)
        if measure.formula_source and measure.formula_source not in model.evidence:
            message = f"evidence {measure.formula_source!r} not found"
            yield issue("missing_evidence", ["measures", i, "formula_source"], message)
        for j, hazard in enumerate(measure.hazards or []):
            if hazard not in listed:
                message = f"measure {measure.id!r} names {hazard}, which the layer does not list"
                yield issue("measure_hazard", ["measures", i, "hazards", j], message)
        for j, rollup in enumerate(measure.rollups or []):
            loc = ["measures", i, "rollups", j]
            pair = model.relationships.get(rollup.hierarchy)
            if pair is None or pair[1].status is not None or pair[1].is_target_set:
                message = f"hierarchy {rollup.hierarchy!r} is missing, unresolved or a target set"
                yield issue("bad_rollup", [*loc, "hierarchy"], message)
            if rollup.field not in measure.grain.fields:
                message = f"rollup field {rollup.field!r} is not a grain field"
                yield issue("bad_rollup", [*loc, "field"], message)
            marker = next((c for c in layer.concepts or [] if c.id == rollup.suppressed), None)
            if rollup.suppressed is not None and (marker is None or marker.predicate is None):
                message = f"suppressed {rollup.suppressed!r} is not a predicate concept"
                yield issue("bad_rollup", [*loc, "suppressed"], message)
        if measure.suppressed == "exclude" and measure.companion not in measures:
            message = f"measure {measure.id!r} excludes suppressed cells but names no companion"
            yield issue("missing_companion", ["measures", i], message)
        for j, name in enumerate(measure.non_additive_over or []):
            if name not in measure.grain.fields:
                message = f"{name!r} is not a grain field of measure {measure.id!r}"
                yield issue("bad_non_additive", ["measures", i, "non_additive_over", j], message)
        yield from _no_value_rules(layer, measure, i, issue)
    for hazard, origin in sorted(inherited_hazards(model, layer).items()):
        if hazard not in listed:
            message = f"the layer inherits {hazard} from {origin} but does not list it"
            yield issue("missing_hazard", ["hazards"] if listed else ["id"], message)
    if layer.status == "reviewed" and layer.id not in _accepted(ctx.root):
        message = f"layer {layer.id!r} is reviewed but no accepted equivalence run proves it"
        yield issue("not_accepted", ["status"], message)
    yield from _untested(ctx, layer, issue)


def run(ctx: GateContext) -> list[LoadIssue] | None:
    if ctx.blocked:
        return None
    issues: list[LoadIssue] = []
    for f in ctx.model.files:
        if isinstance(f.obj, Layer):
            issues.extend(_check(ctx, f.obj, f.path))
    return issues
