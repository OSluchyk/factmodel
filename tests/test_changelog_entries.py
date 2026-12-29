"""The changelog entries: one file per change, gathered into a section when a release is made."""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/release/changelog.py"
_spec = importlib.util.spec_from_file_location("release_changelog", SCRIPT)
assert _spec and _spec.loader
changelog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(changelog)

HEAD = "# Changelog\n\nNewest first.\n"
OLD = "## 1.0.0 - 2026-01-01\n\n- **Old.** Text.\n"


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], cwd=root, capture_output=True, text=True
    )


def _repo(root: Path, text: str, **files: str) -> Path:
    (root / "CHANGELOG.md").write_text(text, encoding="utf-8")
    (root / "changelog.d").mkdir()
    (root / "changelog.d/README.md").write_text("# How\n", encoding="utf-8")
    for name, entry in files.items():
        (root / f"changelog.d/{name}.md").write_text(entry, encoding="utf-8")
    return root


def test_every_entry_of_the_repository_can_be_gathered() -> None:
    files = changelog.entries(ROOT / "changelog.d")
    wrong = {f.name: changelog.problem(f.read_text(encoding="utf-8")) for f in files}
    assert {name: why for name, why in wrong.items() if why} == {}


def test_files_and_unreleased_entries_become_one_section(tmp_path: Path) -> None:
    text = f"{HEAD}\n## Unreleased\n\n- **Before.** Text.\n\n{OLD}"
    root = _repo(tmp_path, text, b="- **B.** Text.\n\n  More.\n", a="- **A.** Text.")
    done = _run(root, "1.1.0", "2026-02-03")
    assert done.returncode == 0, done.stderr
    assert (root / "CHANGELOG.md").read_text(encoding="utf-8") == (
        f"{HEAD}\n## 1.1.0 - 2026-02-03\n\n- **A.** Text.\n\n- **B.** Text.\n\n  More.\n\n"
        f"- **Before.** Text.\n\n{OLD}"
    )
    assert [p.name for p in (root / "changelog.d").iterdir()] == ["README.md"]


@pytest.mark.parametrize("text", [f"{HEAD}\n{OLD}", HEAD])
def test_a_changelog_without_unreleased_entries(tmp_path: Path, text: str) -> None:
    root = _repo(tmp_path, text, a="- **A.** Text.\n")
    assert _run(root, "1.1.0", "2026-02-03").returncode == 0
    rest = text[len(HEAD) :]
    assert (root / "CHANGELOG.md").read_text(encoding="utf-8") == (
        f"{HEAD}\n## 1.1.0 - 2026-02-03\n\n- **A.** Text.\n{rest}"
    )


@pytest.mark.parametrize(
    ("entry", "args", "reason"),
    [
        ("A sentence.\n", ("1.1.0", "2026-02-03"), "bad.md does not start with"),
        ("- **A.** Text.\n\n## 0.9\n", ("1.1.0", "2026-02-03"), "bad.md has a heading"),
        ("- **A.** Text.\n", ("1.0.0", "2026-02-03"), "already has a section of 1.0.0"),
        ("- **A.** Text.\n", ("1.1.0", "today"), "usage:"),
    ],
)
def test_it_stops_and_writes_nothing(
    tmp_path: Path, entry: str, args: tuple[str, str], reason: str
) -> None:
    root = _repo(tmp_path, f"{HEAD}\n{OLD}", bad=entry)
    done = _run(root, *args)
    assert done.returncode == 1 and reason in done.stderr
    assert (root / "CHANGELOG.md").read_text(encoding="utf-8") == f"{HEAD}\n{OLD}"
    assert (root / "changelog.d/bad.md").read_text(encoding="utf-8") == entry


def test_it_stops_when_there_is_no_entry(tmp_path: Path) -> None:
    done = _run(_repo(tmp_path, f"{HEAD}\n{OLD}"), "1.1.0", "2026-02-03")
    assert done.returncode == 1 and "no entry" in done.stderr
