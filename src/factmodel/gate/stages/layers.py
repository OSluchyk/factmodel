"""Gate stage `layers`: a semantic layer that breaks its contract (D-019).

The loader already checks that the IDs a layer names exist (stage `references`). This stage
checks what a consumer relies on: the consumer exists; current-row rules match the entities;
joins are resolved relationships between entities the layer reads; concepts and measures parse
and use only the layer's fields; every inherited hazard is listed; a measure that excludes
suppressed cells names its companion; a reviewed layer has an accepted equivalence run.

D-071: the concept a measure names under ``applies`` is a predicate concept of the layer that reads
only the entity of the measure's grain, the measure excludes suppressed cells, and its companion
is at the same entity (``bad_applies``). Whether the companion counts the rows the predicate leaves
out is not checked: some of them may be no withheld cell.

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

D-062: nor one whose reference reads an entity whose rows a join of the layer picks, and does
not read the entity that join comes from, or in some place has no condition on a field by which
the join picks (D-068, ``missing_picking_join``). Where the trace cannot tell,
or the reference keeps rows the join leaves out (D-066), a ``not checked`` line names the items and
nothing fails.

D-060: a reviewed layer answers every join that repeats one of its measures, with a required
``distinct`` concept on the entity whose rows multiply or a hazard the measure names
(``unanswered_repeat``). The pairs are those ``fact status`` lists. The model files alone are
read, so the rule holds with no corpus item over the join, and for a corpus named by a pin.

D-064: a reviewed layer says that it is meant when a measure reads another entity and no field of
the one of its grain, and the joins between the two repeat the rows of that entity: the measure
names a hazard that applies to the entity or to one of those joins (``unanswered_grain``). The
model files alone are read here too.

D-074: a join of a reviewed layer declared ``one_to_one`` is not contradicted by the counts of
its ``join_match`` record: more matched source rows than matched target rows force a target row
that meets two source rows (``contradicted_one_to_one``). Counts that cannot be compared are a
``not checked`` line and fail nothing. So are counts that do not contradict it, of a join that is
not built only from plain comparisons, or of a self-reference with ``first_period`` (D-089).

D-053: an entity of a layer copies its current-row rule, or says ``rows: picked_by_join``. Then
no rule applies to it, so its ``current_row_rule`` is null, the entity has a rule that is left
out, and exactly one join of the layer reaches it as its target, a ``many_to_one`` or a
``one_to_one`` to that entity alone (``rows_not_picked``).

D-063: ``rows: all_versions`` says that the layer reads every row of the entity on purpose. No
rule applies, so its ``current_row_rule`` is null too, and the entity has a rule or states
``keys.versions`` (``rows_not_versions``). A measure whose grain is that entity holds a declared
key of it, so that a row of the grain is a version (``version_grain``). Where each declared key
holds a nested field, which a grain cannot name, a ``not checked`` line says so.

D-053 and D-063: an item of ``entities`` may name a role, and the layer then reads the entity by
that name: each check above holds for each role apart (``core/roles.py``). A role is given once
and is not the id of another entity, an entity listed more than once has a role on every item,
and a relationship joins once from each role (``role_conflict``). A join names roles the layer
has, of the entities it joins (``unknown_role``). The accepted run of a reviewed layer may not
count as passed an item whose reference reads such an entity under a name that is none of its
roles (``unknown_role``), or a role with a current-row rule and no condition on a field of the
rule (``missing_current_rule``). Where the trace cannot tell, a ``not checked`` line names the
items.

D-075: nor may it count as passed an item whose reference reads an entity the layer lists once,
with no role, by its current-row rule, and in some place has no condition on a field of the rule
(``missing_current_rule`` too). Where the trace cannot tell, a ``not checked`` line names the items.

D-043: an item that compares results passes only on a reference that read a row, or by
``expect: empty`` on one that read none. An item of the accepted run that says another thing is
part of the D-021 check (``inconsistent_accepted``). A reviewed layer whose accepted run holds a
passing item in such a mode that does not say whether its reference read a row was accepted
before the record, and is run and accepted again (``no_reference_read``).
"""

import json
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

