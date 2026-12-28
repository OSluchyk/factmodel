"""The workflows: CI, the upload to PyPI with Trusted Publishing and an attestation, the job
that installs the published package and runs ``fact demo``, and how every action is pinned."""

import os
import re
import tomllib
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
FLOWS = ROOT / ".github" / "workflows"
TEMPLATE = ROOT / "agent" / "templates" / "fact-check.yml"

# `uses: owner/action@<commit> # v1.2.3`: a commit, never a tag alone, and its version beside it
PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+(\.\d+){0,2}$")
USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(.+?)\s*$")
# folders that hold no file of the repository: tools, builds, the site
SKIPPED = {".git", ".venv", "venv", "node_modules", "site", "_site", "dist", "_work", "build"}


def uses_lines(path: Path) -> list[str]:
    """Every ``uses:`` value of a workflow file, as written (comment included)."""
    found = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = USES.match(line)
        if match:
            found.append(match.group(1))
    return found


def pins(path: Path) -> dict[str, str]:
    """The actions a workflow file names: ``owner/action`` to ``<commit> # <version>``."""
    return dict(value.split("@", 1) for value in uses_lines(path))


def workflow_files() -> list[Path]:
    """Every YAML file of the repository that could hold a ``uses:`` line."""
    found = []
    for folder, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d == ".github" or not (d in SKIPPED or d.startswith("."))]
        found += [Path(folder) / f for f in files if f.endswith((".yml", ".yaml"))]
    return found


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
    assert "twine check" in runs and '"v$version"' in runs
    # `uv publish` makes no attestation; the PyPA action makes one of each file (PEP 740)
    assert "uv publish" not in runs and "password" not in str(job)
    (upload,) = [s for s in job["steps"] if "gh-action-pypi-publish" in s.get("uses", "")]
    assert upload["uses"].startswith("pypa/gh-action-pypi-publish@")
    assert upload["with"]["attestations"] is True
    assert job["steps"][-1] is upload


def test_the_release_block_names_and_runs_the_attestation_check() -> None:
    text = (ROOT / "scripts" / "release" / "release.sh").read_text(encoding="utf-8")
    command = 'pypi-attestations verify pypi --repository "$REPOSITORY" "pypi:$file"'
    assert command in text and 'for file in "$WHEEL" "$SDIST"' in text
    # the release notes carry the command for each file
    notes = "uvx pypi-attestations verify pypi --repository $REPOSITORY pypi:$"
    assert f"{notes}WHEEL" in text and f"{notes}SDIST" in text
    assert 'REPOSITORY="https://github.com/OSluchyk/factmodel"' in text
    faq = (ROOT / "docs" / "faq.md").read_text(encoding="utf-8")
    repository = "--repository https://github.com/OSluchyk/factmodel pypi:factmodel-"
    assert f"uvx pypi-attestations verify pypi {repository}" in faq


def test_no_uses_line_names_a_tag_alone() -> None:
    files = workflow_files()
    assert TEMPLATE in files and FLOWS / "publish.yml" in files
    seen = 0
    for path in files:
        for value in uses_lines(path):
            seen += 1
            assert PINNED.match(value), f"{path.relative_to(ROOT)}: {value}"
    assert seen >= 16


def test_an_action_named_twice_names_one_commit() -> None:
    named: dict[str, set[str]] = {}
    for path in workflow_files():
        for action, pin in pins(path).items():
            named.setdefault(action, set()).add(pin)
    for action, found in named.items():
        assert len(found) == 1, f"{action}: {sorted(found)}"


def test_the_workflow_fact_init_writes_names_the_actions_of_ci() -> None:
    ci, template = pins(FLOWS / "ci.yml"), pins(TEMPLATE)
    assert set(template) == {"actions/checkout", "astral-sh/setup-uv"}
    for action, pin in template.items():
        assert pin == ci[action], action
    # the examples hold the file `fact init` wrote, kept current with it
    for example in ("chinook", "qcew", "tpch"):
        copy = ROOT / "examples" / example / ".github" / "workflows" / "fact-check.yml"
        assert pins(copy) == template, example


def test_dependabot_keeps_the_pins_current() -> None:
    config = YAML(typ="safe").load((ROOT / ".github" / "dependabot.yml").read_text("utf-8"))
    assert config["version"] == 2
    (update,) = config["updates"]
    assert update["package-ecosystem"] == "github-actions" and update["directory"] == "/"
    assert update["schedule"]["interval"] in {"weekly", "monthly"}
    assert update["cooldown"]["default-days"] >= 7


def test_no_workflow_reads_a_secret() -> None:
    for path in FLOWS.glob("*.yml"):
        text = path.read_text(encoding="utf-8")
        assert "${{ secrets." not in text and "TOKEN" not in text, path.name


