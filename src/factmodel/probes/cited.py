"""Cited records of generated probes, judged against the model as it is now (D-076).

The probe files of a model are as old as the last ``fact probe generate``, and that command
removes the file of a fact that gets no probe any more. So a record is not compared with the
file but with the probe the command would write now, made in memory. No file is written.

The file still says one thing: what the query of a record was, when the record names the
fingerprint of the file. With it a changed fact is told from a generator that writes the query
of the same fact in other words (``same_definition``).
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp

from factmodel.adapters.base import AdapterError, UnknownDialect, dialect_for
from factmodel.model import joins
from factmodel.model.loader import LoadResult, Model
from factmodel.model.types import EvidenceRecord, Probe
from factmodel.probes import (
    Skipped,
    fingerprint,
    generate,
    is_generated,
    null_rate_doc,
    probe_id,
    results_of,
)

FACT_KEYS = ("evidence", "retirement_evidence")

# The kinds whose query holds the text of the fact: a record of one says nothing of a fact that
# gets no such probe any more. A null_rate or a row_count counts a field or a table.
OF_THE_TEXT = frozenset({"join_match", "fan_out", "value_set", "current_row_ties", "rollup"})


def evidence_lists(
    node: Any, location: list[str | int]
) -> Iterator[tuple[list[str | int], list[str]]]:
    """Each list of citations of a document, with its place."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("records", "extensions"):
                continue
            if key in FACT_KEYS and isinstance(value, list):
                yield [*location, key], [v for v in value if isinstance(v, str)]
            else:
                yield from evidence_lists(value, [*location, key])
    elif isinstance(node, list):
        for i, item in enumerate(node):
            yield from evidence_lists(item, [*location, i])


@dataclass(frozen=True)
class Outdated:
    """A cited record that is no result of the fact as it is now."""

    record: str
    probe: str
    named: bool  # whether the record names a fingerprint
    gone: str | None = None  # why the fact gets no such probe now; None when it gets one


@dataclass(frozen=True)
class NotJudged:
    """A cited record the gate does not stop, though it cannot say that it still holds."""

    record: str
    probe: str
    reason: str

    def __str__(self) -> str:
        return f"{self.record} of probe {self.probe}: {self.reason}"


@dataclass(frozen=True)
class _Fact:
    kind: str
    fact: str
    entity: str


REWORDED = (
    "fact probe generate writes the query of the probe in other words now, and the fact did not "
    "change"
)
NO_FACT = "no fact of the model has a generated probe of this ID, so nothing says what it measured"
NO_DIALECT = "the entity has no SQL dialect, so no probe can be made to compare it with"
KEY_GONE = "the key gets no probe now"
LEFT_OUT = "a file of the model does not load or repeats an ID"


def leaves_out_a_file(result: LoadResult) -> bool:
    """Whether the model lacks what a file of it says: the file does not load, for whatever
    reason, or gives an ID that another one gives first. Its facts are hidden, not gone."""
    return (
        bool(result.stage("yaml"))
        or any(file.obj is None for file in result.model.files)
        or any(i.code in ("duplicate_id", "duplicate_relationship_key") for i in result.issues)
    )


def dialects(model: Model) -> dict[str, str]:
    """Source ID to its SQL dialect. A source without one is left out: ``fact probe generate``
    writes no probe for its entities either."""
    out = {}
    for source in model.sources.values():
        try:
            out[source.id] = dialect_for(source.engine, source.dialect)
        except (UnknownDialect, AdapterError):
            continue
    return out


