"""Run a consumer over its layer's corpus, compare with the references, keep outcomes only.

``fact equivalence run`` executes both sides on a local engine (the examples' seeds) through
the ``sql`` adapter's SQLAlchemy URL, or reads results an owner produced with the script that
``fact equivalence script`` writes. ``equivalence/last-run.json`` holds the last outcome per
layer; ``equivalence/accepted.json`` changes only through ``fact equivalence accept``.
"""

import importlib.util
import json
import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from factmodel import vocabulary
from factmodel.adapters.sql import engine_of
from factmodel.core import fan_out
from factmodel.equivalence import compare
from factmodel.equivalence import fingerprint as prints
from factmodel.equivalence import trace as tracing
from factmodel.equivalence.corpus import COMPARING_MODES, EMPTY, CorpusItem, read_corpus
from factmodel.model.loader import Model, whole_model
from factmodel.model.types import Consumer, Layer
from factmodel.probes import WRAPS

LAST_RUN = Path("equivalence") / "last-run.json"
ACCEPTED = Path("equivalence") / "accepted.json"
# ``empty``: the comparison holds and the reference read no row, so no value was compared (D-043)
OUTCOMES = ("pass", "fail", "error", "empty")
NOT_TOLD = "the run could not tell whether the reference read a row"
EXPECTED_EMPTY = "the item expects an empty answer and the reference read a row"
# the counts the script prints for an item: the rows of each side and, where it compares the rows
# of ``same_rows``, the distinct rows of each side the other does not hold the same number of
# times. A script written before those two counted distinct rows only, under OLD_COUNTS.
ROW_COUNTS = ("consumer_rows", "reference_rows")
UNMATCHED = ("consumer_unmatched", "reference_unmatched")
# on an engine of ``compare.OTHER_TYPES``: the rows that hold a value the script does not compare
UNTOLD = "untold_rows"
OLD_COUNTS = ("only_consumer", "only_reference")
OLD_SCRIPT = (
    "an older script made this result and did not count repeated rows; "
    "write the script again with fact equivalence script and run it"
)
NOT_COMPARED = (
    "the script cannot tell whether the rows are the same: the SQL of the {} does not say how "
    "many columns it returns (such as SELECT *, or UNNEST of a struct or of a column)"
)
OTHER_TYPE = (
    "the script cannot tell whether the rows are the same: they hold a value that is no plain "
    "number, text or date (a list, a struct, json, an interval, a UUID, a binary value); "
    "run the item with fact equivalence run --source"
)
PROVING_MODES = ("same_rows", "same_predicate")  # D-021: equal counts do not prove answers
DEFAULT_THRESHOLD = 0.9

Compile = Callable[[dict[str, Any], Layer], str]


class EquivalenceError(ValueError):
    """A layer, consumer or corpus the harness cannot use."""


@dataclass(frozen=True)
class ItemResult:
    id: str
    mode: str
    outcome: str
    detail: str = ""
    known_gap: bool = False
    finding: str | None = None
    # whether the reference read a row; None when the run could not tell
    reference_read: bool | None = None
    # what the item expects in place of rows to compare (``expect`` of the corpus item, D-043)
    expect: str | None = None


@dataclass
class RunResult:
    layer: str
    consumer: str
    source: str
    dialect: str
    ran_on: str
    items: list[ItemResult] = field(default_factory=list)
    regressions: list[str] = field(default_factory=list)
    threshold: float = DEFAULT_THRESHOLD
    # what the corpus exercises of the layer (report only: no verdict reads it)
    coverage: tracing.Coverage | None = None
    # item id -> how its reference reads an entity whose rows a join of the layer picks, where
    # that is wrong or not verified; None when the layer has no such entity (D-062)
    picked: "PickedReads | None" = None
    roles: "RoleReads | None" = None
    ruled: "RuleReads | None" = None
    # item id -> what only one side uses, for items that do not pass
    differences: dict[str, str] = field(default_factory=dict)
    # (kind, id) of the layer's untested entries (D-023), to mark them in the report
    reasons: set[tuple[str, str]] = field(default_factory=set)
    # measure id -> (aggregation, grain entity, the layer's joins that repeat its rows, the
    # hazards it names): what a consumer must not aggregate plainly (D-029; report only)
    repeating: dict[str, tuple[str, str, list[str], list[str]]] = field(default_factory=dict)
    # what the layer states about each such measure and join: no outcome of the run reads it,
    # the gate does for a reviewed layer (D-060)
    answers: list[fan_out.Answer] = field(default_factory=list)
    # the scheme and the four hashes of the files the run read (D-027)
    fingerprint: dict[str, Any] | None = None
    # the consumer's files with their hashes, to name the one that changed (D-027)
    consumer_files: dict[str, str] | None = None

    def share(self) -> float:
        """Items passing in same_rows or same_predicate, over items not marked known_gap (D-021)."""
        counted = [i for i in self.items if not i.known_gap]
        if not counted:
            return 0.0
        passing = [i for i in counted if i.outcome == "pass" and i.mode in PROVING_MODES]
        return round(len(passing) / len(counted), 6)

    def unexplained(self) -> list[str]:
        """Items that do not pass and carry neither a known gap nor a finding."""
        return [
            i.id for i in self.items if i.outcome != "pass" and not i.known_gap and not i.finding
        ]

    def proven(self) -> bool:
        return self.share() >= self.threshold and not self.regressions and not self.unexplained()

    def no_row(self) -> list[str]:
        """Items whose reference read no row: it returned none, or the one row an aggregate
        over no row returns, or only NULLs. Such an item compared no value: in a mode that
        compares results it is ``empty``, or a pass by ``expect: empty`` (D-043)."""
        return [i.id for i in self.items if i.reference_read is False]

    def empty(self) -> list[str]:
        """Items whose comparison holds on a reference that read no row (D-043)."""
        return [i.id for i in self.items if i.outcome == "empty"]

    def read_not_known(self) -> list[str]:
        """Items for which the run could not tell whether the reference read a row."""
        return [i.id for i in self.items if i.reference_read is None]

    def counts(self) -> dict[str, dict[str, int]]:
        """Outcome counts per mode, and over all modes under ``all``. ``empty`` is counted
        only in a run that holds such an item, so a run without one reads as it did before
        the outcome (D-043)."""
        modes = vocabulary.load()["equivalence_mode"]
        held = [o for o in OUTCOMES if o != "empty" or self.empty()]
        out = {mode: dict.fromkeys(held, 0) for mode in [*modes, "all"]}
        for item in self.items:
            out[item.mode][item.outcome] += 1
            out["all"][item.outcome] += 1
        return out

    def summary(self) -> dict[str, Any]:
        out = {
            "consumer": self.consumer,
            "source": self.source,
            "dialect": self.dialect,
            "ran_on": self.ran_on,
            "counts": self.counts(),
            "threshold": self.threshold,
            "share": self.share(),
            "proven": self.proven(),
            "unexplained": self.unexplained(),
            "items": {i.id: _item_record(i) for i in self.items},
        }
        if self.coverage is not None:
            out["coverage"] = self.coverage.summary()
        if self.fingerprint is not None:
            out["fingerprint"] = self.fingerprint
        if self.consumer_files is not None:
            out["consumer_files"] = self.consumer_files
        return out


