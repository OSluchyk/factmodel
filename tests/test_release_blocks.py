"""The two blocks the owner runs (``scripts/release/``): the merge block takes a change to main, the
release block tags the head of main and publishes it without running the suite again."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BLOCKS = ROOT / "scripts" / "release"

needs_bash_and_git = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("git") is None, reason="needs bash and git"
)


def _text(name: str) -> str:
    return (BLOCKS / name).read_text(encoding="utf-8")


@needs_bash_and_git
@pytest.mark.parametrize("name", ["merge.sh", "release.sh", "notes.sh"])
def test_a_block_is_valid_bash(name: str) -> None:
    done = subprocess.run(["bash", "-n", str(BLOCKS / name)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_the_merge_block_runs_one_suite_and_merges_the_commit_ci_checked() -> None:
    text = _text("merge.sh")
    assert text.count("pytest") == 1
    assert 'FACT_PG_DSN="$PG_DSN" uv run pytest -q -n auto' in text
    assert "uv sync --locked" in text and "docker compose up -d --wait" in text
    for example in ("chinook", "qcew", "tpch"):
        assert f"fact check --root examples/{example}" in text
    assert 'gh pr checks "$PR" --watch' in text
    assert 'gh pr merge "$PR" --merge --match-head-commit "$HEAD_SHA"' in text
    # no version, no tag, no upload
    for word in ("git tag", "gh release", "uv version", "publish"):
        assert word not in text, word
    # every step prints its name
    assert text.count('step "') >= 8


def test_the_release_block_does_not_run_the_suite() -> None:
    text = _text("release.sh")
    assert "pytest" not in text
    assert 'gh run list --workflow ci.yml --branch main --event push --commit "$SHA"' in text
    assert 'test "$CONCLUSION" = "success"' in text
    assert "twine check --strict" in text
    assert "--verify-tag" in text and "publish.yml" in text
    assert 'uvx --refresh --from "factmodel==$VERSION" fact demo' in text


# --- the release block on a repository of its own, with gh and uv stood in for -----------------

FAKE_GH = """#!/usr/bin/env bash
echo "gh $*" >> "$CALLS"
case "$1 $2 $*" in
  "run list "*--commit*) echo "123 completed" ;;
  "run list "*) echo "456 0123abc $NIGHT" ;;
  "run view "*) echo "$CONCLUSION" ;;
esac
"""

FAKE_UV = """#!/usr/bin/env bash
echo "uv $*" >> "$CALLS"
case "$1" in
  version) echo "${UV_VERSION:-0.0.1}" ;;
  # the gates fail, so a run that reaches them stops there
  run) [ "$2" = fact ] && exit 1 ;;
