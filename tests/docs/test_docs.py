"""The documentation: the site builds strictly, the references cover the CLI and the schemas,
the quickstart's commands produce what it promises, and the tutorial does the same on the
installed wheel alone."""

import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.docs.blocks import run
from tests.install.wheel import Installed, needs_uv

ROOT = Path(__file__).resolve().parents[2]


def _hooks():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(
        "site_hooks", ROOT / "docs" / "_site" / "hooks.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_reference_covers_every_command_with_an_example() -> None:
    text = _hooks().cli_reference()
    assert text.count("## fact ") == len(_hooks().EXAMPLES)
    assert text.count("```bash") == len(_hooks().EXAMPLES)


def test_schema_reference_has_a_page_per_file_kind() -> None:
    pages = _hooks().schema_pages()
    kinds = {p.name.removesuffix(".schema.json") for p in (ROOT / "schemas").glob("*.schema.json")}
    assert {f"reference/schemas/{k}.md" for k in kinds} | {"reference/schemas/index.md"} == set(
        pages
    )


@pytest.mark.skipif(shutil.which("mkdocs") is None, reason="mkdocs not installed")
# writes docs/_site/pages, as test_readme.py does: one worker of pytest-xdist runs both
@pytest.mark.xdist_group("site_pages")
def test_site_builds_strictly(tmp_path: Path) -> None:
    env = {**os.environ, "NO_MKDOCS_2_WARNING": "1"}
    done = subprocess.run(
        ["mkdocs", "build", "--strict", "--site-dir", str(tmp_path / "site")],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    assert (tmp_path / "site" / "reference" / "cli" / "index.html").is_file()
    decisions = (tmp_path / "site" / "decisions" / "index.html").read_text(encoding="utf-8")
    assert "D-021" in decisions and "Equivalence threshold" in decisions
    assert "withdrawn before the first release" in decisions
    standards = (tmp_path / "site" / "spec" / "STANDARDS" / "index.html").read_text("utf-8")
    assert "apache-ossie" in standards and "json-schema" in standards
    assert 'href="D-021/"' in decisions  # the index links the records, pages of their own
    assert 'id="d-021-equivalence-threshold"' not in decisions
    record = (tmp_path / "site" / "decisions" / "D-021" / "index.html").read_text(encoding="utf-8")
    assert 'id="d-021-equivalence-threshold"' in record


def _command_lines(text: str) -> list[str]:
    return [
        line
        for block in text.split("```bash")[1:]
        for line in block.split("```")[0].splitlines()
        if line.strip()
    ]


PROPOSAL_LINE = re.compile(
    r"^(?P<counts>\d+ tables, \d+ (?:key|join) candidates, \d+ queries), [\d.]+ s: "
    r"(?P<wrote>wrote drafts/\S+)$",
    re.MULTILINE,
)


def _proposal_counts(text: str) -> dict[str, str]:
    """The counts each propose line promises, keyed by the file it writes, seconds dropped."""
    return {m["wrote"]: m["counts"] for m in PROPOSAL_LINE.finditer(text)}


def _tpch_extension_installs() -> bool:
    try:
        import duckdb

        duckdb.connect().execute("INSTALL tpch; LOAD tpch;")
    except Exception:  # no duckdb, or no route to the extension repository
        return False
    return True


@pytest.mark.skipif(shutil.which("sqlite3") is None, reason="sqlite3 CLI not installed")
def test_sqlite_quickstart_commands_give_what_they_promise(tmp_path: Path) -> None:
    text = (ROOT / "docs" / "quickstart-sqlite.md").read_text(encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("FACT_")}
    outputs = run(text, tmp_path, env)
    assert "gate: pass" in outputs[0]
    assert len(_command_lines(text)) == 10


@pytest.mark.skipif(not _tpch_extension_installs(), reason="DuckDB tpch extension unavailable")
def test_quickstart_commands_give_what_they_promise(tmp_path: Path) -> None:
    text = (ROOT / "docs" / "quickstart.md").read_text(encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("FACT_")}
    outputs = run(text, tmp_path, env)
    joined = "\n".join(outputs)
    assert "gate: pass" in joined
    # the Output blocks carry the counts measured at scale factor 0.1; a run must repeat them
    promised = _proposal_counts(text)
    assert set(promised) == {"wrote drafts/tpch-db/keys.yaml", "wrote drafts/tpch-db/joins.yaml"}
    assert _proposal_counts(joined) == promised
    # nine steps: init, build, register (two lines), snapshot, keys, joins, draft (two lines),
    # project, check
    assert len(_command_lines(text)) == 11
    assert text.count("**") // 2 == 9
    assert (tmp_path / "tpch" / "drafts" / "tpch-db" / "joins.yaml").is_file()
    assert not (tmp_path / "tpch" / "physical" / "entities" / "keys.yaml").exists()
    print(joined)  # the real outputs, for the Output blocks of the page (pytest -s)


@needs_uv
@pytest.mark.skipif(
    shutil.which("sqlite3") is None or shutil.which("perl") is None,
    reason="sqlite3 or perl not installed",
)
def test_tutorial_runs_on_the_installed_package(installed: Installed, tmp_path: Path) -> None:
    text = (ROOT / "docs" / "tutorial" / "chinook.md").read_text(encoding="utf-8")
    found = shutil.which("fact", path=installed.env["PATH"])
    assert found is not None and found.startswith(str(installed.venv))  # the wheel, not the tree
    outputs = run(text, tmp_path, installed.env)
    joined = "\n".join(outputs)
    assert "gate: fail" in outputs[2] and "residue: 0" in outputs[3]
    assert outputs[2].count("[residue] (fix: ") == 4  # each issue line prints its code
    assert "share 1.000, threshold 0.9: proven" in joined
    assert joined.count("gate: pass") >= 5
    assert (tmp_path / "chinook-export" / "ossie" / "purchases.ossie.yaml").is_file()
    assert (tmp_path / "chinook-release" / "VERSION").is_file()
    print("\n".join(line for out in outputs for line in out.splitlines() if "PASS" not in line))
