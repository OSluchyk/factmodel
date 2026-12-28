"""Run one part of the suite, so that CI can share the tests among several machines.

``FACT_TEST_PART=2/4`` keeps the tests of the second of four parts and deselects the others.
Without the variable the whole suite runs.

The part of a test comes from its id alone, not from its place in the list. So each test is in
exactly one part, whatever the order a machine collects them in, and a new test needs no entry
anywhere. Do not set it with ``FACT_ALL_CODES=1``: a part of the suite makes a part of the codes.
"""

import os
import re
import zlib

import pytest

VARIABLE = "FACT_TEST_PART"


def part_of(nodeid: str, parts: int) -> int:
    """The part of a test, from 1 to ``parts``."""
    return zlib.crc32(nodeid.encode("utf-8", "surrogatepass")) % parts + 1


def chosen(value: str) -> tuple[int, int]:
    """``"2/4"`` as (2, 4). A value that names no part stops the run: it must not pass as empty."""
    found = re.fullmatch(r"([1-9]\d*)/([1-9]\d*)", value)
    if found is None or int(found[1]) > int(found[2]):
        raise pytest.UsageError(f"{VARIABLE}={value!r} is no part of the suite; write it as 2/4")
    return int(found[1]), int(found[2])


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    value = os.environ.get(VARIABLE)
    if value is None:
        return
    part, parts = chosen(value)
    kept = [item for item in items if part_of(item.nodeid, parts) == part]
    config.hook.pytest_deselected(items=[i for i in items if part_of(i.nodeid, parts) != part])
    items[:] = kept