from factmodel.core import fan_out, one_to_one, roles
from factmodel.equivalence import fingerprint as prints
from factmodel.equivalence import harness
from factmodel.equivalence import trace as tracing
from factmodel.equivalence.corpus import CorpusError, CorpusItem, read_corpus
from factmodel.gate.runner import GateContext
from factmodel.model import joins
from factmodel.model import uses as layer_uses
from factmodel.model.loader import LoadIssue, Model
from factmodel.model.types import Entity, Hazard, Layer, LayerEntity, Measure

STAGE = "layers"
HINTS = {
    "missing_consumer": "add semantic/<layer-id>/consumer.yaml with this id, listing the layer",
    "current_row_rule": (
        "copy the entity's current_row_rule exactly (null when it has none, and null with "
        "rows: picked_by_join or all_versions)"
    ),
    "rows_not_picked": (
        "rows: picked_by_join is for an entity with a current-row rule that one join of the "
        "layer reaches as its target, declared many_to_one or one_to_one with a single target; "
        "for any other, leave rows out and copy the rule (D-053)"
    ),
    "rows_not_versions": (
        "rows: all_versions is for an entity that has a current-row rule or states keys.versions "
        "per_change or per_snapshot; for any other, leave rows out (D-063)"
    ),
    "version_grain": (
        "name in grain.fields every field of keys.primary, or of one key of keys.unique: the "
        "layer reads every version of the entity, so a row of the grain is a version (D-063)"
    ),
    "role_conflict": (
        "give each item of an entity the layer lists more than once a role of its own, which is "
        "no id of another entity, and list a relationship once for each role of its source "
        "(D-053, D-063)"
    ),
    "unknown_role": (
        "in the layer, name in from and to of a join a role that an item of the joined entity "
        "has; in a reference, give the table the role as its alias, as in JOIN person AS "
        "person_at_visit, or record a finding on the item, then run fact equivalence run and "
        "fact equivalence accept (D-063)"
    ),
    "unknown_concept": "name a concept of this layer",
    "unresolved_join": "resolve the relationship first; a layer never joins an unresolved link",
    "join_outside_layer": "list both ends of the join under entities",
    "repeated_reference": (
        "make the rows of the grain distinct in the reference before the aggregate, or record a "
        "finding on the item; then run fact equivalence run and fact equivalence accept (D-029)"
    ),
    "unanswered_repeat": (
        "add to the layer a distinct concept on the entity whose rows multiply, marked "
        "required: true, when those rows are duplicates, or a hazard the measure names that "
        "applies to the join; or take the join out of the layer. Then run fact equivalence run "
        "and fact equivalence accept (D-060)"
    ),
    "unanswered_grain": (
        "when the measure counts rows of its grain, count a key field of the grain, as in "
        "COUNT(CASE WHEN person.state = 'A' THEN visit.visit_id END), and not COUNT(*) or a sum "
        "of 1 and 0; when each row of the other "
        "entity is to count once, make it the grain of the measure, and count distinct keys or "
        "answer the join (D-060); when it is meant to count once for each row of the grain, as an "
        "average over visits of the age of a patient does, name a hazard that says so on the "
        "measure and the layer, and that applies to the join or to the entity. Then run fact "
        "equivalence run and fact equivalence accept (D-064)"
    ),
    "contradicted_one_to_one": (
        "state the cardinality the rows have, many_to_one when each source row meets one target "
        "row, and run fact project; or, when the counts are not those of the data of today, run "
        "the join_match probe again and take the result in. Then run fact equivalence run and "
        "fact equivalence accept (D-074)"
    ),
    "dropped_reference": (
        "take the join out of the reference, make it a LEFT JOIN, or run the join_match probe "
        "of the relationship where every row finds a partner; or record a finding on the item; "
        "then run fact equivalence run and fact equivalence accept (D-034)"
    ),
    "missing_picking_join": (
        "read the entity through the join that picks its rows, as the layer declares it, in each "
        "place where the reference reads it; for a question about every version, make a layer or "
        "a role of its own that says rows: all_versions; or record a finding on the item; then "
        "run fact equivalence run and fact equivalence accept (D-062, D-068)"
    ),
    "missing_current_rule": (
        "apply the current-row rule of the role in the reference, as the layer writes it, in ON "
        "or in WHERE; for a question about every version, read a role that says rows: "
        "all_versions; or record a finding on the item; then run fact equivalence run and fact "
        "equivalence accept (D-063)"
    ),
    "second_path": (
        "keep one path to the entity, or list the entity once for each path, each item with a "
        "role of its own, and name the role in the join: {join: <relationship>, to: <role>} "
        "(D-029, D-053)"
    ),
    "outside_layer": "read only entities the layer lists under entities",
    "bad_expression": "write <entity>.<field> columns of the layer's entities (D-017 form)",
    "missing_hazard": "list the hazard under hazards; the layer inherits it",
    "measure_hazard": "list the measure's hazards under the layer's hazards too",
    "missing_companion": "name the measure that counts the suppressed cells in companion",
    "bad_applies": (
        "name in applies a predicate concept of this layer that reads only the entity of the "
        "measure's grain, on a measure with suppressed: exclude and a companion at the same "
        "entity; leave applies out when the default filters are enough (D-071)"
    ),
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
        "run fact equivalence run and fact equivalence accept again. A run accepted with "
        "another version of FactModel can differ this way with no edit, since a newer version "
        "may read a reference another way; so can a file edited by hand: "
        "equivalence/accepted.json is written by fact equivalence accept only (D-021)"
    ),
    "no_reference_read": (
        "run fact equivalence run and fact equivalence accept again: the accepted run does not "
        "say of each passing item whether its reference read a row, as a run made before the "
        "record does not. With results of a script, write the script again first (D-043)"
    ),
    "bad_values_table": "give every row one value per column, or name a layer entity's fields",
    "bad_rollup": (
        "name a resolved single-target hierarchy, a grain field and a predicate concept (D-020)"
    ),
}
# the hint of ``missing_current_rule`` where the reference reads an entity with no role
ENTITY_RULE_HINT = (
    "apply the current-row rule of the entity in the reference, as the layer writes it, in ON or "
    "in WHERE, in each place where the reference reads it; for a question about every version, "
    "make a layer or a role of its own that says rows: all_versions; or record a finding on the "
    "item; then run fact equivalence run and fact equivalence accept (D-075)"
)
# what a finding for a side of the equality form adds where the text, read as an expression, has
# no such finding: an operator with no space around it is part of the name
ONE_NAME = (
    "; a side with no space in it is read as the name of one field: put a space on each side of "
    "an operator to write an expression"
)
# the checks of an accepted run that read the corpus, and so are not made for a corpus named
# by a pin: each is one ``not checked`` line of the stage
PINNED = (
    "that the corpus is the one the accepted run read (D-027)",
    "that the accepted run counts the items of the corpus, with their modes, known gaps and "
    "findings (D-021)",
    "that the accepted run lists as tested what the references of the corpus use (D-023)",
    "that no item the accepted run counts as passed has a reference that repeats rows (D-029)",
    "that no item the accepted run counts as passed has a reference that may drop rows (D-034)",
)
# one more, for a layer with an entity whose rows a join picks
PINNED_PICKED = (
    "that no item the accepted run counts as passed has a reference that reads an entity "
    "without the join that picks its rows (D-062)"
)
# one more, for a layer that reads an entity in a role
PINNED_ROLES = (
    "that no item the accepted run counts as passed has a reference that names no role of an "
    "entity, or reads a role without its current-row rule (D-063)"
)
# one more, for a layer with an entity with no role that is read by its current-row rule
PINNED_RULED = (
    "that no item the accepted run counts as passed has a reference that reads an entity "
    "without its current-row rule (D-075)"
)
ACCEPTED = Path("equivalence") / "accepted.json"
SHOWN = 5  # item ids named in one message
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


