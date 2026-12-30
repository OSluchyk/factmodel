"""A skip that CI should not have fails the run (``tests/skips_plugin.py``), and the workflow
provides what each skip reason of the suite asks for.

Three things are held together here:

- the plugin: with ``FACT_REQUIRE_TOOLS=1`` a skip fails, unless the test waits for a variable
  and the reason names it;
- the reasons: every reason a test of the suite can skip for is in ``REASONS``, with who
  provides what it asks for, so a new reason cannot be added without saying who provides it;
- the workflow: each provider is in ``.github/workflows/ci.yml``, in every job that sets
  ``FACT_REQUIRE_TOOLS``, and each job names its skipped tests (``-rs``).
"""

import ast
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

from tests import skips_plugin

ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / ".github" / "workflows" / "ci.yml"
SHELL = ROOT / "scripts" / "ci" / "duckdb-shell.sh"

# who provides what a reason asks for, in a job that sets FACT_REQUIRE_TOOLS
LOCKED = "the locked environment: `uv sync --locked` installs the dev group and its extras"
RUNNER = "the image of the runner: ubuntu-latest holds bash, git, curl, perl, sqlite3, psql"
POSTGRES = "the postgres service of the job and FACT_PG_DSN"
DUCKDB_SHELL = "the step that runs scripts/ci/duckdb-shell.sh"
NETWORK = "the network of the runner: DuckDB installs its tpch extension from its repository"
UV = "the astral-sh/setup-uv action"
PROVIDERS = {LOCKED, RUNNER, POSTGRES, DUCKDB_SHELL, NETWORK, UV}

# a variable a test waits for (@pytest.mark.opt_in), and the job that sets it; None when no job
# does: the published BLS files are not in CI
OPT_IN: dict[str, str | None] = {"FACT_NAME_GRID": "heavy", "FACT_DSN_QCEW_REAL": None}

# every reason a test of the suite skips for: a provider, or the variable the test waits for
REASONS = {
    "DuckDB tpch extension unavailable": NETWORK,
    "the DuckDB tpch extension cannot be installed here": NETWORK,
    "FACT_PG_DSN is not set": POSTGRES,
    "FACT_PG_DSN not set (CI only)": POSTGRES,
    "needs FACT_PG_DSN": POSTGRES,
    "the user of FACT_PG_DSN may not create file_fdw": POSTGRES,
    "the user of FACT_PG_DSN may not create a database with file_fdw": POSTGRES,
    "duckdb CLI not installed": DUCKDB_SHELL,
    "dbt-core not installed": LOCKED,
    "duckdb not installed": LOCKED,
    "extra [duckdb] not installed": LOCKED,
    "no [duckdb] extra": LOCKED,
    "mkdocs not installed": LOCKED,
    "the psycopg driver is not installed": LOCKED,
    "importorskip duckdb": LOCKED,
    "importorskip sqlalchemy": LOCKED,
    # the test needs the driver to be absent; the locked environment does not hold it
    "the MySQLdb driver is installed": LOCKED,
    "needs bash and curl": RUNNER,
    "needs bash and git": RUNNER,
    "needs git": RUNNER,
    "needs bash and the sqlite3 shell": RUNNER,
    "psql not installed": RUNNER,
    "sqlite3 CLI not installed": RUNNER,
    "sqlite3 or perl not installed": RUNNER,
    "the file system refuses a name that is not UTF-8": RUNNER,
    "uv not installed": UV,
    "needs FACT_NAME_GRID=1": "FACT_NAME_GRID",
    "set FACT_DSN_QCEW_REAL to a database built by examples/qcew/scripts/load.sh": (
        "FACT_DSN_QCEW_REAL"
    ),
}


# --- the plugin --------------------------------------------------------------------------------

CASES = """
import pytest


def test_runs():
    pass


@pytest.mark.skipif(True, reason="sqlite3 CLI not installed")
def test_skips_for_a_tool():
    pass


def test_skips_in_its_body():
    pytest.skip("needs FACT_PG_DSN")


@pytest.fixture
def database():
    pytest.skip("the DuckDB tpch extension cannot be installed here")


def test_skips_in_its_fixture(database):
    pass


def test_skips_on_a_missing_module():
    pytest.importorskip("no_such_module_here")


@pytest.mark.opt_in("FACT_NAME_GRID")
def test_waits_for_a_variable():
    pytest.skip("needs FACT_NAME_GRID=1")


@pytest.mark.opt_in("FACT_NAME_GRID")
def test_waits_for_a_variable_and_lacks_a_tool():
    pytest.skip("needs FACT_PG_DSN")


@pytest.mark.xfail(reason="known")
def test_fails_as_expected():
    assert False
"""
SKIPS = {
    "test_skips_for_a_tool": "sqlite3 CLI not installed",
    "test_skips_in_its_body": "needs FACT_PG_DSN",
    "test_skips_in_its_fixture": "the DuckDB tpch extension cannot be installed here",
    "test_skips_on_a_missing_module": "could not import 'no_such_module_here'",
    "test_waits_for_a_variable_and_lacks_a_tool": "needs FACT_PG_DSN",
}
WORDS = "PASSED|FAILED|SKIPPED|XFAIL|ERROR"
# one process writes the test, then the outcome; a worker of pytest-xdist the other way round
OUTCOME = re.compile(rf"^test_cases\.py::(\w+) ({WORDS})|({WORDS}) test_cases\.py::(\w+) *$", re.M)


