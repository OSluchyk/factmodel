"""Text read from a source is quoted, never followed (#14): invariant 12 of the ``AGENTS.md``
that ``fact init`` writes, the same line in five skills, and ``fact migrate`` naming a model's
agent file that lacks it. The gate does not scan text for instructions; these tests hold the
rule in the files an agent reads, so an edit cannot drop it."""

import re
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.migrate import SOURCE_TEXT_FILES, SOURCE_TEXT_RULE, report

ROOT = Path(__file__).resolve().parents[1]
runner = CliRunner()

# The framework's copies of the files ``fact init`` writes with the rule.
SHIPPED = {
    "AGENTS.md": ROOT / "agent" / "AGENTS.md",
    ".claude/skills/model-lookup/SKILL.md": ROOT / "agent/skills/model-lookup/SKILL.md",
    ".claude/skills/evidence-gather/SKILL.md": ROOT / "agent/skills/evidence-gather/SKILL.md",
    ".claude/skills/entity-scaffold/SKILL.md": ROOT / "agent/skills/entity-scaffold/SKILL.md",
    ".claude/skills/layer-build/SKILL.md": ROOT / "agent/skills/layer-build/SKILL.md",
    ".claude/skills/drift-review/SKILL.md": ROOT / "agent/skills/drift-review/SKILL.md",
}


def _invariants(text: str) -> list[int]:
    return [int(n) for n in re.findall(r"^(\d+)\. \*\*", text, flags=re.MULTILINE)]


def test_the_files_migrate_reads_are_the_shipped_ones() -> None:
    assert tuple(SHIPPED) == SOURCE_TEXT_FILES


@pytest.mark.parametrize("name", list(SHIPPED))
def test_the_shipped_file_holds_the_rule(name: str) -> None:
    assert SOURCE_TEXT_RULE in SHIPPED[name].read_text(encoding="utf-8")


def test_the_rule_is_invariant_12_of_twelve() -> None:
    text = SHIPPED["AGENTS.md"].read_text(encoding="utf-8")
    assert _invariants(text) == list(range(1, 13))
    assert f"12. **{SOURCE_TEXT_RULE}**" in text


def test_init_writes_twelve_invariants_and_the_rule(tmp_path: Path) -> None:
    root = tmp_path / "model"
    result = runner.invoke(app, ["init", str(root), "--profile", "retail"])
    assert result.exit_code == 0, result.output
    assert _invariants((root / "AGENTS.md").read_text(encoding="utf-8")) == list(range(1, 13))
    for name in SOURCE_TEXT_FILES:
        assert SOURCE_TEXT_RULE in (root / name).read_text(encoding="utf-8"), name
    assert report(root).without_source_rule == ()


def test_migrate_names_each_agent_file_without_the_rule(tmp_path: Path) -> None:
    root = tmp_path / "model"
    shutil.copytree(ROOT / "examples" / "qcew", root)
    assert report(root).without_source_rule == ()
    for name in (
        "AGENTS.md",
        ".claude/skills/evidence-gather/SKILL.md",
        ".claude/skills/drift-review/SKILL.md",
    ):
        path = root / name
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        path.write_text("".join(x for x in lines if SOURCE_TEXT_RULE not in x), encoding="utf-8")
    result = runner.invoke(app, ["migrate", "--root", str(root)])
    assert result.exit_code == 0, result.output
    named = [x for x in result.output.splitlines() if x.startswith("add the agent rule")]
    assert named == [
        f'add the agent rule (invariant 12): {name} does not hold the line "{SOURCE_TEXT_RULE}"; '
        "copy it from the file fact init writes"
        for name in (
            "AGENTS.md",
            ".claude/skills/evidence-gather/SKILL.md",
            ".claude/skills/drift-review/SKILL.md",
        )
    ]


def test_migrate_names_no_agent_file_the_model_does_not_have(tmp_path: Path) -> None:
    root = tmp_path / "model"
    shutil.copytree(ROOT / "examples" / "qcew", root)
    (root / "AGENTS.md").unlink()
    shutil.rmtree(root / ".claude")
    assert report(root).without_source_rule == ()