def _item_record(item: ItemResult) -> dict[str, Any]:
    """An item in last-run.json: its mode and outcome, and whether its reference read a row,
    when the run could tell. Never a row and never a count."""
    out: dict[str, Any] = {"mode": item.mode, "outcome": item.outcome}
    if item.reference_read is not None:
        out["reference_read"] = item.reference_read
    if item.expect is not None:
        out["expect"] = item.expect
    return out


def outcome_disagreements(run: dict[str, Any], corpus: list[CorpusItem] | None) -> list[str]:
    """Where an item of a recorded run holds an outcome that what it records beside it does
    not give (D-043): a pass on a reference that read no row, a pass by ``expect: empty`` on
    one that is not said to have read none, an ``empty`` that is not such an item, and a
    recorded ``expect`` that the corpus item does not carry. Call it for a run whose items
    read as a mode and an outcome each."""
    marks = {i.id: i.expect for i in corpus} if corpus is not None else None
    found = []
    for item_id, row in sorted(run.get("items", {}).items()):
        mode, outcome, read = row["mode"], row["outcome"], row.get("reference_read")
        expect = row.get("expect")
        if marks is not None and item_id in marks and marks[item_id] != expect:
            found.append(
                f"item {item_id} records expect {expect!r}, and the corpus item says "
                f"{marks[item_id]!r}"
            )
            continue
        compares = mode in COMPARING_MODES
        if outcome == "empty" and not (compares and read is False and expect is None):
            found.append(
                f"item {item_id} is empty, and it is not an item that compares results, "
                "expects rows and records that its reference read no row"
            )
        elif outcome == "pass" and compares and expect is None and read is False:
            found.append(f"item {item_id} is a pass, and its reference read no row")
        elif outcome == "pass" and compares and expect == EMPTY and read is not False:
            found.append(
                f"item {item_id} is a pass by expect: empty, and it does not record that its "
                "reference read no row"
            )
    return found


def passes_not_told(run: dict[str, Any]) -> list[str]:
    """The items of a recorded run that pass in a mode that compares results and do not say
    whether their reference read a row: every such item of a run made before the record
    (D-043)."""
    items = run.get("items")
    rows = items if isinstance(items, dict) else {}
    return sorted(
        k
        for k, v in rows.items()
        if isinstance(v, dict)
        and v.get("outcome") == "pass"
        and v.get("mode") in COMPARING_MODES
        and not isinstance(v.get("reference_read"), bool)
    )