def accepted_not_told(root: Path, layer_id: str) -> list[str]:
    """The passing items of the layer's accepted run, in a mode that compares results, that do
    not say whether their reference read a row (D-043)."""
    return harness.passes_not_told(_runs(root).get(layer_id, {}))


def _passed(root: Path, model: Model, layer: Layer) -> list[CorpusItem]:
    """The items of the corpus that the layer's accepted run counts as passed. None for a corpus
    named by a pin, which is not opened, or one that does not read, which the check of the
    fingerprint says."""
    folder = prints.corpus_folder(root, model, layer)
    if prints.pinned(model, layer) or folder is None or not folder.is_dir():
        return []
    items = _runs(root).get(layer.id, {}).get("items")
    if not isinstance(items, dict):
        return []
    passed = {k for k, v in items.items() if isinstance(v, dict) and v.get("outcome") == "pass"}
    try:
        return [item for item in read_corpus(folder) if item.id in passed]
    except CorpusError:
        return []


def accepted_without_entity_rule(root: Path, model: Model, layer: Layer) -> bool:
    """Whether the layer's accepted run counts as passed an item whose reference reads an entity
    with no role without its current-row rule (D-075). A role without its rule is not one."""
    return any(
        tracing.trace(item.reference, layer, model).entity_no_rule
        for item in _passed(root, model, layer)
    )