class Citations:
    """What each cited record of a probe is worth for the model as it is now. While the model
    lacks what a file of it says (``leaves_out_a_file``), each record is compared with the probe
    file, where there is one: a fact that looks gone may only be hidden."""

    def __init__(self, result: LoadResult) -> None:
        self.model = model = result.model
        self.dialect_of = dialects(model)
        self.by_hand = frozenset(
            file.obj.id
            for file in model.files
            if isinstance(file.obj, Probe) and not is_generated(model.root / file.path)
        )
        self.stopped = LEFT_OUT if leaves_out_a_file(result) else None
        docs: list[dict[str, Any]] = []
        skipped: list[Skipped] = []
        if self.stopped is None:
            try:
                docs, skipped = generate(
                    model.entities, model.sources, self.dialect_of, layers=model.layers
                )
            except (joins.JoinError, sqlglot.errors.SqlglotError, ValueError) as error:
                self.stopped = f"fact probe generate stops: {error}"
        self.now = {doc["id"]: Probe.model_validate(doc) for doc in docs}
        self.lacks = {item.fact: item.reason for item in skipped}
        self.facts = self._facts()
        self.treat = bool(model.config and model.config.treat_synthetic_as_representative)
        self.records: dict[str, list[EvidenceRecord]] = {}
        for record in model.evidence.values():
            if record.probe is not None:
                self.records.setdefault(record.probe, []).append(record)
        self._standing: dict[str, set[str]] = {}

    def _facts(self) -> dict[str, _Fact]:
        """The ID ``fact probe generate`` gives the probe of each kind and fact, whether or not
        the fact gets that probe now. The measure of a rollup is looked up in ``_fact``."""
        out: dict[str, _Fact] = {}
        for eid, entity in self.model.entities.items():
            for kind in ("row_count", "key_duplicates", "current_row_ties"):
                out[probe_id(kind, eid)] = _Fact(kind, eid, eid)
            for fld in entity.fields:
                for kind in ("null_rate", "value_set"):
                    ref = f"{eid}.{fld.address}"
                    out[probe_id(kind, eid, fld.address)] = _Fact(kind, ref, eid)
            for rel in entity.relationships:
                for kind in ("join_match", "fan_out"):
                    out[probe_id(kind, eid, rel.key)] = _Fact(kind, f"{eid}.{rel.key}", eid)
        for layer in self.model.layers.values():
            for measure in layer.measures or []:
                for rollup in measure.rollups or []:
                    ref = rollup.hierarchy
                    pid = probe_id("rollup", measure.id, ref.replace(".", "-"))
                    out[pid] = _Fact("rollup", ref, ref.partition(".")[0])
        # a probe the command writes and that is not named above: the anchor on a nested path
        for pid, probe in self.now.items():
            out.setdefault(pid, _Fact(probe.probe_kind, probe.fact, probe.entity or ""))
        return out

    def _fact(self, pid: str) -> _Fact | None:
        found = self.facts.get(pid)
        if found is not None or not pid.startswith("rollup-"):
            return found
        # a rollup that no measure declares any more: its ID ends in the hierarchy
        for eid, entity in self.model.entities.items():
            for rel in entity.relationships:
                if pid.endswith("-" + probe_id(eid, rel.key)):
                    return _Fact("rollup", f"{eid}.{rel.key}", eid)
        return None

    def _has_dialect(self, entity_id: str) -> bool:
        entity = self.model.entities.get(entity_id)
        return entity is not None and entity.source in self.dialect_of

    def _to_compare(self, pid: str) -> Probe | str | None:
        """The probe a record of ``pid`` is compared with: the one the model gets now, or the
        file where the ID or the header says that no command makes it. A text says why there is
        none; None says the fact gets no such probe now."""
        held = self.model.probes.get(pid)
        if pid in self.by_hand or pid in self.now:
            return held if pid in self.by_hand else self.now[pid]
        fact = self._fact(pid)
        why = self.stopped or (
            NO_FACT if fact is None else None if self._has_dialect(fact.entity) else NO_DIALECT
        )
        if why is not None or fact is None:
            return held or why
        if fact.kind != "null_rate":
            return None
        # no layer reads the field any more; its count is one of the field as it is
        entity = self.model.entities[fact.entity]
        address = fact.fact.partition(".")[2]
        return Probe.model_validate(
            null_rate_doc(entity, address, self.dialect_of[entity.source or ""])
        )

    def _why_gone(self, fact: _Fact) -> str:
        part = {"current_row_ties": " current_row_rule"}.get(fact.kind, "")
        return self.lacks.get(f"{fact.fact}{part}", "nothing in the fact asks for it")

    def _reworded(self, pid: str, now: Probe) -> str | None:
        """The fingerprint of the generated file, when it holds the query of the same fact in
        other words than the command writes now."""
        held = self.model.probes.get(pid)
        if held is None or pid in self.by_hand:
            return None
        old = fingerprint(held)
        return old if old != fingerprint(now) and same_definition(held, now) else None

    def _stands(self, pid: str, probe: Probe) -> set[str]:
        """The records that stand as results of the probe (``results_of``), those of the same
        query in other words among them."""
        if pid not in self._standing:
            records: Iterable[EvidenceRecord] = self.records.get(pid, [])
            old, new = self._reworded(pid, probe), fingerprint(probe)
            if old is not None:
                records = [
                    r.model_copy(update={"probe_fingerprint": new})
                    if r.probe_fingerprint == old
                    else r
                    for r in records
                ]
            self._standing[pid] = {r.id for r in results_of(probe, records, self.treat)}
        return self._standing[pid]

    def _live(self, refs: Iterable[str]) -> Iterator[tuple[EvidenceRecord, str]]:
        for ref in refs:
            record = self.model.evidence.get(ref)
            if record is not None and record.probe is not None and record.status != "retracted":
                yield record, record.probe

    def outdated(self, refs: Iterable[str]) -> list[Outdated]:
        """The records of one list of citations that the fact may not rest on: a record of a
        kind that measures its text, when the fact gets no such probe now; and a record that is
        no result of its probe as the model asks for it now, when the list holds none that is."""
        current: set[str] = set()
        found: list[Outdated] = []
        for record, pid in self._live(refs):
            probe = self._to_compare(pid)
            named = record.probe_fingerprint is not None
            if isinstance(probe, str):
                continue
            if probe is None:
                fact = self._fact(pid)
                if fact is not None and fact.kind in OF_THE_TEXT:
                    found.append(Outdated(record.id, pid, named, self._why_gone(fact)))
            elif record.id in self._stands(pid, probe):
                current.add(pid)
            else:
                found.append(Outdated(record.id, pid, named))
        return [item for item in found if item.gone is not None or item.probe not in current]

    def not_judged(self, refs: Iterable[str]) -> list[NotJudged]:
        """The records of ``refs`` that stop nothing only because the model does not say whether
        the fact changed, each with the reason. A record without a fingerprint that has a probe
        to be compared with is counted by ``fact status`` on a line of its own."""
        out = []
        for record, pid in self._live(refs):
            probe = self._to_compare(pid)
            if isinstance(probe, str):
                out.append(NotJudged(record.id, pid, probe))
            elif probe is None:
                fact = self._fact(pid)
                if fact is not None and fact.kind not in OF_THE_TEXT:
                    out.append(NotJudged(record.id, pid, KEY_GONE))
            elif record.probe_fingerprint is not None and (
                record.probe_fingerprint == self._reworded(pid, probe)
            ):
                out.append(NotJudged(record.id, pid, REWORDED))
        return out