esac
"""


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def _release(
    tmp_path: Path,
    conclusion: str,
    night: str = "success",
    version: str = "0.0.1",
    changelog: str = "# Changelog\n\n## 9.9.9 - 2026-01-01\n",
    entries: tuple[str, ...] = (),
) -> tuple[subprocess.CompletedProcess[str], str]:
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(tmp_path, "clone", "-q", str(origin), str(work))
    (work / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    for name in entries:
        (work / "changelog.d").mkdir(exist_ok=True)
        (work / "changelog.d" / name).write_text("- **A change.** Why.\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "one")
    _git(work, "push", "-q", "origin", "HEAD:main")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("gh", FAKE_GH), ("uv", FAKE_UV)):
        (bin_dir / name).write_text(text, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    calls = tmp_path / "calls.txt"
    calls.touch()
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "VERSION": "9.9.9",
        "CONCLUSION": conclusion,
        "NIGHT": night,
        "UV_VERSION": version,
        "CALLS": str(calls),
    }
    done = subprocess.run(
        ["bash", str(BLOCKS / "release.sh")], cwd=work, env=env, capture_output=True, text=True
    )
    return done, calls.read_text(encoding="utf-8")


@needs_bash_and_git
def test_the_release_block_stops_when_ci_of_the_commit_failed(tmp_path: Path) -> None:
    done, calls = _release(tmp_path, "failure")
    assert done.returncode != 0
    assert "ci run 123 of" in done.stderr and ": failure" in done.stderr
    # it stopped before the version, the gates, the tag and the release
    assert "uv " not in calls and "gh release" not in calls


@needs_bash_and_git
def test_the_release_block_goes_on_when_ci_of_the_commit_passed(tmp_path: Path) -> None:
    done, calls = _release(tmp_path, "success")
    assert "ci run 123: success" in done.stdout
    assert "it ran on an older commit of main" in done.stdout
    # the next stop is the version: the stand-in uv says 0.0.1, not 9.9.9
    assert "pyproject.toml says 0.0.1" in done.stderr
    assert "uv version --short" in calls and "gh release" not in calls


@needs_bash_and_git
def test_the_release_block_stops_when_the_last_night_run_failed(tmp_path: Path) -> None:
    done, calls = _release(tmp_path, "success", night="failure")
    assert "the last night run failed" in done.stderr
    assert "uv " not in calls


@needs_bash_and_git
def test_the_release_block_stops_on_entries_left_under_unreleased(tmp_path: Path) -> None:
    changelog = "# Changelog\n\n## Unreleased\n\n- a change\n\n## 9.9.9 - 2026-01-01\n"
    done, calls = _release(tmp_path, "success", version="9.9.9", changelog=changelog)
    assert "CHANGELOG.md still has '## Unreleased'" in done.stderr
    # it stopped before the gates, the tag and the release
    assert "fact check" not in calls and "gh release" not in calls


@needs_bash_and_git
def test_the_release_block_stops_on_entries_left_in_their_files(tmp_path: Path) -> None:
    done, calls = _release(
        tmp_path, "success", version="9.9.9", entries=("README.md", "one.md", "two.md")
    )
    assert "changelog.d/one.md" in done.stderr and "changelog.d/two.md" in done.stderr
    assert "README.md" not in done.stderr
    assert "fact check" not in calls and "gh release" not in calls


@needs_bash_and_git
def test_the_release_block_reaches_the_gates_when_the_version_is_ready(tmp_path: Path) -> None:
    done, calls = _release(tmp_path, "success", version="9.9.9", entries=("README.md",))
    assert "factmodel 9.9.9" in done.stdout
    # the stand-in gate fails, so the block stops at the first gate, before tag and release
    assert done.returncode != 0
    assert calls.splitlines()[-1] == "uv run fact check --root examples/chinook"
    assert "gh release" not in calls


def _notes(tmp_path: Path, changelog: str, limit: str) -> subprocess.CompletedProcess[str]:
    file = tmp_path / "CHANGELOG.md"
    file.write_text(changelog, encoding="utf-8")
    return subprocess.run(
        ["bash", str(BLOCKS / "notes.sh"), "9.9.9", str(file)],
        env={**os.environ, "LIMIT": limit, "REPOSITORY": "https://example.org/r"},
        capture_output=True,
        text=True,
    )


NOTES_CHANGELOG = (
    "# Changelog\n\n## 9.9.9 - 2026-01-01\n\nWhat to do first.\n\n"
    "- **One thing (`a ** b`, #1).** Its text.\n\n  **What changes**\n\n  - Nothing.\n"
    "- **Another** (#2). Its text.\n\n## 9.9.8 - 2025-12-31\n\n- **Older.** Text.\n"
)


@needs_bash_and_git
def test_the_notes_of_a_release_are_the_section_of_its_version(tmp_path: Path) -> None:
    done = _notes(tmp_path, NOTES_CHANGELOG, "120000")
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("\nWhat to do first.\n")
    assert "Its text." in done.stdout and "**What changes**" in done.stdout
    assert "9.9.9 - " not in done.stdout and "Older" not in done.stdout


@needs_bash_and_git
def test_a_section_longer_than_github_takes_is_written_short(tmp_path: Path) -> None:
    done = _notes(tmp_path, NOTES_CHANGELOG, "40")
    assert done.returncode == 0, done.stderr
    # the text before the first entry, then the title of each entry and the link to the file
    assert done.stdout.startswith("\nWhat to do first.\n\n### Changes\n\n")
    assert "- One thing (`a ** b`, #1).\n" in done.stdout
    assert "- Another\n" in done.stdout
    assert "Its text." not in done.stdout and "Older" not in done.stdout
    assert "(https://example.org/r/blob/v9.9.9/CHANGELOG.md)" in done.stdout


@needs_bash_and_git
def test_the_notes_stop_when_the_version_has_no_section(tmp_path: Path) -> None:
    done = _notes(tmp_path, "# Changelog\n\n## 1.0.0 - 2026-01-01\n\n- **One.** Text.\n", "10")
    assert done.returncode == 1
    assert "has no section '## 9.9.9 - <date>'" in done.stderr and done.stdout == ""


def test_the_release_block_takes_its_notes_from_the_notes_script() -> None:
    text = _text("release.sh")
    notes = text.index('bash scripts/release/notes.sh "$VERSION" CHANGELOG.md')
    # the notes are made before the tag is pushed: a section they cannot be made from leaves no tag
    assert notes < text.index('git push origin "$TAG"') < text.index("gh release create")


@needs_bash_and_git
def test_the_merge_block_checks_again_after_an_edit_to_a_new_file(tmp_path: Path) -> None:
    """The state it compares holds the content of an untracked file, not only its name."""
    text = _text("merge.sh")
    block = text[text.index('state="$(') : text.index('if [ "$(cat "$WORK/checked"')]

    def run(*command: str) -> str:
        done = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=True)
        return done.stdout

    run("git", "init", "-q")
    who = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    run("git", *who, "commit", "-q", "--allow-empty", "-m", "start")
    states = []
    for content in ("one\n", "two\n", "one\n"):
        (tmp_path / "new file.txt").write_text(content, encoding="utf-8")
        states.append(run("bash", "-c", f'set -euo pipefail\n{block}\necho "$state"'))
    assert states[0] != states[1] and states[0] == states[2]
