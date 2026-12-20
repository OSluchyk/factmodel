"""The two workflows of the release: the upload to PyPI with Trusted Publishing, and the job
that installs the published package and runs ``fact demo``."""

import tomllib
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
FLOWS = ROOT / ".github" / "workflows"


def _flow(name: str) -> Any:
    return YAML(typ="safe").load((FLOWS / name).read_text(encoding="utf-8"))


def _runs(job: Any) -> str:
    return "\n".join(step.get("run", "") for step in job["steps"])


def test_the_upload_runs_on_a_published_release_with_trusted_publishing() -> None:
    flow = _flow("publish.yml")
    assert flow["on"] == {"release": {"types": ["published"]}}
    (job,) = flow["jobs"].values()
    assert job["environment"]["name"] == "pypi"
    assert job["permissions"]["id-token"] == "write"
    runs = _runs(job)
    assert "uv publish --trusted-publishing always" in runs
    assert "twine check" in runs and '"v$version"' in runs


def test_no_workflow_reads_a_secret() -> None:
    for path in FLOWS.glob("*.yml"):
        text = path.read_text(encoding="utf-8")
        assert "${{ secrets." not in text and "TOKEN" not in text, path.name


def test_the_installed_package_runs_the_demo_on_three_systems() -> None:
    flow = _flow("installed.yml")
    assert flow["on"]["workflow_run"] == {"workflows": ["publish"], "types": ["completed"]}
    assert "schedule" in flow["on"]
    (job,) = flow["jobs"].values()
    assert job["strategy"]["matrix"]["os"] == ["ubuntu-latest", "macos-latest", "windows-latest"]
    # Windows runs and is reported; it does not block
    assert job["continue-on-error"] == "${{ matrix.os == 'windows-latest' }}"
    runs = _runs(job)
    # the package with no extra: what `pip install factmodel` gives
    assert "spec=factmodel\n" in runs and 'spec="factmodel==${TAG#v}"' in runs
    assert "factmodel[" not in runs
    assert "fact demo" in runs and "import sqlalchemy" in runs
    assert "while read -r command" in runs


def test_ci_checks_the_wheel_and_the_sdist() -> None:
    (step,) = [s for s in _flow("ci.yml")["jobs"]["check"]["steps"] if "twine" in s.get("run", "")]
    assert step["run"] == "uv build && uv run twine check dist/*"


def _step(job: Any, name: str) -> Any:
    (step,) = [s for s in job["steps"] if s.get("name") == name]
    return step


def test_ci_runs_once_per_commit() -> None:
    flow = _flow("ci.yml")
    on = flow["on"]
    # a push runs on main only: a pushed branch is checked by its pull request, a tag not at all
    assert on["push"] == {"branches": ["main"]}
    assert "tags" not in on["push"]
    assert on["pull_request"] is None
    assert "schedule" in on and "workflow_dispatch" in on
    # a new push cancels the run before it; the night's run and a push are apart
    assert flow["concurrency"]["cancel-in-progress"] is True
    group = flow["concurrency"]["group"]
    assert "github.ref" in group and "github.event_name" in group


def test_the_pull_request_job_is_the_locked_suite_with_postgresql_and_the_gates() -> None:
    job = _flow("ci.yml")["jobs"]["check"]
    assert job["if"] == "github.event_name == 'push' || github.event_name == 'pull_request'"
    assert "postgres" in job["services"] and "FACT_PG_DSN" in job["env"]
    assert _step(job, "Install")["run"] == "uv sync --locked"
    tests = _step(job, "Tests")
    assert tests["run"] == "uv run pytest -q -n auto"
    # the grids are the night's
    assert "FACT_NAME_GRID" not in str(job) and "FACT_ALL_CODES" not in str(job)
    runs = _runs(job)
    for example in ("chinook", "qcew", "tpch"):
        assert f"uv run fact check --root examples/{example}" in runs
    assert "mkdocs build --strict" in runs


def test_the_heavy_runs_are_the_nights() -> None:
    jobs = _flow("ci.yml")["jobs"]
    night = "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
    heavy, fresh = jobs["heavy"], jobs["fresh"]
    assert heavy["if"] == night and fresh["if"] == night
    grids = _step(heavy, "Tests with the grids")
    assert grids["run"] == "uv run pytest -q -n auto"
    assert grids["env"]["FACT_NAME_GRID"] == "1" and grids["env"]["FACT_ALL_CODES"] == "1"
    assert "postgres" in heavy["services"] and "FACT_PG_DSN" in heavy["env"]
    assert _step(heavy, "Install")["run"] == "uv sync --locked"
    # the newest dependencies, reported and never blocking
    assert _step(fresh, "Install the newest dependencies")["run"].startswith("uv sync --upgrade")
    assert _step(fresh, "Tests")["env"]["FACT_NAME_GRID"] == "1"
    assert fresh["continue-on-error"] is True


def test_parallel_tests_keep_the_tests_that_share_files_on_one_worker() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "--dist=loadgroup" in pyproject["tool"]["pytest"]["ini_options"]["addopts"]
    dev = pyproject["dependency-groups"]["dev"]
    assert any(d.startswith("pytest-xdist") for d in dev)
    for path in ("tests/docs/test_docs.py", "tests/docs/test_readme.py"):
        text = (ROOT / path).read_text(encoding="utf-8")
        assert '@pytest.mark.xdist_group("site_pages")' in text, path