def _untested(ctx: GateContext, layer: Layer, path: str, issue: Issue) -> Iterator[LoadIssue]:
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
    not_told = accepted_not_told(ctx.root, layer.id)
    if not_told:
        shown = ", ".join(not_told[:SHOWN]) + (", ..." if len(not_told) > SHOWN else "")
        message = (
            f"the accepted run of {layer.id!r} does not say whether the reference read a row "
            f"for {len(not_told)} passing items ({shown}) (D-043)"
        )
        yield issue("no_reference_read", ["status"], message)
    yield from _repeated_references(ctx, layer, path, issue)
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


def _repeated_references(
    ctx: GateContext, layer: Layer, path: str, issue: Issue
) -> Iterator[LoadIssue]:
    """D-029: the accepted run may not count as passed an item whose reference aggregates a
    measure where a join repeats the rows of its grain. D-034: nor one whose reference joins an
    entity it reads no field of by an inner join the model does not show to keep every row.
    D-062: nor one whose reference reads an entity without the join that picks its rows.
    D-063: nor one whose reference names no role, or reads a role without its current-row rule.
    D-075: nor one whose reference reads an entity with no role without its current-row rule.
    Files only: the corpus text, the outcomes of the accepted run and, for D-034, the newest
    ``join_match`` results. A corpus named by a pin is not opened."""
    dropped, unpicked, unverified = [], [], []
    by_role, rule_unverified, entity_unverified = [], [], []
    for item in _passed(ctx.root, ctx.model, layer):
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
        if traced.unpicked:
            message = (
                f"the accepted run counts {item.id!r} as passed, and its reference misses the "
                f"join that picks its rows: {'; '.join(traced.unpicked)}"
            )
            unpicked.append(issue("missing_picking_join", ["status"], message))
        if traced.unverified:
            unverified.append(item.id)
        if traced.no_role:
            message = (
                f"the accepted run counts {item.id!r} as passed, and its reference does not say "
                f"in which role it reads: {'; '.join(traced.no_role)}"
            )
            by_role.append(issue("unknown_role", ["status"], message))
        for missed, hint in (
            (traced.no_rule, HINTS["missing_current_rule"]),
            (traced.entity_no_rule, ENTITY_RULE_HINT),
        ):
            if missed:
                message = (
                    f"the accepted run counts {item.id!r} as passed, and its reference misses the "
                    f"rule that picks its rows: {'; '.join(missed)}"
                )
                found = issue("missing_current_rule", ["status"], message)
                by_role.append(replace(found, hint=hint))
        if traced.rule_unverified:
            rule_unverified.append(item.id)
        if traced.entity_rule_unverified:
            entity_unverified.append(item.id)
    yield from dropped
    yield from unpicked
    yield from by_role
    for ids, what in (
        (unverified, "an entity that its join picks (D-062)"),
        (rule_unverified, "a role that its current-row rule leaves (D-063)"),
        (entity_unverified, "an entity that its current-row rule leaves (D-075)"),
    ):
        if ids:
            shown = ", ".join(ids[:SHOWN]) + (", ..." if len(ids) > SHOWN else "")
            unknown = (
                f"that the reference of {len(ids)} passing items ({shown}) of layer "
                f"{layer.id!r} reads only the rows of {what}"
            )
            why = "the trace cannot tell; fact status says why for each"
            ctx.skip(STAGE, path, unknown, why)


