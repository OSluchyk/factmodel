"""Where a node of a YAML document stands, also one that a merge (``<<: *anchor``) gives."""

import pytest

from factmodel.io.yaml_strict import loads

TEXT = """\
- &first
  key: a
  evidence:
  - e1
- <<: *first
  key: b
- {<<: *first, key: c}
- <<: [*first, {more: [1]}]
  key: d
"""


@pytest.mark.parametrize(
    ("location", "place"),
    [
        ([0, "evidence"], (3, 3)),
        ([0, "evidence", 0], (4, 5)),
        ([1, "key"], (6, 3)),
        ([1, "evidence"], (5, 3)),
        ([1, "evidence", 0], (5, 3)),
        ([1, "absent"], (5, 3)),
        ([2, "evidence"], (7, 3)),
        ([3, "more", 0], (8, 3)),
    ],
)
def test_a_merged_node_stands_at_the_mapping_that_takes_it_over(
    location: list[str | int], place: tuple[int, int]
) -> None:
    assert loads(TEXT).position(location) == place
