"""The two workflows of the release: the upload to PyPI with Trusted Publishing, and the job
that installs the published package and runs ``fact demo``."""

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