# --- the definition a query holds -------------------------------------------------------------


@dataclass(frozen=True)
class _Reads:
    """What a query asks of the tables, whatever counts it makes of it."""

    tables: frozenset[str]
    parts: frozenset[str]
    order: frozenset[tuple[str, str]]


def same_definition(old: Probe, new: Probe) -> bool:
    """Whether two generated probes test one fact, written by two versions of the generator.

    They do when both read the same tables by the same conditions, keys, values and sums, each
    list in the same order, and every bound of the old one is a bound of the new one. A count
    that one of them makes more of the same rows, another name for a table and another layout
    are words. The order counts because a probe says it: a key written in another order is
    another query for ``fact probe generate`` too. SQL that does not parse is never the same.
    """
    before, after = old.expected or {}, new.expected or {}
    if any(after.get(metric) != bounds for metric, bounds in before.items()):
        return False
    try:
        one = sqlglot.parse_one(old.sql, read=old.dialect)
        two = sqlglot.parse_one(new.sql, read=new.dialect)
    except (sqlglot.errors.SqlglotError, ValueError):
        return False
    names = _names(one) == _names(two)
    a, b = _reads(one, names), _reads(two, names)
    if a.tables != b.tables or a.parts != b.parts:
        return False
    turned = {(y, x) for x, y in b.order} - b.order
    return not (a.order - b.order) & turned


def _names(query: exp.Expr) -> set[tuple[str, str]]:
    return {(t.alias_or_name, _table(t)) for t in query.find_all(exp.Table)}


def _table(node: exp.Table) -> str:
    return ".".join(part.name for part in node.parts)


def _sources(select: exp.Select) -> dict[str, exp.Expr]:
    """Alias to table or subquery, of one FROM with its joins."""
    first = select.args.get("from_") or select.args.get("from")
    nodes = [first.this] if first is not None else []
    nodes += [join.this for join in select.args.get("joins") or []]
    return {node.alias_or_name: node for node in nodes}


def _owner(col: exp.Column, name: str) -> exp.Expr | None:
    """The table or the subquery that a column names, from its query outwards."""
    select = col.find_ancestor(exp.Select)
    while select is not None:
        found = _sources(select).get(name)
        if found is not None:
            return found
        select = select.find_ancestor(exp.Select)
    return None


