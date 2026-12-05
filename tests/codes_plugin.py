"""Record every issue code a test session produces (ROADMAP rule 6: a check that has never
failed is not trusted).

Every issue is a ``LoadIssue``, so the plugin wraps its constructor and keeps the code. With
``FACT_ALL_CODES=1`` the session fails at its end when a code that the source can produce
(``tests/test_issue_codes.py``) was produced by no test, and lists those codes. Set it on a run
of the whole suite only: a part of it produces a part of the codes. The result does not depend
on the order the tests run in. Issues made in a subprocess (the installed wheel) are not seen.
"""

import os
from collections.abc import Callable
from typing import Any

import pytest

from factmodel.model.loader import LoadIssue

PRODUCED: set[str] = set()
_init: Callable[..., None] = LoadIssue.__init__


def _recording_init(self: LoadIssue, *args: Any, **kwargs: Any) -> None:
    _init(self, *args, **kwargs)
    PRODUCED.add(self.code)


LoadIssue.__init__ = _recording_init  # type: ignore[method-assign]


def unproduced() -> list[str]:
    from tests.test_issue_codes import source_codes

    return sorted(source_codes()[0] - PRODUCED)


@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if os.environ.get("FACT_ALL_CODES") != "1":
        return
    missing = unproduced()
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if missing:
        if reporter is not None:
            reporter.write_line(
                f"FACT_ALL_CODES: {len(missing)} issue code(s) no test produced: "
                + ", ".join(missing),
                red=True,
            )
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
    elif reporter is not None:
        reporter.write_line(f"FACT_ALL_CODES: every issue code was produced ({len(PRODUCED)})")
