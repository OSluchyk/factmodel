"""Record every issue code a test session produces (ROADMAP rule 6: a check that has never
failed is not trusted).

Every issue is a ``LoadIssue``, so the plugin wraps its constructor and keeps the code. With
``FACT_ALL_CODES=1`` the session fails at its end when a code that the source can produce
(``tests/test_issue_codes.py``) was produced by no test, and lists those codes. Set it on a run
of the whole suite only: a part of it produces a part of the codes. The result does not depend
on the order the tests run in. Issues made in a subprocess (the installed wheel) are not seen.

The plugin also keeps the codes by the test that made them. With ``FACT_ALL_CODES=1`` the session
fails when a line of the first list of ``docs/guarantees.md`` stands for a code that none of the
tests it names produced (``HAS`` in ``tests/docs/test_guarantees.py``).

Under pytest-xdist (``-n``) each worker keeps the codes of its own tests and sends them to the
controller when it ends (``workeroutput``); the controller adds them up and judges the whole
run. A worker never judges: it holds a part of the suite.
"""

import os
from collections.abc import Callable
from typing import Any

import pytest

from factmodel.model.loader import LoadIssue

PRODUCED: set[str] = set()
BY_TEST: dict[str, set[str]] = {}
_current: list[str] = []
_init: Callable[..., None] = LoadIssue.__init__


def _recording_init(self: LoadIssue, *args: Any, **kwargs: Any) -> None:
    _init(self, *args, **kwargs)
    PRODUCED.add(self.code)
    if _current:
        BY_TEST.setdefault(_current[-1], set()).add(self.code)


LoadIssue.__init__ = _recording_init  # type: ignore[method-assign]


def unproduced() -> list[str]:
    from tests.test_issue_codes import source_codes

    return sorted(source_codes()[0] - PRODUCED)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None) -> Any:
    _current.append(item.nodeid.removeprefix("tests/"))
    try:
        return (yield)
    finally:
        _current.pop()


def _produced_by(test: str) -> set[str]:
    """The codes made by a test as a line names it: with its case, or every case of it."""
    out: set[str] = set()
    for nodeid, codes in BY_TEST.items():
        if nodeid == test or ("[" not in test and nodeid.startswith(f"{test}[")):
            out |= codes
    return out


def unbound() -> list[str]:
    """Each code a line of the first list stands for that none of its named tests produced."""
    from tests.docs.test_guarantees import HAS

    out = []
    for (line, _), (codes, tests) in HAS.items():
        made = set().union(*(_produced_by(t) for t in tests))
        out += [f"{code} ({line[:40]}...)" for code in codes.split() if code not in made]
    return out


def export() -> dict[str, Any]:
    """The codes of this process, as plain lists a worker can send."""
    return {
        "produced": sorted(PRODUCED),
        "by_test": {test: sorted(codes) for test, codes in BY_TEST.items()},
    }


def absorb(output: dict[str, Any] | None) -> None:
    """Add the codes a worker sent to those of this process."""
    if not output:
        return
    PRODUCED.update(output["produced"])
    for test, codes in output["by_test"].items():
        BY_TEST.setdefault(test, set()).update(codes)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: Any, error: Any) -> None:
    absorb(getattr(node, "workeroutput", {}).get("fact_codes"))


@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if os.environ.get("FACT_ALL_CODES") != "1":
        return
    workeroutput = getattr(session.config, "workeroutput", None)
    if workeroutput is not None:
        # an xdist worker: send the codes, the controller judges the whole run
        workeroutput["fact_codes"] = export()
        return
    missing = unproduced()
    loose = unbound()
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if loose:
        if reporter is not None:
            reporter.write_line(
                f"FACT_ALL_CODES: {len(loose)} code(s) of a line of docs/guarantees.md that no "
                "test the line names produced: " + ", ".join(loose),
                red=True,
            )
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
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