def _base(col: exp.Column) -> tuple[exp.Table, list[str]] | None:
    """The table and the field a column reads, through a subquery that hands the field on; None
    for a count or another value the query makes itself."""
    lead, *path = [part.name for part in col.parts]
    if not path:
        select = col.find_ancestor(exp.Select)
        tables = list(_sources(select).values()) if select is not None else []
        owner, path = (tables[0] if len(tables) == 1 else None), [lead]
    else:
        owner = _owner(col, lead)
    if isinstance(owner, exp.Table):
        return owner, path
    if isinstance(owner, exp.Subquery) and isinstance(owner.this, exp.Select):
        made = next((e for e in owner.this.selects if e.alias_or_name == path[0]), None)
        made = made.unalias() if made is not None else None
        if isinstance(made, exp.Column):
            inner = _base(made)
            return (inner[0], [*inner[1], *path[1:]]) if inner is not None else None
    return None


def _text(node: exp.Expr, names: bool) -> str | None:
    """The part with each column under the name of its table, or None when it reads only what the
    query makes itself. ``names`` keeps the alias too: it tells the two ends of a table that is
    joined with itself apart, where both queries use the same aliases. The query under an
    ``EXISTS`` is read by itself, so only the test is said here."""
    if isinstance(node, exp.Exists):
        return "EXISTS"
    if isinstance(node, exp.Not) and isinstance(node.this, exp.Exists):
        return "NOT EXISTS"
    columns = list(node.find_all(exp.Column))
    bases = [_base(col) for col in columns]
    if (columns and not any(bases)) or (not columns and node.find(exp.AggFunc, exp.Star)):
        return None
    text = node.copy()
    for col, base in zip(list(text.find_all(exp.Column)), bases, strict=True):
        if base is not None:
            table, path = base
            owner = _table(table) + (f" {table.alias_or_name}" if names else "")
            named = exp.column(exp.to_identifier(".".join(path), quoted=True), table=owner)
            if col is text:
                text = named
            else:
                col.replace(named)
    return text.sql(identify=True)


def _pieces(node: exp.Expr) -> Iterator[exp.Expr]:
    """The parts of a condition or an output that the fact gave: without the ``AND`` between
    them and without the count, the sum or the flag the generator puts around them."""
    if isinstance(node, exp.And):
        yield from _pieces(node.this)
        yield from _pieces(node.expression)
    elif isinstance(node, exp.Paren | exp.Alias | exp.AggFunc):
        if isinstance(node.this, exp.Expr):
            yield from _pieces(node.this)
    elif isinstance(node, exp.Distinct):
        for item in node.expressions:
            yield from _pieces(item)
    elif isinstance(node, exp.Case) and _flag(node):
        yield from _pieces(node.args["ifs"][0].this)
        yield node.args["ifs"][0].args["true"]
    elif not isinstance(node, exp.Literal | exp.Star | exp.Subquery):
        yield node


def _flag(node: exp.Case) -> bool:
    """``CASE WHEN <condition> THEN 1`` or ``THEN <column>``, with or without ``ELSE 0``."""
    ifs, default = node.args.get("ifs") or [], node.args.get("default")
    if node.this is not None or len(ifs) != 1:
        return False
    then = ifs[0].args.get("true")
    return (isinstance(then, exp.Column) or then == exp.Literal.number(1)) and (
        default is None or default == exp.Literal.number(0)
    )


def _reads(query: exp.Expr, names: bool) -> _Reads:
    parts: set[str] = set()
    order: set[tuple[str, str]] = set()
    for select in query.find_all(exp.Select):
        group = select.args.get("group")
        where = select.args.get("where")
        lists = [[e] for e in select.selects]
        lists += [[where.this]] if where is not None else []
        lists += [[j.args["on"]] for j in select.args.get("joins") or [] if j.args.get("on")]
        lists += [list(group.expressions)] if group is not None else []
        for nodes in lists:
            found = [_text(piece, names) for node in nodes for piece in _pieces(node)]
            chain = [text for text in found if text is not None]
            parts |= set(chain)
            order |= {(a, b) for i, a in enumerate(chain) for b in chain[i + 1 :] if a != b}
    return _Reads(
        frozenset(_table(t) for t in query.find_all(exp.Table)), frozenset(parts), frozenset(order)
    )
