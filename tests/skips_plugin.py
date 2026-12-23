"""Fail a skip that the run was meant not to have.

A skipped test reports as passed. With ``FACT_REQUIRE_TOOLS=1`` a skip fails instead: the
variable says that the run provides every tool a test asks for (PostgreSQL, the sqlite3 and
DuckDB shells, dbt, mkdocs, the DuckDB ``tpch`` extension, the extras). CI sets it in each job
that provides them (``tests/test_skips.py`` reads the workflow). Without the variable a skip is
a skip, so a run without PostgreSQL or a shell stays possible.

A test that runs only when a variable is set carries ``@pytest.mark.opt_in("<VARIABLE>")``. Its
skip stays a skip when the reason names that variable, and fails for any other reason: a test
that waits for ``FACT_DSN_QCEW_REAL`` still fails when its DuckDB extra is missing.

Under pytest-xdist (``-n``) each worker judges its own tests; the report it sends is the
failed one.
"""

import os
from typing import Any

import pytest

VARIABLE = "FACT_REQUIRE_TOOLS"
MARK = "opt_in"


def required() -> bool:
    return os.environ.get(VARIABLE) == "1"


def reason_of(report: pytest.TestReport) -> str:
    """The reason of a skipped report: pytest keeps it as ``(file, line, "Skipped: <reason>")``."""
    kept = report.longrepr
    text = str(kept[2]) if isinstance(kept, tuple) and len(kept) == 3 else str(kept)
    return text.removeprefix("Skipped: ")


def opted_in(item: pytest.Item, reason: str) -> bool:
    """True when the test waits for a variable and the reason names it."""
    return any(str(name) in reason for mark in item.iter_markers(MARK) for name in mark.args)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"{MARK}(variable): the test runs only when the variable is set; its skip for that "
        f"reason is kept under {VARIABLE}=1",
    )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Any:
    report: pytest.TestReport = yield
    # an expected failure also reports as skipped; it ran, so it is not a skip
    if not required() or not report.skipped or hasattr(report, "wasxfail"):
        return report
    reason = reason_of(report)
    if opted_in(item, reason):
        return report
    report.outcome = "failed"
    report.longrepr = (
        f"skipped where {VARIABLE}=1 says the run provides what the test needs: {reason}\n"
        f'Provide it, or mark the test @pytest.mark.{MARK}("<VARIABLE>") when it runs only '
        f"with a variable the reason names."
    )
    return report