def _unanswered(ctx: GateContext, layer: Layer, path: str, issue: Issue) -> Iterator[LoadIssue]:
    """D-060: a reviewed layer gives an answer for each measure a repeated row changes and each
    join of the layer that repeats the rows of its grain. One finding for each pair that
    ``fact status`` lists with no answer, whatever the cardinality that makes the join repeat.
    A join ``fan_out`` does not evaluate is said to be not checked, and so are the joins only
    it leads to: no pair stands for them."""
    if layer.status != "reviewed":
        return
    at = {m.id: i for i, m in enumerate(layer.measures or [])}
    for answer in fan_out.answers(ctx.model, layer):
        if not answer.answered:
            message = (
                f"{answer.measure} over {answer.join} has {answer.text}: the join repeats the "
                f"rows the measure aggregates, once for each matching row of {answer.multiplier}"
            )
            yield issue("unanswered_repeat", ["measures", at[answer.measure]], message)
    if any(fan_out.row_sensitive(m) for m in layer.measures or []):
        model, seen = roles.view(ctx.model, layer)
        for ref in fan_out.edges(model, seen.join_names)[1]:
            what = (
                f"that the layer answers for each measure that the join {ref!r}, or a join "
                "reached only through it, repeats (D-060)"
            )
            why = "it has a set of targets or joins an entity to itself, and is not evaluated"
            ctx.skip(STAGE, path, what, why)


def _another_grain(ctx: GateContext, layer: Layer, issue: Issue) -> Iterator[LoadIssue]:
    """D-064: a reviewed layer says of each measure that reads another entity and no field of
    the one of its grain that it is meant. One finding for each entry ``fact status`` lists with
    no answer. The gate asks; it does not say that the measure is wrong."""
    if layer.status != "reviewed":
        return
    at = {m.id: i for i, m in enumerate(layer.measures or [])}
    for found in fan_out.at_another_grain(ctx.model, layer):
        if not found.hazards:
            message = (
                f"{found.measure} reads {found.entity} and no field of {found.grain}, the entity "
                f"of its grain: {found.text}, so it may count one row of {found.entity} many "
                "times, and no hazard the measure names says that this is meant"
            )
            yield issue("unanswered_grain", ["measures", at[found.measure]], message)


def _contradicted(ctx: GateContext, layer: Layer, path: str, issue: Issue) -> Iterator[LoadIssue]:
    """D-074: no join of a reviewed layer is declared ``one_to_one`` against its own counts. One
    finding for each relationship, whatever number of roles it joins. ``fact status`` names the
    same relationships for every other layer."""
    if layer.status != "reviewed":
        return
    listed = [j if isinstance(j, str) else j.join for j in layer.joins or []]
    for ref in layer.relationships:
        side = one_to_one.source_side(ctx.model, ref)
        if side is None:
            continue
        if side.unknown is not None:
            what = (
                f"that no target row of the join {ref!r}, declared one_to_one, meets more than "
                "one source row (D-074)"
            )
            ctx.skip(STAGE, path, what, side.unknown)
        elif side.contradicted:
            message = (
                f"layer {layer.id!r} reads {ref!r}, declared one_to_one, and its join_match "
                f"record counts {side.text}: a target row meets more than one source row"
            )
            yield issue("contradicted_one_to_one", ["joins", listed.index(ref)], message)