def no_row_of(run: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Of a recorded run: the items whose reference read no row, and the items that do not
    say whether it did (a run made before the record, or an item the run could not tell)."""
    items = run.get("items")
    rows = items if isinstance(items, dict) else {}
    read = {k: v.get("reference_read") if isinstance(v, dict) else None for k, v in rows.items()}
    return (
        sorted(k for k, v in read.items() if v is False),
        sorted(k for k, v in read.items() if not isinstance(v, bool)),
    )


def threshold_of(consumer: Consumer | None) -> float:
    """The share a layer of this consumer is proven at (D-021)."""
    if consumer is None or consumer.threshold is None:
        return DEFAULT_THRESHOLD
    return consumer.threshold


def _number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def disagreements(
    run: dict[str, Any], layer_id: str, threshold: float, corpus: list[CorpusItem] | None
) -> list[str]:
    """Where a recorded run says another thing than its own items give (D-021): the verdict of
    a run is computed here from its items, with the functions that wrote it, and compared with
    what the run holds. ``corpus`` gives the item ids, the modes, and ``known_gap`` and
    ``finding``; None for a corpus that is not opened, and then only what needs none of them is
    compared. Regressions are not recomputed: they need the run before this one."""
    modes = vocabulary.load()["equivalence_mode"]
    items = run.get("items")
    if not isinstance(items, dict) or not all(
        isinstance(v, dict) and v.get("mode") in modes and v.get("outcome") in OUTCOMES
        for v in items.values()
    ):
        return ["its items do not read as a mode and an outcome each"]
    explained = {i.id: i for i in corpus or []}
    result = RunResult(layer_id, "", "", "", "", threshold=threshold)
    for item_id, row in items.items():
        known = explained.get(item_id)
        result.items.append(
            ItemResult(
                item_id,
                row["mode"],
                row["outcome"],
                known_gap=known is not None and known.known_gap is not None,
                finding=known.finding if known is not None else None,
            )
        )
    found = outcome_disagreements(run, corpus)
    if run.get("counts") != result.counts():
        found.append("counts is not the count of its items by mode and outcome")
    recorded = run.get("threshold")
    if not _number(recorded) or recorded != threshold:
        found.append(f"threshold is {recorded!r}, and the consumer gives {threshold}")
    share: Any = run.get("share")
    unexplained = run.get("unexplained")
    proven = run.get("proven") is True
    if corpus is None:
        failing = {i.id for i in result.items if i.outcome != "pass"}
        proving = any(i.outcome == "pass" and i.mode in PROVING_MODES for i in result.items)
        if not _number(share) or (not proving and share != 0):
            found.append(f"share is {share!r}, and no share of its items is that")
        if not isinstance(unexplained, list) or not set(map(str, unexplained)) <= failing:
            found.append("unexplained names an item that is not among its failing items")
        elif _number(share) and proven != (float(share) >= threshold and not unexplained):
            found.append(
                f"proven is {str(proven).lower()}, and its share {share!r}, threshold "
                f"{threshold} and {len(unexplained)} unexplained items give another verdict"
            )
        return found
    ids = set(explained)
    for what, changed in (
        ("lack corpus items", ids - set(items)),
        ("hold items the corpus lacks", set(items) - ids),
        (
            "give another mode than the corpus to",
            {k for k in ids & set(items) if items[k]["mode"] != explained[k].mode},
        ),
    ):
        if changed:
            found.append(f"its items {what}: {', '.join(sorted(changed))}")
    if not _number(share) or share != result.share():
        found.append(f"share is {share!r}, and its items give {result.share()}")
    if unexplained != result.unexplained():
        named = ", ".join(result.unexplained()) or "none"
        found.append(f"unexplained differs from what its items give: {named}")
    if proven != result.proven():
        found.append(
            f"proven is {str(proven).lower()}, and its items give a share of {result.share()} "
            f"at threshold {threshold} with {len(result.unexplained())} unexplained"
        )
    return found


# keys of ``coverage`` that list elements by label, compared by (kind, id)
COVERAGE_LISTS = (
    "not_exercised",
    "not_found_as_written",
    "no_passing_item",
    "tested",
    "tested_by_no_row_only",
)


def coverage_disagreements(
    run: dict[str, Any], layer: Layer, model: Model, corpus: list[CorpusItem]
) -> list[str]:
    """Where the coverage a recorded run holds is not the coverage its items give (D-023): it
    is computed here again from the references of the corpus, the outcomes of the items and
    whether each reference read a row, with the function that wrote it, and every key is
    compared. A run without coverage gives none: ``no_coverage`` says that. Call it for a run
    whose items are the items of the corpus (``disagreements`` gives none).

    ``tested_by_no_row_only`` may be absent when no item says whether its reference read a row:
    such a run predates the key."""
    recorded = run.get("coverage")
    items = run.get("items")
    if not isinstance(recorded, dict) or not isinstance(items, dict):
        return []
    rows: list[dict[str, Any]] = [
        row if isinstance(row := items.get(i.id), dict) else {} for i in corpus
    ]
    computed = tracing.coverage(
        layer,
        model,
        [
            (str(row.get("outcome")), tracing.trace(i.reference, layer, model))
            for i, row in zip(corpus, rows, strict=True)
        ],
        [row.get("reference_read") is False for row in rows],
        [i.expect == EMPTY for i in corpus],
    ).summary()
    says_read = any(isinstance(row.get("reference_read"), bool) for row in rows)
    found = []
    for key, value in computed.items():
        held = recorded.get(key)
        if key == "tested_by_no_row_only" and held is None and not says_read:
            continue
        if isinstance(value, list):
            what = _list_difference(held, value, by_element=key in COVERAGE_LISTS)
            if what is not None:
                found.append(f"coverage.{key} differs from what its items give: {what}")
        elif not (_number(held) and held == value):
            found.append(f"coverage.{key} is {held!r}, and its items give {value}")
    return found


def _list_difference(held: object, computed: list[str], *, by_element: bool) -> str | None:
    """How a list of the recorded coverage differs from the computed one, or None when they
    hold the same: the entries only the file holds and the entries only the items give, never
    the whole list. Element labels are compared by (kind, id); an entry listed twice counts
    twice."""
    if held is None:
        return "the file holds no such list"
    if not isinstance(held, list):
        return f"the file holds {held!r}, which is no list"

    def counted(labels: list[Any]) -> Counter[Any]:
        return Counter(tracing.parse_label(str(x)) if by_element else str(x) for x in labels)

    def named(labels: list[Any], only: Counter[Any]) -> str:
        left = Counter(only)
        out = []
        for label in sorted(map(str, labels)):
            key = tracing.parse_label(label) if by_element else label
            if left[key] > 0:
                left[key] -= 1
                out.append(label)
        return ", ".join(out)

    file_only = counted(held) - counted(computed)
    items_only = counted(computed) - counted(held)
    parts = []
    if file_only:
        parts.append(f"the file holds {named(held, file_only)}, which its items do not give")
    if items_only:
        parts.append(f"its items give {named(computed, items_only)}, which the file does not hold")
    return "; ".join(parts) or None


@dataclass(frozen=True)
class Setup:
    layer: Layer
    layer_dir: Path
    consumer: Consumer
    items: list[CorpusItem]
    tables: dict[str, str]
    corpus: Path


def setup(root: Path, model: Model, layer_id: str, corpus: Path | None = None) -> Setup:
    layer = model.layers.get(layer_id)
    if layer is None:
        raise EquivalenceError(f"layer {layer_id!r} not found")
    path = next(f.path for f in model.files if f.obj is layer)
    layer_dir = root / Path(path).parent
    consumer = model.consumers.get(layer.consumer)
    if consumer is None:
        raise EquivalenceError(f"consumer {layer.consumer!r} not found")
    if corpus is None:
        if consumer.corpus is None:
            raise EquivalenceError(f"consumer {consumer.id!r} names no corpus; pass --corpus")
        corpus = layer_dir / consumer.corpus.location
    for item in layer.entities:
        if item.entity not in model.entities:
            raise EquivalenceError(f"layer {layer_id!r}: entity {item.entity!r} not found")
    tables = {e.entity: model.entities[e.entity].physical_name for e in layer.entities}
    return Setup(layer, layer_dir, consumer, read_corpus(corpus), tables, corpus)


def compares_rows(root: Path, model: Model, layer_id: str, corpus: Path | None = None) -> bool:
    """Whether the verdict of a run needs the engine: the corpus holds an item of a mode that
    runs both queries. A corpus of ``same_predicate`` items alone is compared as text."""
    return any(i.mode != "same_predicate" for i in setup(root, model, layer_id, corpus).items)


def load_compile(root: Path, consumer: Consumer) -> Compile:
    """Import ``compile`` from the consumer's interface, ``<path>.py:<function>``."""
    if consumer.interface is None:
        raise EquivalenceError(f"consumer {consumer.id!r} names no interface")
    file, _, name = consumer.interface.partition(":")
    path = root / file
    spec = importlib.util.spec_from_file_location(f"consumer_{consumer.id}", path)
    if spec is None or spec.loader is None or not path.is_file():
        raise EquivalenceError(f"cannot import {consumer.interface!r}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    function: Compile = getattr(module, name)
    return function


def _compile(fn: Compile, item: CorpusItem, layer: Layer) -> str | None:
    try:
        sql = fn(dict(item.request), layer)
    except Exception:  # a consumer that cannot answer fails the item, never the run
        return None
    return sql if isinstance(sql, str) and sql.strip() else None


def _fetch(url: str, sql: str) -> list[tuple[Any, ...]] | None:
    try:
        from sqlalchemy import text

        engine = engine_of(url)
    except Exception:  # an address no driver loads; the error text may quote it
        return None
    try:
        with engine.connect() as conn:
            return [tuple(row) for row in conn.execute(text(sql)).fetchall()]
    except Exception:  # the error text may quote data; never keep it
        return None
    finally:
        engine.dispose()


def run(
    root: Path,
    model: Model,
    layer_id: str,
    *,
    url: str,
    source: str,
    dialect: str,
    ran_on: str,
    corpus: Path | None = None,
) -> RunResult:
    """Compile every corpus item, execute both sides, and compare them in the item's mode."""
    s = setup(root, model, layer_id, corpus)
    fn = load_compile(root, s.consumer)
    result = _result(s, source, dialect, ran_on)
    traced = {i.id: tracing.trace(i.reference, s.layer, model) for i in s.items}
    reached: bool | None = None  # whether the engine answers; asked once, when first needed
    for item in s.items:
        found = _unsound(item, traced[item.id]) or _one(fn, item, s, url, dialect)
        if found.reference_read is None:
            # no comparison ran the reference: run it alone, to tell whether it read a row.
            # No outcome of such an item reads it, so an engine that does not answer costs
            # one try.
            reached = _connects(url) if reached is None else reached
            if reached:
                found = replace(found, reference_read=_reference_read(item, s, url, dialect))
        result.items.append(_explained(item, _judged(item, found)))
    result.regressions = regressions(root, result)
    _cover(result, s, fn, model, traced)
    result.fingerprint = prints.fingerprint(root, model, layer_id, s.corpus)
    result.consumer_files = prints.consumer_files(root, model, layer_id)
    return result


def _result(s: Setup, source: str, dialect: str, ran_on: str) -> RunResult:
    return RunResult(
        s.layer.id, s.consumer.id, source, dialect, ran_on, threshold=threshold_of(s.consumer)
    )


def _judged(item: CorpusItem, found: ItemResult) -> ItemResult:
    """The outcome of an item once the run knows whether its reference read a row (D-043).
    In a mode that compares results, a comparison that holds on a reference that read no row
    is ``empty``, and one of which the run cannot tell is an error. An item marked
    ``expect: empty`` passes on such a reference, and is an error when its reference read a
    row, whatever the consumer gave. ``same_predicate`` compares no result and is as it was."""
    if item.mode not in COMPARING_MODES:
        return found
    read = found.reference_read
    if item.expect == EMPTY:
        if read is True and found.outcome in ("pass", "fail"):
            return replace(found, outcome="error", detail=EXPECTED_EMPTY)
        if read is None and found.outcome == "pass":
            return replace(found, outcome="error", detail=NOT_TOLD)
        return found
    if found.outcome != "pass":
        return found
    if read is None:
        return replace(found, outcome="error", detail=NOT_TOLD)
    if read is False:
        return replace(found, outcome="empty", detail=f"{found.detail}; the reference read no row")
    return found


def _repeats(item: CorpusItem, traced: tracing.Trace) -> ItemResult | None:
    """A reference that aggregates a measure where a join repeats the rows of its grain is no
    answer of the platform: the item is an error, whatever the consumer gives (D-029)."""
    if not traced.repeated:
        return None
    detail = "the reference repeats rows: " + "; ".join(traced.repeated)
    return ItemResult(item.id, item.mode, "error", detail)


def _drops(item: CorpusItem, traced: tracing.Trace) -> ItemResult | None:
    """A reference that joins an entity it reads no field of, by an inner join the model does
    not show to keep every row, may have lost rows the request did not ask to leave out: the
    item is an error, whatever the consumer gives (D-034)."""
    if not traced.dropped:
        return None
    detail = "the reference may drop rows: " + "; ".join(traced.dropped)
    return ItemResult(item.id, item.mode, "error", detail)


def _unpicked(item: CorpusItem, traced: tracing.Trace) -> ItemResult | None:
    """A reference that reads an entity whose rows a join of the layer picks, and in some place
    not through that join, reads every version of it there: the item is an error, whatever the
    consumer gives and whatever the query aggregates (D-062, D-068)."""
    if not traced.unpicked:
        return None
    detail = "the reference misses the join that picks its rows: " + "; ".join(traced.unpicked)
    return ItemResult(item.id, item.mode, "error", detail)


def _unnamed(item: CorpusItem, traced: tracing.Trace) -> ItemResult | None:
    """A reference that reads an entity the layer reads in several roles, under a name that is
    none of them, does not say which rows it means: the item is an error (D-063)."""
    if not traced.no_role:
        return None
    detail = "the reference does not say in which role it reads: " + "; ".join(traced.no_role)
    return ItemResult(item.id, item.mode, "error", detail)


def _unruled(item: CorpusItem, missed: tuple[str, ...]) -> ItemResult | None:
    """A reference that reads a role with a current-row rule and no condition on a field of that
    rule reads every row of the table: the item is an error (D-063). So is one that reads an
    entity with no role that way (D-075). ``missed`` is what the trace names of either."""
    if not missed:
        return None
    detail = "the reference misses the rule that picks its rows: " + "; ".join(missed)
    return ItemResult(item.id, item.mode, "error", detail)


def _unsound(item: CorpusItem, traced: tracing.Trace) -> ItemResult | None:
    """The error of an item whose reference is no answer of the platform (D-029, D-034,
    D-062, D-063, D-075)."""
    return (
        _unnamed(item, traced)
        or _unruled(item, traced.no_rule)
        or _unpicked(item, traced)
        or _unruled(item, traced.entity_no_rule)
        or _repeats(item, traced)
        or _drops(item, traced)
    )


@dataclass(frozen=True)
class PickedReads:
    """How the references of a corpus read the entities whose rows a join of the layer picks
    (D-062). An item that is in neither map reads each such entity through its join as the
    layer declares it and keeps no row the join leaves out (D-066), or reads none."""

    entities: dict[str, str]  # entity -> the join that picks its rows, or '-' when not one does
    items: int  # the items whose reference is in ``missing``, in ``unverified`` or as declared
    missing: dict[str, tuple[str, ...]]  # item id -> '<join>: <why>'
    unverified: dict[str, tuple[str, ...]]


def picked_reads(
    layer: Layer, model: Model, traced: dict[str, tracing.Trace]
) -> PickedReads | None:
    """``traced`` holds the trace of each item's reference. None when no join of the layer
    picks the rows of an entity."""
    entities = {}
    for entity in tracing.picked_entities(layer):
        refs = fan_out.joins_to(model, layer, entity)
        entities[entity] = refs[0] if len(refs) == 1 else "-"
    if not entities:
        return None
    missing = {k: t.unpicked for k, t in sorted(traced.items()) if t.unpicked}
    unverified = {k: t.unverified for k, t in sorted(traced.items()) if t.unverified}
    reading = {k for k, t in traced.items() if entities.keys() & set(t.entities)}
    return PickedReads(entities, len(reading | set(missing) | set(unverified)), missing, unverified)


@dataclass(frozen=True)
class RoleReads:
    """How the references of a corpus read the roles of a layer (D-063). An item in no map names
    the role of each table that has one, and applies the current-row rule of each role read by
    it, or reads none."""

    rules: dict[str, str]  # role -> its current-row rule, for each role read by one
    unnamed: dict[str, tuple[str, ...]]  # item id -> '<entity>: <why>'
    missing: dict[str, tuple[str, ...]]  # item id -> '<role>: <why>'
    unverified: dict[str, tuple[str, ...]]


def role_reads(layer: Layer, traced: dict[str, tracing.Trace]) -> RoleReads | None:
    """``traced`` holds the trace of each item's reference. None when the layer names no role."""
    if not layer.reads_by_role:
        return None
    items = sorted(traced.items())
    return RoleReads(
        {e.name: e.current_row_rule or "" for e in tracing.ruled_roles(layer)},
        {k: t.no_role for k, t in items if t.no_role},
        {k: t.no_rule for k, t in items if t.no_rule},
        {k: t.rule_unverified for k, t in items if t.rule_unverified},
    )


@dataclass(frozen=True)
class RuleReads:
    """How the references of a corpus read the entities a layer lists with no role and reads by
    their current-row rule (D-075). An item in no map applies the rule of each it reads."""

    rules: dict[str, str]  # entity -> its current-row rule
    missing: dict[str, tuple[str, ...]]  # item id -> '<entity>: <why>'
    unverified: dict[str, tuple[str, ...]]


def rule_reads(layer: Layer, traced: dict[str, tracing.Trace]) -> RuleReads | None:
    """``traced`` holds the trace of each item's reference. None when the layer has no such
    entity."""
    ruled = tracing.ruled_entities(layer)
    if not ruled:
        return None
    items = sorted(traced.items())
    return RuleReads(
        {e.entity: e.current_row_rule or "" for e in ruled},
        {k: t.entity_no_rule for k, t in items if t.entity_no_rule},
        {k: t.entity_rule_unverified for k, t in items if t.entity_rule_unverified},
    )


def _cover(
    result: RunResult, s: Setup, fn: Compile, model: Model, traced: dict[str, tracing.Trace]
) -> None:
    """Coverage of the layer by the references, and the difference for every item that does
    not pass. Reads SQL text only, so both the local and the owner-run path give it."""
    outcomes = {i.id: i.outcome for i in result.items}
    result.repeating = {
        m.id: (m.aggregation, m.grain.entity, refs, sorted(m.hazards or []))
        for m in s.layer.measures or []
        if (refs := fan_out.measures(model, s.layer).get(m.id))
    }
    result.answers = fan_out.answers(model, s.layer)
    result.picked = picked_reads(s.layer, model, traced)
    result.roles = role_reads(s.layer, traced)
    result.ruled = rule_reads(s.layer, traced)
    result.reasons = {(u.kind, u.id) for u in s.layer.untested or []}
    none_read = set(result.no_row())
    result.coverage = tracing.coverage(
        s.layer,
        model,
        [(outcomes[item_id], t) for item_id, t in traced.items()],
        [item_id in none_read for item_id in traced],
        [item.expect == EMPTY for item in s.items],
    )
    for item in s.items:
        if outcomes[item.id] == "pass":
            continue
        sql = _compile(fn, item, s.layer)
        mine = tracing.trace(sql, s.layer, model) if sql is not None else None
        result.differences[item.id] = tracing.difference(mine, traced[item.id])


def _explained(item: CorpusItem, result: ItemResult) -> ItemResult:
    return ItemResult(
        result.id,
        result.mode,
        result.outcome,
        result.detail,
        known_gap=item.known_gap is not None,
        finding=item.finding,
        reference_read=result.reference_read,
        expect=item.expect,
    )


def _connects(url: str) -> bool:
    """Whether the engine at ``url`` answers. Never raises: an address no driver loads, or a
    host that does not answer, is False."""
    try:
        engine = engine_of(url)
        try:
            with engine.connect():
                return True
        finally:
            engine.dispose()
    except Exception:  # the error text may quote the address; never keep it
        return False


def _reference_read(item: CorpusItem, s: Setup, url: str, dialect: str) -> bool | None:
    """Run the reference alone, to learn whether it read a row. None when it does not run,
    for any reason: this is for the record, and no run fails on it."""
    try:
        tree = compare.bind(item.reference, s.tables)
        rows = _fetch(url, compare.render(tree, dialect))
        return None if rows is None else compare.holds_a_value(rows, compare.count_columns(tree))
    except Exception:  # SQL that does not parse, an address no driver loads
        return None


def _one(fn: Compile, item: CorpusItem, s: Setup, url: str, dialect: str) -> ItemResult:
    sql = _compile(fn, item, s.layer)
    if sql is None:
        return ItemResult(item.id, item.mode, "error", "the consumer gave no SQL")
    try:
        if item.mode == "same_predicate":
            same = compare.normalise(sql) == compare.normalise(item.reference)
            return ItemResult(item.id, item.mode, "pass" if same else "fail", "predicate")
        mine = compare.render(compare.bind(sql, s.tables), dialect)
        tree = compare.bind(item.reference, s.tables)
        theirs = compare.render(tree, dialect)
    except Exception:  # SQL sqlglot cannot parse
        return ItemResult(item.id, item.mode, "error", "SQL does not parse")
    left, right = _fetch(url, mine), _fetch(url, theirs)
    read = None if right is None else compare.holds_a_value(right, compare.count_columns(tree))
    if left is None or right is None:
        side = "consumer" if left is None else "reference"
        return ItemResult(item.id, item.mode, "error", f"{side} query failed", reference_read=read)
    rows = f"{len(left)} vs {len(right)} rows"
    same = len(left) == len(right) if item.mode == "same_count" else compare.same_rows(left, right)
    return ItemResult(item.id, item.mode, "pass" if same else "fail", rows, reference_read=read)


def _read(root: Path, rel: Path) -> dict[str, Any]:
    path = root / rel
    if not path.is_file():
        return {"layers": {}}
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    data.setdefault("layers", {})
    return data


def _write_json(root: Path, rel: Path, data: dict[str, Any]) -> bool:
    path = root / rel
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return True


def _measured_read(
    item: CorpusItem, row: dict[str, Any] | None, values: dict[str, Any] | None
) -> bool | None:
    """Whether the reference read a row, from the output of the script: the count of its rows
    that hold a value. The output of a script written before that count still tells a
    reference that returned no row at all."""
    m = (values or {}).get("measurement")
    if isinstance(m, dict) and _count(m.get("reference_values")):
        return int(m["reference_values"]) > 0
    m = (row or {}).get("measurement")
    if item.mode != "same_predicate" and isinstance(m, dict) and _count(m.get("reference_rows")):
        return False if int(m["reference_rows"]) == 0 else None
    return None


def _asks_values(item: CorpusItem, s: Setup, dialect: str) -> bool:
    """Whether the script asks for the count of values of this reference: where it does not, it
    says of no item with it whether the reference read a row."""
    try:
        return compare.value_query(compare.bind(item.reference, s.tables), dialect) is not None
    except Exception:  # SQL sqlglot cannot parse
        return False


def _measured(
    fn: Compile, item: CorpusItem, s: Setup, row: dict[str, Any] | None, dialect: str
) -> ItemResult:
    if item.mode == "same_predicate":
        sql = _compile(fn, item, s.layer)
        try:
            same = sql is not None and compare.normalise(sql) == compare.normalise(item.reference)
        except Exception:  # SQL sqlglot cannot parse
            return ItemResult(item.id, item.mode, "error", "SQL does not parse")
        return ItemResult(item.id, item.mode, "pass" if same else "fail", "predicate")
    m = (row or {}).get("measurement")
    if not isinstance(m, dict) or not all(_count(m.get(k)) for k in ROW_COUNTS):
        return ItemResult(item.id, item.mode, "error", _no_result(fn, item, s))
    mine, theirs = (int(m[k]) for k in ROW_COUNTS)
    same = mine == theirs
    if item.mode == "same_rows":
        held = tuple(k for k in (*OLD_COUNTS, *UNMATCHED, UNTOLD) if k in m)
        whole = all(_count(m[k]) for k in held)
        if whole and held == OLD_COUNTS:
            return ItemResult(item.id, item.mode, "error", OLD_SCRIPT)
        widths = _widths(fn, item, s, dialect)
        if widths is None:
            return ItemResult(item.id, item.mode, "error", _no_result(fn, item, s))
        compared = None not in widths and widths[0] == widths[1]
        printed: tuple[str, ...] = UNMATCHED if compared else ()
        if compared and compare.engine(dialect) in compare.OTHER_TYPES:
            printed = (*UNMATCHED, UNTOLD)
        if not whole or held != printed:  # not a line the script prints
            return ItemResult(item.id, item.mode, "error", "no result")
        if compared:
            if same and int(m.get(UNTOLD, 0)) > 0:
                return ItemResult(item.id, item.mode, "error", OTHER_TYPE)
            same = same and all(int(m[k]) == 0 for k in UNMATCHED)
        elif same and mine > 0:  # no rows are the same rows, whatever their columns
            if None in widths:
                sides = zip(("consumer", "reference"), widths, strict=True)
                unknown = " and of the ".join(side for side, width in sides if width is None)
                return ItemResult(item.id, item.mode, "error", NOT_COMPARED.format(unknown))
            same = False
    detail = f"{mine} vs {theirs} rows"
    return ItemResult(item.id, item.mode, "pass" if same else "fail", detail)


def _widths(
    fn: Compile, item: CorpusItem, s: Setup, dialect: str
) -> tuple[int | None, int | None] | None:
    """The number of columns of the consumer's SQL and of the reference, as the script read
    them; None when there is no SQL that parses."""
    try:
        sql = _compile(fn, item, s.layer)
        if sql is None:
            return None
        sides = (compare.bind(q, s.tables) for q in (sql, item.reference))
        mine, theirs = (compare.width(side, dialect) for side in sides)
        return mine, theirs
    except Exception:  # SQL sqlglot cannot parse
        return None


def _no_result(fn: Compile, item: CorpusItem, s: Setup) -> str:
    """Why the output of the script holds no counts for an item: the script asks nothing for an
    item whose SQL does not parse, and a local run calls that ``SQL does not parse``."""
    try:
        sql = _compile(fn, item, s.layer)
        if sql is not None:
            compare.bind(sql, s.tables)
            compare.bind(item.reference, s.tables)
    except Exception:  # SQL sqlglot cannot parse
        return "SQL does not parse"
    return "no result"


def _count(value: object) -> bool:
    """A row count: a non-negative integer (an integral float from a JSON engine counts)."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value >= 0  # of any size: a float does not hold every whole number
    return isinstance(value, float) and math.isfinite(value) and value >= 0 and value.is_integer()


def regressions(root: Path, result: RunResult) -> list[str]:
    """Items that passed in the accepted run and do not pass now (or are gone)."""
    accepted = _read(root, ACCEPTED)["layers"].get(result.layer)
    if not accepted:
        return []
    now = {i.id: i.outcome for i in result.items}
    return sorted(
        item_id
        for item_id, before in accepted.get("items", {}).items()
        if before.get("outcome") == "pass" and now.get(item_id) != "pass"
    )


def drops(root: Path, layer_id: str) -> list[str]:
    """Items that passed in the accepted run and do not pass in the last run (D-021)."""
    accepted = _read(root, ACCEPTED)["layers"].get(layer_id)
    if not accepted:
        return []
    last = _read(root, LAST_RUN)["layers"].get(layer_id) or {}
    now = {k: v.get("outcome") for k, v in (last.get("items") or {}).items()}
    return sorted(
        item_id
        for item_id, before in accepted.get("items", {}).items()
        if before.get("outcome") == "pass" and now.get(item_id) != "pass"
    )


def report(result: RunResult) -> str:
    counts = result.counts()
    lines = [
        f"# Equivalence: layer {result.layer}",
        "",
        "# generated by fact equivalence run - do not edit",
        "",
        f"Consumer `{result.consumer}`, source `{result.source}` ({result.dialect}), "
        f"{result.ran_on}.",
        "",
    ]
    held = list(counts["all"])
    lines += [f"| Mode | {' | '.join(held)} |", "| --- |" + " --- |" * len(held)]
    for mode, row in counts.items():
        lines.append(f"| {mode} | {' | '.join(str(row[o]) for o in held)} |")
    verdict = "proven" if result.proven() else "not proven"
    lines += [
        "",
        f"Share passing in same_rows or same_predicate: {result.share():.3f}; "
        f"threshold {result.threshold} (D-021): {verdict}.",
        "Unexplained failures: " + (", ".join(result.unexplained()) or "none"),
        f"Items whose reference read no row: {len(result.no_row())} of {len(result.items)}"
        + (f" ({', '.join(result.no_row())})" if result.no_row() else "")
        + ". The reference returned no row, or no value in any row (NULL, or a COUNT of 0): "
        "the item compared no value. In same_rows and same_count such an item is empty, not "
        "a pass, unless it is marked expect: empty (D-043).",
        "Empty items: " + (", ".join(result.empty()) or "none"),
        "Items for which the run could not tell whether the reference read a row: "
        + (", ".join(result.read_not_known()) or "none"),
    ]
    lines += [
        "",
        "| Item | Mode | Outcome | Detail | Explained by |",
        "| --- | --- | --- | --- | --- |",
    ]
    for i in result.items:
        why = "known gap" if i.known_gap else (i.finding or "")
        lines.append(f"| {i.id} | {i.mode} | {i.outcome} | {i.detail} | {why} |")
    lines += [
        "",
        "Regressions against the accepted run: " + (", ".join(result.regressions) or "none"),
    ]
    differing = [i for i in result.items if i.id in result.differences]
    if differing:
        lines += ["", "## Items that do not pass", ""]
        for i in differing:
            lines.append(f"- {i.id}: differs from the reference in: {result.differences[i.id]}")
    if result.coverage is not None:
        lines += _coverage_lines(result.coverage, result.reasons)
    if result.picked is not None:
        lines += _picked_lines(result.picked)
    if result.roles is not None:
        lines += _role_lines(result.roles)
    if result.ruled is not None:
        lines += _rule_lines(result.ruled)
    if result.repeating:
        lines += [
            "",
            "## Measures a join of the layer repeats (D-029)",
            "",
            "A query that aggregates the measure over the join counts rows of its grain more "
            "than once, unless it makes them distinct first.",
            "",
            "| Measure | Aggregation | Grain | Joins that repeat its rows | Hazards it names |",
            "| --- | --- | --- | --- | --- |",
        ]
        for measure_id, (aggregation, grain, refs, hazards) in sorted(result.repeating.items()):
            named = ", ".join(hazards) or "none"
            joined = ", ".join(refs)
            lines.append(f"| {measure_id} | {aggregation} | {grain} | {joined} | {named} |")
        lines += _answer_lines(result.answers)
    return "\n".join(lines) + "\n"


def _answer_lines(answers: list[fan_out.Answer]) -> list[str]:
    """What the layer states about each join that repeats a measure. No outcome, share or
    verdict of the run reads it; the gate fails a reviewed layer on a pair with no answer
    (D-060)."""
    if not answers:
        return []
    open_ = sum(1 for a in answers if not a.answered)
    lines = [
        "",
        "### What the layer says about each join",
        "",
        "An answer is a `distinct` concept on the entity whose rows multiply, marked "
        "`required: true`, or else a hazard the measure names that applies to the join or to "
        "that entity. The table reads what the layer states, not whether the answer removes the "
        "repetition.",
        "",
        f"Pairs of a measure and a join with no answer: {open_} of {len(answers)}",
        "",
        "| Measure | Join | Rows multiplied by | Answer |",
        "| --- | --- | --- | --- |",
    ]
    for a in sorted(answers, key=lambda a: (a.measure, a.join)):
        lines.append(f"| {a.measure} | {a.join} | {a.multiplier} | {a.text} |")
    return lines


def _picked_lines(picked: PickedReads) -> list[str]:
    """How the references read each entity whose rows a join picks. An item without the join is
    an error of the run; one that is not verified keeps its outcome (D-062)."""
    pairs = ", ".join(f"{entity} by {ref}" for entity, ref in picked.entities.items())
    lines = [
        "",
        "## Entities whose rows a join picks (D-062)",
        "",
        f"Picked: {pairs}. A reference reads such an entity through that join, as the layer "
        "declares it. One that does not read the entity the join comes from is an error. One "
        "that has the join in another form, that keeps rows the join leaves out (D-066), or that "
        "the trace cannot read, is unverified: its outcome stands, and whether it reads the right "
        "rows is not known.",
        "",
        f"References that read one: {picked.items}; without the join: {len(picked.missing)}; "
        f"unverified: {len(picked.unverified)}",
    ]
    found = [
        f"| {item_id} | {kind} | {'; '.join(why)} |"
        for kind, items in (("without the join", picked.missing), ("unverified", picked.unverified))
        for item_id, why in items.items()
    ]
    if found:
        lines += ["", "| Item | Reference | Why |", "| --- | --- | --- |", *found]
    return lines


def _role_lines(roles: RoleReads) -> list[str]:
    """How the references read the roles of the layer. An item that names no role, or leaves out
    the rule of one, is an error of the run; one that is not verified keeps its outcome."""
    rules = ", ".join(f"{role} by {rule}" for role, rule in roles.rules.items()) or "none"
    lines = [
        "",
        "## Roles the layer reads an entity in (D-063)",
        "",
        "A reference names the role of a table by its alias. Where the layer reads the entity "
        "more than once, an alias that is none of its roles is an error. A role read by a "
        f"current-row rule: {rules}. A reference that reads one with no condition on a field of "
        "its rule is an error. One that applies the rule in another form, that keeps rows the "
        "rule leaves out, or that the trace cannot read, is unverified: its outcome stands, and "
        "whether it reads the right rows is not known.",
        "",
        f"References that name no role: {len(roles.unnamed)}; without the rule: "
        f"{len(roles.missing)}; unverified: {len(roles.unverified)}",
    ]
    kinds = (
        ("no role", roles.unnamed),
        ("without the rule", roles.missing),
        ("unverified", roles.unverified),
    )
    found = [
        f"| {item_id} | {kind} | {'; '.join(why)} |"
        for kind, items in kinds
        for item_id, why in items.items()
    ]
    if found:
        lines += ["", "| Item | Reference | Why |", "| --- | --- | --- |", *found]
    return lines


def _rule_lines(ruled: RuleReads) -> list[str]:
    """How the references read the entities with no role that a current-row rule picks the rows
    of. An item without the rule is an error of the run; one not verified keeps its outcome."""
    rules = ", ".join(f"{entity} by {rule}" for entity, rule in ruled.rules.items())
    lines = [
        "",
        "## Entities read by their current-row rule (D-075)",
        "",
        f"Read by a rule: {rules}. A reference that reads such an entity, in any place, with no "
        "condition on a field of its rule is an error. One that applies the rule in another form, "
        "that keeps rows the rule leaves out, or that the trace cannot read, is unverified: its "
        "outcome stands, and whether it reads the right rows is not known.",
        "",
        f"References without the rule: {len(ruled.missing)}; unverified: {len(ruled.unverified)}",
    ]
    found = [
        f"| {item_id} | {kind} | {'; '.join(why)} |"
        for kind, items in (("without the rule", ruled.missing), ("unverified", ruled.unverified))
        for item_id, why in items.items()
    ]
    if found:
        lines += ["", "| Item | Reference | Why |", "| --- | --- | --- |", *found]
    return lines


def _coverage_lines(cov: tracing.Coverage, reasons: set[tuple[str, str]]) -> list[str]:
    """Coverage of the layer by the corpus references. The verdict of the run does not read it;
    the gate reads it from the accepted run (D-023)."""
    lines = [
        "",
        "## Coverage",
        "",
        "Elements of the layer that the reference SQL of the corpus items uses. Weak matches: "
        "a measure counts when every field of its expression and its aggregate function occur; "
        "a join counts as otherwise when both entities occur but not joined by its condition. "
        "A predicate concept counts only as written.",
        "",
        "| Element | Items | Passing | Join as declared | Join otherwise (weak) |",
        "| --- | --- | --- | --- | --- |",
    ]
    for e in cov.evaluated:
        joined = (str(e.as_declared), str(e.otherwise)) if e.kind == "join" else ("", "")
        lines.append(f"| {e.label} | {e.items} | {e.passing} | {joined[0]} | {joined[1]} |")
    summary = cov.summary()
    lines += [
        "",
        f"{summary['exercised']} of {summary['elements']} elements exercised; "
        f"items whose reference the trace cannot fully attribute: {cov.unresolved_items}.",
    ]

    def listed(title: str, elements: list[tracing.Element]) -> list[str]:
        out = ["", f"### {title}", ""]
        for e in elements:
            notes = []
            if e.references:
                notes.append(f"referred to by {', '.join(e.references)}")
            if (e.kind, e.id) in reasons:
                notes.append("reason recorded under untested")
            out.append(f"- {e.label}" + (f" ({'; '.join(notes)})" if notes else ""))
        return out if elements else [*out, "None."]

    lines += listed("Not exercised", cov.not_exercised)
    lines += listed("No passing item", cov.no_passing_item)
    lines += listed("Tested only by items whose reference read no row", cov.tested_by_no_row_only)
    lines += listed("Not found as written", cov.not_found_as_written)
    lines += ["", "### Not evaluated", ""]
    lines += [f"- {e.label}: form {e.form}" for e in cov.not_evaluated] or ["None."]
    return lines


def write(root: Path, result: RunResult) -> list[Path]:
    """Write the report and this layer's entry in last-run.json; unchanged files stay."""
    written = []
    path = root / "generated" / f"equivalence-{result.layer}.md"
    text = report(result)
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        written.append(path)
    data = _read(root, LAST_RUN)
    data["layers"][result.layer] = result.summary()
    if _write_json(root, LAST_RUN, data):
        written.append(root / LAST_RUN)
    return written


def accept(root: Path, layer_id: str, model: Model | None = None) -> bool:
    """Copy the layer's last run into accepted.json (an owner step). True when it changed.
    A last run made on other files than the model holds now is refused (D-027)."""
    model = model if model is not None else whole_model(root).model
    last = _read(root, LAST_RUN)["layers"].get(layer_id)
    if last is None:
        raise EquivalenceError(f"no run of layer {layer_id!r} in {LAST_RUN}")
    layer = model.layers.get(layer_id)
    if layer is None:
        raise EquivalenceError(f"layer {layer_id!r} not found")
    if not prints.names_corpus(model, layer):
        raise EquivalenceError(
            f"consumer {layer.consumer!r} names no corpus, so no run of {layer_id!r} can be "
            "accepted; name it in consumer.yaml under corpus: by location, or by location and "
            "pin for a corpus kept outside the repository"
        )
    recorded = last.get("fingerprint")
    why = prints.unusable(recorded)
    if why is not None:
        raise EquivalenceError(
            f"the last run of {layer_id!r} {why}; run fact equivalence run again, then accept"
        )
    assert isinstance(recorded, dict)
    current = prints.fingerprint(root, model, layer_id)
    parts = prints.differing(recorded, current, prints.skipped(model, layer_id))
    if parts:
        raise EquivalenceError(
            f"the last run of {layer_id!r} was made on other files "
            f"({prints.named(root, model, layer_id, last, parts)}); "
            "run fact equivalence run again, then accept"
        )
    data = _read(root, ACCEPTED)
    data["layers"][layer_id] = last
    return _write_json(root, ACCEPTED, data)


def script(
    root: Path, model: Model, layer_id: str, dialect: str, corpus: Path | None = None
) -> str:
    """A shell script that runs both sides of every executable item on a live engine and prints
    counts only: the rows on each side and, for ``same_rows``, the distinct rows of each side that
    the other does not hold the same number of times."""
    s = setup(root, model, layer_id, corpus)
    fn = load_compile(root, s.consumer)
    default = vocabulary.text_map("dialect_runner").get(dialect)
    strategy = vocabulary.text_map("dialect_json_wrap").get(dialect)
    run_sql = (
        f'RUN_SQL="${{RUN_SQL:-{default}}}"'
        if default
        else 'RUN_SQL="${RUN_SQL:?set RUN_SQL to a command that prints one JSON object per query}"'
    )
    held = {"fingerprint": prints.fingerprint(root, model, layer_id, s.corpus)}
    stamp = json.dumps(held | {"dialect": dialect})
    lines = [
        "#!/usr/bin/env bash",
        "# generated by fact equivalence script - do not edit",
        f"# Equivalence for layer {layer_id} in dialect {dialect}: counts only, never rows.",
        "# Save the output and run: fact equivalence run --layer <id> --results <file>",
        "# The first output line is the fingerprint of the files this script was written from.",
        "set -uo pipefail",
        f"printf '%s\\n' '{stamp}'",
        run_sql,
        "run_item() {",
        '  local id="$1" out',
        '  if out=$(printf "%s" "$2" | bash -c "$RUN_SQL" 2>/dev/null) && [ -n "$out" ]; then',
        '    printf \'{"item": "%s", "measurement": %s}\\n\' "$id" "$out"',
        "  else",
        '    printf \'{"item": "%s", "error": "QUERY FAILED"}\\n\' "$id"',
        "  fi",
        "}",
        "# whether a reference read a row: the count of its rows that hold a value",
        "run_reference() {",
        '  local id="$1" out',
        '  if out=$(printf "%s" "$2" | bash -c "$RUN_SQL" 2>/dev/null) && [ -n "$out" ]; then',
        '    printf \'{"reference": "%s", "measurement": %s}\\n\' "$id" "$out"',
        "  else",
        '    printf \'{"reference": "%s", "error": "QUERY FAILED"}\\n\' "$id"',
        "  fi",
        "}",
    ]

    def quote(query: str, names: list[str]) -> str:
        if strategy is not None:
            query = WRAPS[strategy](query, names)
        return "'" + query.replace("'", "'\"'\"'") + "'"

    for item in s.items:
        parsed = True
        try:
            values = compare.value_query(compare.bind(item.reference, s.tables), dialect)
        except Exception:  # SQL sqlglot cannot parse
            parsed = False
            lines.append(f"# {item.id}: the reference does not parse")
        else:
            if values is None:
                lines.append(
                    f"# {item.id}: a COUNT beside * or the like does not say if a row was read"
                )
            else:
                counted = quote(compare.render(values, dialect), ["reference_values"])
                lines.append(f"run_reference {item.id} {counted}")
        if item.mode == "same_predicate":
            continue
        sql = _compile(fn, item, s.layer)
        if sql is None:
            lines.append(f"# {item.id}: the consumer gave no SQL")
            continue
        if not parsed:
            continue  # said above; fact equivalence run --results reads the item as an error
        try:
            counts = compare.count_query(
                compare.bind(sql, s.tables),
                compare.bind(item.reference, s.tables),
                item.mode,
                dialect,
            )
            query = quote(compare.render(counts, dialect), counts.named_selects)
        except Exception:  # SQL sqlglot cannot parse
            lines.append(f"# {item.id}: the consumer's SQL does not parse")
            continue
        lines.append(f"run_item {item.id} {query}")
    return "\n".join(lines) + "\n"


def _result_lines(results: Path) -> list[Any]:
    """The JSON value of each line of the output of the script, blank lines left out. A line
    that cannot be read, or that names its item or reference by anything but a text, stops the
    run with the file and the number of the line in it."""
    rows = []
    # split as bytes: a line that is not UTF-8 keeps its number, and a line separator of
    # Unicode inside a text ends no line
    for number, line in enumerate(results.read_bytes().splitlines(), start=1):
        if not line.strip():
            continue
        where = f"{results.name}: line {number}"
        try:
            row = json.loads(line.decode("utf-8"))
        except UnicodeDecodeError as error:
            raise EquivalenceError(f"{where} is not UTF-8 text") from error
        except json.JSONDecodeError as error:
            raise EquivalenceError(f"{where} is not JSON") from error
        except ValueError as error:  # more digits than Python reads
            raise EquivalenceError(f"{where} holds a number too long to read") from error
        except RecursionError as error:
            raise EquivalenceError(f"{where} is nested too deep to read") from error
        if isinstance(row, dict):
            for key, what in (("item", "an item"), ("reference", "a reference")):
                if key in row and not isinstance(row[key], str):
                    raise EquivalenceError(f"{where} holds {what} that is not an ID")
        rows.append(row)
    return rows


def from_results(
    root: Path,
    model: Model,
    layer_id: str,
    results: Path,
    *,
    source: str,
    dialect: str,
    ran_on: str,
    corpus: Path | None = None,
) -> RunResult:
    """Outcomes from the output of the script: counts decide same_rows and same_count; a
    same_predicate item needs no data and is compared here. ``corpus`` is the folder the
    script was written from; the fingerprint line and the files now are compared in all four
    parts, since both read that folder."""
    s = setup(root, model, layer_id, corpus)
    fn = load_compile(root, s.consumer)
    rows = _result_lines(results)
    current = prints.fingerprint(root, model, layer_id, s.corpus)
    first = rows[0] if rows and isinstance(rows[0], dict) else {}
    again = "write the script again with fact equivalence script and run it"
    if "fingerprint" not in first:
        raise EquivalenceError(f"{results.name} has no fingerprint line; {again}")
    why = prints.unusable(first["fingerprint"])
    if why is not None:
        raise EquivalenceError(f"the fingerprint line of {results.name} {why}; {again}")
    parts = prints.differing(first["fingerprint"], current)
    if parts:
        raise EquivalenceError(
            f"{results.name} was made by a script written from other files ({', '.join(parts)}); "
            f"{again}"
        )
    # the counts are those of the dialect the script was written for, whatever source is named
    written_for = first.get("dialect")
    written_for = written_for if isinstance(written_for, str) else dialect
    measured = {r["item"]: r for r in rows if isinstance(r, dict) and "item" in r}
    values = {r["reference"]: r for r in rows if isinstance(r, dict) and "reference" in r}
    result = _result(s, source, dialect, ran_on)
    traced = {i.id: tracing.trace(i.reference, s.layer, model) for i in s.items}
    for item in s.items:
        found = _unsound(item, traced[item.id]) or _measured(
            fn, item, s, measured.get(item.id), written_for
        )
        read = _measured_read(item, measured.get(item.id), values.get(item.id))
        found = replace(found, reference_read=read)
        judged = _judged(item, found)
        # The output does not say whether the reference of a fail read a row. An item marked as
        # empty is an error if it did, and where the script asks for no count of values it says it
        # of no item. The output of an older script, which names no dialect, is read as it was.
        unsaid = item.mode in COMPARING_MODES and judged.outcome == "fail" and read is None
        unsaid = unsaid and "dialect" in first
        if unsaid and (item.expect == EMPTY or not _asks_values(item, s, written_for)):
            judged = replace(judged, outcome="error", detail=NOT_TOLD)
        result.items.append(_explained(item, judged))
    result.regressions = regressions(root, result)
    _cover(result, s, fn, model, traced)
    result.fingerprint = current
    result.consumer_files = prints.consumer_files(root, model, layer_id)
    return result