def _pytest(tmp_path: Path, required: str | None, *more: str) -> subprocess.CompletedProcess[str]:
    """Run the cases in a process of their own, with the plugin and nothing else of the suite."""
    (tmp_path / "test_cases.py").write_text(CASES, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FACT_", "PYTEST_"))}
    if required is not None:
        env[skips_plugin.VARIABLE] = required
    env["PYTHONPATH"] = str(ROOT)
    command = [sys.executable, "-m", "pytest", "-p", "tests.skips_plugin", "-p", "no:cacheprovider"]
    return subprocess.run(
        [*command, "--rootdir", str(tmp_path), "-rs", *more, str(tmp_path / "test_cases.py")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )


def _outcomes(done: subprocess.CompletedProcess[str]) -> dict[str, str]:
    return {a or d: b or c for a, b, c, d in OUTCOME.findall(done.stdout)}


@pytest.mark.parametrize("value", [None, "", "0", "yes"])
def test_a_skip_is_a_skip_when_the_variable_is_not_one(tmp_path: Path, value: str | None) -> None:
    done = _pytest(tmp_path, value, "-v")
    assert done.returncode == 0, done.stdout + done.stderr
    outcomes = _outcomes(done)
    assert outcomes.pop("test_runs") == "PASSED"
    assert outcomes.pop("test_fails_as_expected") == "XFAIL"
    assert outcomes.pop("test_waits_for_a_variable") == "SKIPPED"
    assert outcomes == dict.fromkeys(SKIPS, "SKIPPED")
    # -rs names each skipped test and its reason
    for reason in SKIPS.values():
        assert reason in done.stdout


@pytest.mark.parametrize("workers", [(), ("-n", "2")], ids=["one process", "two workers"])
def test_a_skip_fails_when_the_run_provides_the_tools(
    tmp_path: Path, workers: tuple[str, ...]
) -> None:
    done = _pytest(tmp_path, "1", "-v", *workers)
    assert done.returncode == 1, done.stdout + done.stderr
    outcomes = _outcomes(done)
    assert outcomes.pop("test_runs") == "PASSED"
    # an expected failure ran: it is not a skip
    assert outcomes.pop("test_fails_as_expected") == "XFAIL"
    # the test waits for a variable and the reason names it
    assert outcomes.pop("test_waits_for_a_variable") == "SKIPPED"
    # every other skip fails, the one of a test that waits for a variable but lacks a tool too;
    # pytest calls a failure ahead of the test body (a skipif mark, a fixture) an error
    ahead = {"test_skips_for_a_tool", "test_skips_in_its_fixture"}
    assert outcomes == {name: "ERROR" if name in ahead else "FAILED" for name in SKIPS}
    for reason in SKIPS.values():
        assert (
            f"skipped where FACT_REQUIRE_TOOLS=1 says the run provides what the test needs: "
            f"{reason}" in done.stdout
        )
    assert "3 failed, 1 passed, 1 skipped, 1 xfailed, 2 errors" in done.stdout


def test_the_suite_loads_the_plugin(pytestconfig: pytest.Config) -> None:
    assert pytestconfig.pluginmanager.has_plugin("tests.skips_plugin")
    conftest = (ROOT / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert '"tests.skips_plugin"' in conftest


# --- the reasons of the suite ------------------------------------------------------------------


def _text(node: ast.expr, path: Path) -> str:
    assert isinstance(node, ast.Constant) and isinstance(node.value, str), (
        f"{path}:{node.lineno}: a skip reason is written as plain text, so that it can be listed"
    )
    return node.value


def reasons() -> dict[str, list[str]]:
    """Every reason a test file can skip for, with the places that name it."""
    found: dict[str, list[str]] = {}
    for path in sorted((ROOT / "tests").rglob("*.py")):
        if "fixtures" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            named = {k.arg: k.value for k in node.keywords}
            if node.func.attr == "skipif":
                assert "reason" in named, f"{path}:{node.lineno}: skipif without a reason"
                reason = _text(named["reason"], path)
            elif node.func.attr == "skip" and ast.unparse(node.func) in {
                "pytest.skip",
                "pytest.mark.skip",
            }:
                assert node.args or "reason" in named, f"{path}:{node.lineno}: skip, no reason"
                reason = _text(node.args[0] if node.args else named["reason"], path)
            elif node.func.attr == "importorskip":
                reason = f"importorskip {_text(node.args[0], path)}"
            else:
                continue
            found.setdefault(reason, []).append(f"{path.relative_to(ROOT)}:{node.lineno}")
    return found


def test_every_skip_reason_of_the_suite_says_who_provides_it() -> None:
    found = reasons()
    unknown = {reason: places for reason, places in found.items() if reason not in REASONS}
    assert not unknown, f"add each to REASONS with who provides it in CI: {unknown}"
    gone = sorted(set(REASONS) - set(found))
    assert not gone, f"no test skips for these any more, take them out of REASONS: {gone}"
    for reason, provider in REASONS.items():
        assert provider in PROVIDERS or provider in OPT_IN, reason
        # the plugin keeps the skip of a test that waits for a variable by this name
        if provider in OPT_IN:
            assert provider in reason


def test_a_test_that_waits_for_a_variable_is_marked() -> None:
    """Each place that skips for a variable is in a test file that marks a test with it, and no
    mark names a variable that is not listed."""
    found = reasons()
    marked = re.compile(r'@pytest\.mark\.opt_in\("(\w+)"\)')
    seen: set[str] = set()
    for reason, provider in REASONS.items():
        if provider not in OPT_IN:
            continue
        for place in found[reason]:
            text = (ROOT / place.rsplit(":", 1)[0]).read_text(encoding="utf-8")
            assert provider in marked.findall(text), place
            seen.add(provider)
    assert seen == set(OPT_IN)
    for path in (ROOT / "tests").rglob("*.py"):
        if path == Path(__file__):
            continue
        for variable in marked.findall(path.read_text(encoding="utf-8")):
            assert variable in OPT_IN, f"{path.relative_to(ROOT)}: {variable}"


# --- the workflow ------------------------------------------------------------------------------


def _jobs() -> dict[str, Any]:
    jobs: dict[str, Any] = YAML(typ="safe").load(CI.read_text(encoding="utf-8"))["jobs"]
    return jobs


def _tests(job: Any) -> Any:
    (step,) = [s for s in job["steps"] if "pytest" in s.get("run", "")]
    return step


def _env(job: Any) -> dict[str, str]:
    """The variables a job gives its tests: none when it runs no test."""
    if not any("pytest" in s.get("run", "") for s in job["steps"]):
        return {}
    return {**job.get("env", {}), **_tests(job).get("env", {})}


def _before_the_tests(job: Any) -> list[Any]:
    steps: list[Any] = job["steps"]
    return steps[: steps.index(_tests(job))]


def provided(job: Any) -> set[str]:
    """The providers a job of the workflow holds, each ahead of its tests."""
    out = set()
    before = _before_the_tests(job)
    if any(s.get("run") == "uv sync --locked" for s in before):
        out.add(LOCKED)
    if job["runs-on"] == "ubuntu-latest":
        out |= {RUNNER, NETWORK}
    if "postgres" in job.get("services", {}) and "FACT_PG_DSN" in _env(job):
        out.add(POSTGRES)
    shell = [s for s in before if "scripts/ci/duckdb-shell.sh" in s.get("run", "")]
    if shell and '>> "$GITHUB_PATH"' in shell[0]["run"]:
        out.add(DUCKDB_SHELL)
    if any(s.get("uses", "").startswith("astral-sh/setup-uv@") for s in before):
        out.add(UV)
    return out


def test_every_job_names_its_skipped_tests() -> None:
    jobs = _jobs()
    assert set(jobs) == {"static", "tests", "check", "heavy", "fresh"}
    for name in ("tests", "heavy", "fresh"):
        job = jobs[name]
        assert re.search(r"pytest -q -n auto -rs$", _tests(job)["run"]), name


def test_a_job_that_requires_the_tools_provides_each_of_them() -> None:
    jobs = _jobs()
    requiring = {n for n, job in jobs.items() if skips_plugin.VARIABLE in _env(job)}
    # the two jobs on the locked dependencies; `fresh` has no PostgreSQL and reports only
    assert requiring == {"tests", "heavy"}
    needed = {p for p in REASONS.values() if p in PROVIDERS}
    assert needed == PROVIDERS
    for name in sorted(requiring):
        assert _env(jobs[name])[skips_plugin.VARIABLE] == "1", name
        missing = needed - provided(jobs[name])
        assert not missing, (
            f"job {name} sets {skips_plugin.VARIABLE} and does not provide: {missing}"
        )


def test_a_job_that_loses_a_provider_is_seen() -> None:
    """The check above is not true of any workflow: a job that loses a step or its service, or
    that gets its shell after the tests, is told apart."""
    job = _jobs()["tests"]
    assert provided(job) == PROVIDERS
    (shell,) = [s for s in job["steps"] if s.get("name") == "DuckDB shell"]
    others = [s for s in job["steps"] if s is not shell]
    assert provided({**job, "steps": others}) == PROVIDERS - {DUCKDB_SHELL}
    assert provided({**job, "steps": [*others, shell]}) == PROVIDERS - {DUCKDB_SHELL}
    assert provided({**job, "services": {}}) == PROVIDERS - {POSTGRES}
    assert provided({**job, "env": {}}) == PROVIDERS - {POSTGRES}
    unlocked = [{**s, "run": "uv sync"} if s.get("name") == "Install" else s for s in job["steps"]]
    assert provided({**job, "steps": unlocked}) == PROVIDERS - {LOCKED}


def test_a_variable_a_test_waits_for_is_set_in_its_job_only() -> None:
    jobs = _jobs()
    for variable, where in OPT_IN.items():
        setting = {name for name, job in jobs.items() if variable in _env(job)}
        if where is None:
            assert not setting, variable
        else:
            # a job that requires the tools sets it, so the test runs in a job where a skip fails
            assert where in setting and skips_plugin.VARIABLE in _env(jobs[where]), variable


def locked_duckdb(root: Path) -> str:
    """The ``duckdb`` version of the committed ``uv.lock``: the file of the last commit, not the
    one on disk. The job ``fresh`` runs ``uv sync --upgrade``, which rewrites the file on disk
    with the newest versions, and it does not use the shell. Outside a git repository (an
    unpacked archive) the file on disk is the only one."""
    done = subprocess.run(
        ["git", "-C", str(root), "show", "HEAD:./uv.lock"], capture_output=True, text=True
    )
    text = done.stdout if done.returncode == 0 else (root / "uv.lock").read_text(encoding="utf-8")
    (version,) = [p["version"] for p in tomllib.loads(text)["package"] if p["name"] == "duckdb"]
    return str(version)


def _lock(version: str) -> str:
    return f'version = 1\n\n[[package]]\nname = "duckdb"\nversion = "{version}"\n'


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_locked_version_is_read_from_the_last_commit(tmp_path: Path) -> None:
    """A lock rewritten on disk and not committed (``uv sync --upgrade``) is not the one read;
    a committed one is."""
    lock = tmp_path / "uv.lock"
    lock.write_text(_lock("2.0.0"), encoding="utf-8")
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.org"]
    for command in (["init", "-q"], ["add", "uv.lock"], ["commit", "-q", "-m", "lock"]):
        subprocess.run([*git, *command], check=True, capture_output=True)
    lock.write_text(_lock("2.0.1"), encoding="utf-8")
    assert locked_duckdb(tmp_path) == "2.0.0"
    subprocess.run([*git, "commit", "-q", "-am", "bump"], check=True, capture_output=True)
    assert locked_duckdb(tmp_path) == "2.0.1"


def test_the_locked_version_is_read_from_the_file_outside_a_repository(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text(_lock("1.9.9"), encoding="utf-8")
    assert locked_duckdb(tmp_path) == "1.9.9"


def test_the_duckdb_shell_is_the_version_of_the_locked_module() -> None:
    """A shell reads a database file of its own version only: the shell of one version could not
    read a file the module of the next wrote. The lock is the committed one, the one the jobs
    that get the shell install from (``uv sync --locked``)."""
    text = SHELL.read_text(encoding="utf-8")
    module = locked_duckdb(ROOT)
    (version,) = re.findall(r"^VERSION=(\S+)$", text, re.MULTILINE)
    assert version == module, "name the file of the new version, and its digest, in the script"
    # the file is named by its digest, and a file with another digest stops the script
    (digest,) = re.findall(r"^SHA256=(\S+)$", text, re.MULTILINE)
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    (url,) = re.findall(r'^URL="(\S+)"$', text, re.MULTILINE)
    assert url.startswith("https://files.pythonhosted.org/packages/") and url.endswith("/$FILE")
    assert 'echo "$SHA256  $work/$FILE" | sha256sum --check --quiet' in text
    assert "set -euo pipefail" in text
    assert text.index("sha256sum --check") < text.index("unzip")
    assert os.access(SHELL, os.X_OK)
