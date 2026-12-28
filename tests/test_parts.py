"""The parts of the suite (``tests/parts_plugin.py``) hold every test once, and CI runs them all."""

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

from tests import parts_plugin

ROOT = Path(__file__).resolve().parents[1]
CASES = """
import pytest


@pytest.mark.parametrize("n", range(40))
def test_case(n):
    assert n != 7
"""


def _run(folder: Path, part: str | None, *more: str) -> subprocess.CompletedProcess[str]:
    (folder / "test_cases.py").write_text(CASES, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FACT_", "PYTEST_"))}
    if part is not None:
        env[parts_plugin.VARIABLE] = part
    env["PYTHONPATH"] = str(ROOT)
    command = [sys.executable, "-m", "pytest", "-p", "tests.parts_plugin", "-p", "no:cacheprovider"]
    return subprocess.run(
        [*command, "--rootdir", str(folder), "-v", *more, str(folder / "test_cases.py")],
        cwd=folder,
        env=env,
        capture_output=True,
        text=True,
    )


def _ran(done: subprocess.CompletedProcess[str]) -> list[int]:
    lines = [line for line in done.stdout.splitlines() if re.search("PASSED|FAILED", line)]
    return sorted(int(n) for line in lines[:40] for n in re.findall(r"test_case\[(\d+)\]", line))


@pytest.mark.parametrize("workers", [(), ("-n", "2")], ids=["one process", "two workers"])
def test_each_test_is_in_one_part_and_a_failure_is_in_its_part(
    tmp_path: Path, workers: tuple[str, ...]
) -> None:
    runs = [_run(tmp_path, f"{part}/3", "--tb=no", "-rN", *workers) for part in (1, 2, 3)]
    parts = [_ran(done) for done in runs]
    assert all(parts)
    assert sorted(n for part in parts for n in part) == list(range(40))
    assert [done.returncode for done in runs] == [int(7 in part) for part in parts]


def test_the_whole_suite_runs_without_the_variable(tmp_path: Path) -> None:
    assert _ran(_run(tmp_path, None, "--tb=no", "-rN")) == list(range(40))


@pytest.mark.parametrize("value", ["", "0/4", "5/4", "1", "1/0", "a/b", "1/4 "])
def test_a_value_that_names_no_part_stops_the_run(tmp_path: Path, value: str) -> None:
    done = _run(tmp_path, value)
    assert done.returncode == pytest.ExitCode.USAGE_ERROR
    assert "is no part of the suite" in done.stdout + done.stderr


def test_the_suite_loads_the_plugin(pytestconfig: pytest.Config) -> None:
    assert pytestconfig.pluginmanager.has_plugin("tests.parts_plugin")


def _jobs() -> dict[str, Any]:
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    jobs: dict[str, Any] = YAML(typ="safe").load(text)["jobs"]
    return jobs


def test_ci_runs_every_part() -> None:
    tests = _jobs()["tests"]
    parts = tests["strategy"]["matrix"]["part"]
    assert parts == list(range(1, len(parts) + 1))
    assert tests["env"][parts_plugin.VARIABLE] == f"${{{{ matrix.part }}}}/{len(parts)}"
    # the night makes every code, so it runs the whole suite
    assert parts_plugin.VARIABLE not in str(_jobs()["heavy"]) + str(_jobs()["fresh"])


def test_check_passes_only_when_every_other_job_of_the_commit_passed() -> None:
    """The merge gate and a reader of a pull request look at `check` alone."""
    jobs = _jobs()
    check = jobs["check"]
    of_the_commit = {name for name, job in jobs.items() if "'pull_request'" in job["if"]}
    assert set(check["needs"]) == of_the_commit - {"check"} == {"static", "tests"}
    # without this a failed job would skip `check`, and GitHub shows a skipped job as passed
    assert check["if"].startswith("!cancelled() && ")
    (step,) = check["steps"]
    results = {f"${{{{ needs.{name}.result }}}}" for name in check["needs"]}
    assert set(step["env"].values()) == results
    names = sorted(step["env"])
    for bad in [None, *names]:
        for word in ("failure", "skipped", "cancelled", ""):
            env = {name: word if name == bad else "success" for name in names}
            done = subprocess.run(["bash", "-e", "-c", step["run"]], env={**os.environ, **env})
            assert (done.returncode == 0) is (bad is None)
