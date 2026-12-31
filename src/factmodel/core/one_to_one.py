"""Whether the counts of a ``one_to_one`` relationship contradict what it says of its source
(D-074, D-080).

``one_to_one`` promises at most one source row for a target row, and no probe measures that
side. The ``join_match`` probe counts both ends of the join, and each source row with a partner
meets a target row with a partner. So more matched source rows than matched target rows forces a
target row that meets two source rows. The gate, ``fact status`` and ``fact migrate`` read this
one rule; files only.

``source_rows`` leaves out a source row without a value in a field the join compares. A join
that may give such a row a partner hides it from the comparison, so counts that do not contradict
the declaration say nothing about it (D-080).
"""

from dataclasses import dataclass

from factmodel.core import derived
from factmodel.model import joins
from factmodel.model.loader import Model
from factmodel.model.types import Entity, Relationship
from factmodel.probes.build import JOIN_COUNTS


@dataclass(frozen=True)
class SourceSide:
    """The matched rows of the two ends of a ``one_to_one`` relationship, from one record, or
    why they cannot be compared."""

    ref: str
    source_rows: int = 0
    target_rows: int = 0
    unknown: str | None = None

    @property
    def contradicted(self) -> bool:
        return self.unknown is None and self.source_rows > self.target_rows

    @property
    def text(self) -> str:
        return f"{self.source_rows} matched source rows and {self.target_rows} matched target rows"


def source_side(model: Model, ref: str) -> SourceSide | None:
    """The counts of the record that speaks for the ``join_match`` probe of the relationship
    (``derived.join_match``: D-033, D-039, D-041). None for a relationship that is not declared
    ``one_to_one``. Counts that contradict each other (D-049), a missing count and a target of
    which no row was read (D-037) say nothing, and nor do counts without a contradiction of a
    join that may give a partner to a row they leave out (D-080)."""
    pair = model.relationships.get(ref)
    if pair is None or pair[1].cardinality != "one_to_one":
        return None
    match = derived.join_match(model, ref)
    if match is None or match.measurement is None:
        return SourceSide(ref, unknown="no result of its join_match probe stands")
    if why := derived.contradicts(model, pair[0].id, match):
        return SourceSide(ref, unknown=f"the counts of {match.id} contradict each other ({why})")
    measured = dict(match.measurement)
    counts = {key: derived.whole_number(measured, key) for key in JOIN_COUNTS}
    if lacks := [key for key, count in counts.items() if count is None]:
        return SourceSide(ref, unknown=f"{match.id} holds no usable {', '.join(lacks)}")
    source, left, right, target = (counts[key] or 0 for key in JOIN_COUNTS)
    if target == 0:
        return SourceSide(ref, unknown=f"{match.id} read no target row")
    side = SourceSide(ref, source - left, target - right)
    if side.contradicted or _strict(model, *pair):
        return side
    row, leave = "a source row without a value in a field it compares", "leave"
    if _by_period(*pair):
        row, leave = f"{row} or to one that first_period takes out", "can leave"
    why = (
        f"the join may give a partner to {row}, and the counts of {match.id} {leave} such a row out"
    )
    return SourceSide(ref, unknown=f"{why}, D-080")


def _by_period(source: Entity, rel: Relationship) -> bool:
    """A self-reference that states ``first_period``. Its probe can leave the rows of the
    first period, and those without a period, out of ``source_rows`` (D-026)."""
    return rel.first_period is not None and rel.targets == (source.id,)


def _strict(model: Model, source: Entity, rel: Relationship) -> bool:
    """Whether the counts of ``join_match`` are known to hold every source row that may find a
    partner. Read from the text of the join and ``first_period``."""
    if not isinstance(rel.join, str) or rel.status is not None or _by_period(source, rel):
        return False
    target = rel.targets[0]
    ends = [source, *([model.entities[target]] if target in model.entities else [])]
    fields = {(entity.id, f.address) for entity in ends for f in entity.fields}
    return joins.strict(rel.join, source.id, target, fields)