def _not_opened(ctx: GateContext, layer: Layer, path: str) -> None:
    """Say which checks of the accepted run of a reviewed layer are not made, because a pin
    names its corpus and the gate does not open it."""
    consumer = ctx.model.consumers.get(layer.consumer)
    if consumer is None or consumer.corpus is None or not prints.pinned(ctx.model, layer):
        return
    why = (
        f"the corpus of layer {layer.id!r} is named by pin {consumer.corpus.pin!r} and the "
        "gate does not open it"
    )
    picked = (PINNED_PICKED,) if tracing.picked_entities(layer) else ()
    named = (PINNED_ROLES,) if layer.reads_by_role else ()
    ruled = (PINNED_RULED,) if tracing.ruled_entities(layer) else ()
    for what in (*PINNED, *picked, *named, *ruled):
        ctx.skip(STAGE, path, what, why)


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
    joined = layer.relationships
    for ref in joined:
        pair = model.relationships.get(ref)
        if pair is not None:
            for hazard in pair[1].hazards or []:
                found.setdefault(hazard, ref)
    for register in model.hazards.values():
        if _active(register):
            for ref in register.applies_to:
                if ref in entities or ref in joined:
                    found.setdefault(register.id, ref)
    return {h: src for h, src in found.items() if h in model.hazards and _active(model.hazards[h])}


def _active(hazard: Hazard) -> bool:
    return hazard.status == "active"


def _not_picked(model: Model, layer: Layer, item: LayerEntity) -> str | None:
    """Why no join picks the rows of an item that says ``rows: picked_by_join`` (D-053), or
    None when one does. A join that states source rows known to meet more than one target row
    picks them too: the layer still answers for the rows it repeats (D-056)."""
    name = item.entity
    entity = model.entities.get(name)
    if entity is not None and entity.keys.current_row_rule is None:
        return f"{name!r} has no current-row rule, so a join has no rule to stand in for"
    refs = fan_out.joins_to(model, layer, name)
    if not refs:
        return f"no join of the layer reaches {name!r} as its target, so nothing picks its rows"
    if len(refs) > 1:
        return f"{', '.join(map(repr, refs))} reach {name!r}: one join picks the rows, not several"
    source, rel = model.relationships[refs[0]]
    if rel.is_target_set:
        return f"{refs[0]!r} has a set of targets, and no probe counts the rows it finds"
    if rel.cardinality not in ("many_to_one", "one_to_one"):
        return (
            f"{refs[0]!r} is {rel.cardinality}: it does not promise one row of {name!r} for a "
            f"row of {source.id!r}"
        )
    return None


def _not_versions(model: Model, layer: Layer, item: LayerEntity) -> str | None:
    """Why an item that says ``rows: all_versions`` has no versions to read (D-063), or None."""
    name = item.entity
    entity = model.entities.get(name)
    if entity is None or entity.keys.current_row_rule is not None or entity.keys.versioned:
        return None
    return (
        f"{name!r} has no current-row rule and states no versions, so it has no row that "
        "a layer without the key would leave out"
    )


def _grain_keys(entity: Entity) -> list[list[str]] | None:
    """The declared keys of an entity that ``grain.fields`` can name, or None when it has keys
    and each holds a nested field: a grain takes a name and no path (D-050)."""
    keys = [key for key in (entity.keys.primary, *(entity.keys.unique or [])) if key]
    named = [key for key in keys if not any("." in address for address in key)]
    return named if named or not keys else None


def _not_applicable(layer: Layer, measure: Measure) -> Iterator[str]:
    """What is wrong with the concept a measure names under ``applies`` (D-071). A predicate that
    does not read is left to ``bad_expression``."""
    if measure.applies is None:
        return
    name, grain = measure.applies, measure.grain.entity
    concept = next((c for c in layer.concepts or [] if c.id == name), None)
    if concept is None:
        yield f"measure {measure.id!r} applies {name!r}, which is no concept of this layer"
    elif concept.predicate is None:
        yield f"measure {measure.id!r} applies {name!r}, which has no predicate"
    else:
        try:
            read = {entity for entity, _ in layer_uses.columns(concept.predicate, "predicate")}
        except joins.JoinError:
            read = set()
        if others := sorted(read - {grain}):
            yield (
                f"measure {measure.id!r} at the grain of {grain!r} applies {name!r}, which reads "
                f"{', '.join(others)}"
            )
    if measure.suppressed != "exclude":
        said = measure.suppressed or "not stated"
        yield f"measure {measure.id!r} applies {name!r}, and its suppressed is {said}, not exclude"
    companion = next((m for m in layer.measures or [] if m.id == measure.companion), None)
    if companion is not None and companion.grain.entity != grain:
        yield (
            f"measure {measure.id!r} applies {name!r} at the grain of {grain!r}, and its companion "
            f"{companion.id!r} is at the grain of {companion.grain.entity!r}"
        )