def test_the_installed_package_runs_the_demo_on_three_systems() -> None:
    flow = _flow("installed.yml")
    assert flow["on"]["workflow_run"] == {"workflows": ["publish"], "types": ["completed"]}
    assert "schedule" in flow["on"]
    # a change to the job runs on its pull request; no other pull request runs it
    assert flow["on"]["pull_request"] == {"paths": [".github/workflows/installed.yml"]}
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


def test_the_installed_package_runs_the_gate_the_fingerprint_and_the_ddl_reader() -> None:
    """#22: past `fact demo`, on the files of the release installed, as git writes them on each
    system (CRLF on Windows)."""
    (job,) = _flow("installed.yml")["jobs"].values()
    names = [s.get("name") for s in job["steps"]]
    assert names.index("fact demo, then the two commands it prints") < names.index(
        "The tag of the version installed"
    )
    # the examples of the version installed, not of the branch the workflow runs from
    (checkout,) = [s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@")]
    assert checkout["with"]["ref"] == "${{ steps.installed.outputs.tag }}"
    assert checkout["with"]["persist-credentials"] is False
    assert (
        "import factmodel; print(factmodel.__version__)"
        in _step(job, "The tag of the version installed")["run"]
    )
    init = _step(job, "fact init, then the gate on what it writes")["run"]
    assert "fact init new-model --profile retail" in init and "fact check --root new-model" in init
    gate = _step(job, "The gate on the three examples")["run"]
    assert "for example in chinook qcew tpch" in gate
    assert 'echo "line ends: $ends"' in gate
    assert 'if [ "$RUNNER_OS" = Windows ] && [ "$ends" != CRLF ]; then exit 1; fi' in gate
    crlf = _step(job, "On Windows, git writes text files with CRLF, as Git for Windows sets it up")
    assert "git config --global core.autocrlf true" in crlf["run"]
    assert names.index(crlf["name"]) < job["steps"].index(checkout)
    assert 'fact check --root "factmodel/examples/$example"' in gate
    prints = _step(job, "The fingerprint of each accepted run is the one recorded on Linux")["run"]
    assert "fingerprint(root, model, layer)" in prints and 'run["fingerprint"]' in prints
    assert "sys.exit(1 if differ or compared < 2 else 0)" in prints
    ddl = _step(job, "The DDL reader on a UTF-16 file with a byte order mark and CRLF line ends")
    assert 'replace("\\n", "\\r\\n").encode("utf-16-le")' in ddl["run"]
    assert 'write_bytes(b"\\xff\\xfe" + data)' in ddl["run"]
    assert "'engine: mssql'" in ddl["run"]
    assert "(2 objects)' snapshot.txt" in ddl["run"] and "fact check --root model" in ddl["run"]
    # every step runs on the three systems; Windows does not block until a green run (#22)
    assert all("if" not in s for s in job["steps"])
    assert job["defaults"]["run"]["shell"] == "bash"  # -eo pipefail: a piped `fact` that fails


def test_ci_checks_the_wheel_and_the_sdist() -> None:
    (step,) = [s for s in _flow("ci.yml")["jobs"]["static"]["steps"] if "twine" in s.get("run", "")]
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
    # a new push to a pull request cancels the run before it; each merge commit of main keeps its
    # own run, so its group names the commit
    stop = "${{ github.event_name == 'pull_request' }}"
    assert flow["concurrency"]["cancel-in-progress"] == stop
    group = flow["concurrency"]["group"]
    assert "github.event_name == 'push' && github.sha || github.ref" in group
    assert group.startswith("ci-${{ github.event_name }}-")


def test_a_pull_request_runs_the_locked_suite_with_postgresql_and_the_gates() -> None:
    jobs = _flow("ci.yml")["jobs"]
    static, job = jobs["static"], jobs["tests"]
    for each in (static, job):
        assert each["if"] == "github.event_name == 'push' || github.event_name == 'pull_request'"
        assert _step(each, "Install")["run"] == "uv sync --locked"
    assert "postgres" in job["services"] and "FACT_PG_DSN" in job["env"]
    tests = _step(job, "Tests")
    assert tests["run"] == "uv run pytest -q -n auto -rs"
    # the grids are the night's
    assert "FACT_NAME_GRID" not in str(job) and "FACT_ALL_CODES" not in str(job)
    runs = _runs(static)
    for example in ("chinook", "qcew", "tpch"):
        assert f"uv run fact check --root examples/{example}" in runs
    assert "mkdocs build --strict" in runs


def test_the_heavy_runs_are_the_nights() -> None:
    jobs = _flow("ci.yml")["jobs"]
    night = "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
    heavy, fresh = jobs["heavy"], jobs["fresh"]
    assert heavy["if"] == night and fresh["if"] == night
    grids = _step(heavy, "Tests with the grids")
    assert grids["run"] == "uv run pytest -q -n auto -rs"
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
