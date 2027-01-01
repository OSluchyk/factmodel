"""Whether the counts of a ``one_to_one`` relationship contradict what it says of its source
(D-074, D-089).

``one_to_one`` promises at most one source row for a target row, and no probe measures that
side. The ``join_match`` probe counts both ends of the join, and each source row with a partner
meets a target row with a partner. So more matched source rows than matched target rows forces a
target row that meets two source rows. The gate, ``fact status`` and ``fact migrate`` read this
one rule; files only.

``source_rows`` can leave out a source row without a value in a field the join compares. Only a
join built from plain comparisons (``joins.plain_comparisons``) is known to give such a row no
partner. For any other join, and for a self-reference that states ``first_period``, counts that do
not contradict the declaration are not taken as compared (D-089).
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
    which no row was read (D-037) say nothing, and nor do counts without a contradiction where the
    join may give a partner to a source row they leave out (D-089)."""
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
    if not side.contradicted and (why := _not_read(*pair, match.id)):
        return SourceSide(ref, unknown=why)
    return side


def _not_read(source: Entity, rel: Relationship, record: str) -> str | None:
    """Why the counts of the record may leave out a source row that has a partner; None for a
    join known to give such a row none. Read from the text of the join, the ids of its ends and
    ``first_period`` alone: not from what a field declares, and not from the query of the probe."""
    target = rel.targets[0]
    if not isinstance(rel.join, str) or not joins.plain_comparisons(rel.join, source.id, target):
        return (
            "the join is not one text built only from plain comparisons joined by AND, so its form "
            "was not read; such a join may give a partner to a source row without a value in a "
            f"field it compares, and the counts of {record} can leave such a row out, D-089"
        )
    if rel.first_period is not None and target == source.id:
        return (
            "the join is a self-reference that states first_period; the rows that this can take "
            f"out of the counts of {record}, those of the first period and those without a "
            "period, may have a partner, D-089"
        )
    return None