def _check(ctx: GateContext, given: Layer, path: str) -> Iterator[LoadIssue]:
    """Every check of one layer. ``layer`` and ``model`` are the view of ``given`` in which each
    role is an entity; items and joins keep their places in the file."""

    def issue(code: str, loc: list[str | int], message: str) -> LoadIssue:
        return ctx.issue(STAGE, code, path, loc, message, HINTS[code])

    consumer = ctx.model.consumers.get(given.consumer)
    if consumer is None or given.id not in consumer.layers:
        yield issue("missing_consumer", ["consumer"], f"no consumer {given.consumer!r} lists it")
    unclear = [issue(code, loc, said) for code, loc, said in roles.unclear(ctx.model, given)]
    if unclear:
        yield from unclear
        return  # a name that means two things, or none, makes no layer to check
    model, layer = roles.view(ctx.model, given)
    entities = {e.entity for e in layer.entities}
    read_as: dict[str, list[str]] = {}
    for item in given.entities:
        if item.name != item.entity:
            read_as.setdefault(item.entity, []).append(item.name)

    def absent(name: str) -> str:
        """That a name is no entity of the layer, and which roles stand for it where some do."""
        said = f"{name!r} is not among the layer's entities"
        named = ", ".join(read_as.get(name, []))
        return f"{said}: the layer reads it as {named}" if named else said

    concepts = {c.id for c in layer.concepts or []}
    every_version = {e.entity for e in layer.entities if e.all_versions}
    for i, item in enumerate(layer.entities):
        entity = model.entities.get(item.entity)
        if item.picked_by_join:
            why = _not_picked(model, layer, item)
            if why is not None:
                yield issue("rows_not_picked", ["entities", i, "rows"], why)
            if item.current_row_rule is not None:
                message = f"current_row_rule of {item.entity!r} is not null, and a join picks rows"
                yield issue("current_row_rule", ["entities", i, "current_row_rule"], message)
        elif item.all_versions:
            why = _not_versions(model, layer, item)
            if why is not None:
                yield issue("rows_not_versions", ["entities", i, "rows"], why)
            if item.current_row_rule is not None:
                message = f"current_row_rule of {item.entity!r} is not null, and every row is read"
                yield issue("current_row_rule", ["entities", i, "current_row_rule"], message)
        elif entity is not None and item.current_row_rule != entity.keys.current_row_rule:
            message = f"current_row_rule of {item.entity!r} differs from the entity's"
            yield issue("current_row_rule", ["entities", i, "current_row_rule"], message)
        for j, ref in enumerate(item.default_filters or []):
            if ref not in concepts:
                loc: list[str | int] = ["entities", i, "default_filters", j]
                yield issue("unknown_concept", loc, f"concept {ref!r} not in this layer")
    for i, ref in enumerate(layer.join_names):
        pair = model.relationships.get(ref)
        if pair is None:
            continue
        source, rel = pair
        if rel.status is not None:
            yield issue("unresolved_join", ["joins", i], f"relationship {ref!r} is unresolved")
        ends = {source.id, *rel.targets}
        if not ends <= entities:
            missing = [
                f"{end}, which the layer reads as {', '.join(read_as[end])}"
                if end in read_as
                else end
                for end in sorted(ends - entities)
            ]
            message = f"{ref!r} reaches {'; '.join(missing) if read_as else ', '.join(missing)}"
            yield issue("join_outside_layer", ["joins", i], message)

    for ref, entity_id in fan_out.second_paths(model, layer):
        i = layer.join_names.index(ref)
        again = "itself" if model.relationships[ref][0].id == entity_id else "a second time"
        message = f"{ref!r} reaches {entity_id!r} {again}: the layer reads it in two roles"
        yield issue("second_path", ["joins", i], message)

    def not_a_field(entity: str, address: str) -> tuple[str, str] | None:
        """The code and the message for a column that is no field of an entity of the layer."""
        if entity not in entities:
            return "outside_layer", absent(entity)
        if address not in _fields(model, entity):
            return "bad_expression", f"{entity}.{address} is not a field"
        return None

    def reads_as_expression(text: str, what: str) -> bool:
        """Whether a text reads as an expression in which every column is a field of an entity of
        the layer. A call is no column, so a misspelled ``pct(90)`` does not count against it."""
        try:
            columns = joins.as_expression(text, what).columns
        except joins.JoinError:
            return False
        return not any(not_a_field(entity, address) for entity, address in columns)

    def expression(loc: list[str | int], text: str) -> Iterator[LoadIssue]:
        what = str(loc[-1])
        try:
            read = joins.parse(text, what)
        except joins.JoinError as error:
            yield issue("bad_expression", loc, f"{text!r}: {error}")
            return
        found = [wrong for column in read.columns if (wrong := not_a_field(*column)) is not None]
        more = ""
        if found and not read.expression and reads_as_expression(text, what):
            more = ONE_NAME
        for code, message in found:
            yield issue(code, loc, message + more)

    def within(loc: list[str | int], ref: str) -> Iterator[LoadIssue]:
        entity = layer_uses.split(ref)[0]
        if entity not in entities:
            yield issue("outside_layer", loc, absent(entity))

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
                    yield issue("outside_layer", [*loc, "entity"], absent(table.entity))
                else:
                    lacks = [c for c in table.columns if c not in _fields(model, table.entity)]
                    if lacks:
                        message = f"{table.entity} has no field {', '.join(lacks)}"
                        yield issue("bad_values_table", [*loc, "columns"], message)
    measures = {m.id for m in layer.measures or []}
    listed = set(layer.hazards or [])
    for i, measure in enumerate(layer.measures or []):
        yield from expression(["measures", i, "expression"], measure.expression)
        if measure.grain.entity not in entities:
            yield from within(["measures", i, "grain", "entity"], f"{measure.grain.entity}.x")
        entity = model.entities.get(measure.grain.entity)
        if entity is not None and entity.id in every_version:
            keys = _grain_keys(entity)
            if keys is None:
                what = f"that the grain of {measure.id!r} names a version of {entity.id!r} (D-063)"
                why = "each declared key of it holds a nested field, and a grain names no path"
                ctx.skip(STAGE, path, what, why)
            elif not any(set(key) <= set(measure.grain.fields) for key in keys):
                declared = " or ".join(f"({', '.join(key)})" for key in keys) or "none"
                message = (
                    f"the grain of {measure.id!r} holds no declared key of {entity.id!r}, which "
                    f"are: {declared}"
                )
                yield issue("version_grain", ["measures", i, "grain", "fields"], message)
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
            pair = ctx.model.relationships.get(rollup.hierarchy)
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
        for message in _not_applicable(layer, measure):
            yield issue("bad_applies", ["measures", i, "applies"], message)
    for hazard, origin in sorted(inherited_hazards(ctx.model, given).items()):
        if hazard not in listed:
            message = f"the layer inherits {hazard} from {origin} but does not list it"
            yield issue("missing_hazard", ["hazards"] if listed else ["id"], message)
    yield from _unanswered(ctx, given, path, issue)
    yield from _another_grain(ctx, given, issue)
    yield from _contradicted(ctx, given, path, issue)
    if layer.status == "reviewed" and layer.id not in _accepted(ctx.root):
        message = f"layer {layer.id!r} is reviewed but no accepted equivalence run proves it"
        yield issue("not_accepted", ["status"], message)
    if layer.status == "reviewed" and layer.id in _accepted(ctx.root):
        _not_opened(ctx, given, path)
    yield from _untested(ctx, given, path, issue)


def run(ctx: GateContext) -> list[LoadIssue] | None:
    if ctx.blocked:
        return None
    issues: list[LoadIssue] = []
    for f in ctx.model.files:
        if isinstance(f.obj, Layer):
            issues.extend(_check(ctx, f.obj, f.path))
    return issues
