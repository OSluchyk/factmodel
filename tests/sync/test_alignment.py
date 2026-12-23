"""fact sync --against: two sources that describe the same objects, compared by snapshot."""

import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel import vocabulary
from factmodel.cli import app
from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import load
from factmodel.model.loader import inspect_model
from factmodel.model.types import Snapshot
from factmodel.sync import alignment
from tests.equivalence import test_harness as toy
from tests.gate.test_layers import _edit
from tests.model.helpers import dump

runner = CliRunner()
DAY = "2026-11-01"
LAYER = "semantic/employment/layer.yaml"
REPORT = "generated/alignment/ddl--stats-db.md"
TABLE = "generated/alignment/ddl--stats-db.tsv"

# what the repository declares: `planned` is not deployed, `year` is required here only
DECLARED = """
CREATE TABLE employment (area_code TEXT, industry_code TEXT, year INTEGER NOT NULL,
  employment INTEGER, prior_year INTEGER, planned INTEGER);
CREATE TABLE areas (area_code TEXT, area_title TEXT);
CREATE TABLE industries (industry_code TEXT, industry_title TEXT, parent_code TEXT);
"""
# what a loader added to the deployed side, and two tables nobody declared
DEPLOYED = """
ALTER TABLE employment ADD COLUMN loaded_at TEXT;
CREATE TABLE areas_backup_2024 (area_code TEXT);
CREATE TABLE tmp_load (x INTEGER);
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


def _declare(tmp_path: Path, root: Path, source_id: str, ddl: str, dialect: str = "sqlite") -> None:
    """A git source whose repository holds one DDL file, committed."""
    repo = tmp_path / f"schema-{source_id}"
    new = not repo.is_dir()
    (repo / "ddl").mkdir(parents=True, exist_ok=True)
    (repo / "ddl" / "schema.sql").write_text(ddl, encoding="utf-8")
    if new:
        _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "schema")
    doc = {
        "kind": "source",
        "id": source_id,
        "title": f"Schema repository {source_id}",
        "source_kind": "git",
        "access_mode": "agent_read",
        "adapter": "git",
        "engine": dialect,
        "location": f"../schema-{source_id}",
        "include": ["ddl/schema.sql"],
    }
    (root / "sources" / f"{source_id}.yaml").write_text(dump(doc), encoding="utf-8")


def _snapshot(root: Path, source_id: str, day: str = DAY, url: str | None = None) -> None:
    env = {"FACT_TEST_STATS_DSN": url} if url else None
    args = ["snapshot", "--root", str(root), "--source", source_id, "--date", day]
    result = runner.invoke(app, args, env=env)
    assert result.exit_code == 0, result.output


def _sync(root: Path, *more: str, a: str = "ddl", b: str = "stats-db") -> Any:
    return runner.invoke(app, ["sync", "--root", str(root), "--source", a, "--against", b, *more])


@pytest.fixture()
def model(tmp_path: Path) -> tuple[Path, str]:
    """The toy model on SQLite, a repository that declares its schema, and a deployed side
    with one extra column, one missing column and two undeclared tables."""
    root, url = toy._model(tmp_path)
    _declare(tmp_path, root, "ddl", DECLARED)
    with sqlite3.connect(tmp_path / "stats.db") as conn:
        conn.executescript(DEPLOYED)
    _snapshot(root, "ddl")
    _snapshot(root, "stats-db", url=url)
    return root, url


def _rows(root: Path, name: str = TABLE) -> list[tuple[str, ...]]:
    lines = (root / name).read_text(encoding="utf-8").splitlines()
    assert tuple(lines[0].split("\t")) == alignment.COLUMNS
    return [tuple(line.split("\t")) for line in lines[1:]]


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _findings(root: Path) -> list[Any]:
    return sorted(inspect_model(root).model.findings.values(), key=lambda f: f.id)


def test_declared_against_deployed_lists_each_difference_once(model: tuple[Path, str]) -> None:
    root, _ = model
    result = _sync(root)
    assert result.exit_code == 0, result.output
    assert [row[:6] for row in _rows(root)] == [
        ("areas_backup_2024", "-", "only_in_b", "absent", "present", "-"),
        ("employment", "loaded_at", "only_in_b", "absent", "present", "employment"),
        ("employment", "planned", "only_in_a", "present", "absent", "employment"),
        ("employment", "year", "nullability_differs", "required", "nullable", "employment"),
        ("tmp_load", "-", "only_in_b", "absent", "present", "-"),
    ]
    text = (root / REPORT).read_text(encoding="utf-8")
    # the two directions are apart, each with its own counts
    assert "## In `stats-db` and not in `ddl`\n\nObjects: 2. Fields: 1." in text
    assert "## In `ddl` and not in `stats-db`\n\nObjects: 0. Fields: 1." in text
    assert (
        "- Entity `employment` follows `stats-db`; `ddl` differs: 3 not recorded as meant." in text
    )
    # the list of objects no entity models says what was read, and holds names only
    assert "Read: `../schema-ddl` for `ddl` and `stats` for `stats-db`." in text
    assert "| `stats-db` | unmatched | 2 | areas_backup_2024, tmp_load |" in text


def test_a_second_run_changes_no_byte_and_opens_no_finding(model: tuple[Path, str]) -> None:
    root, _ = model
    _edit(root, "status: draft", "status: reviewed", LAYER)
    first = _sync(root)
    assert "generated/alignment/ddl--stats-db.md" in first.output
    assert [f.id for f in _findings(root)] == ["F-0001"]
    before = _tree(root)
    second = _sync(root)
    assert second.exit_code == 0 and "0 files written" in second.output
    assert _tree(root) == before


def test_a_finding_opens_for_a_field_a_reviewed_layer_reads(model: tuple[Path, str]) -> None:
    root, _ = model
    assert _sync(root).exit_code == 0
    assert _findings(root) == []  # the layer is a draft
    _edit(root, "status: draft", "status: reviewed", LAYER)
    assert _sync(root).exit_code == 0  # --fail-on none opens the finding and does not fail
    (finding,) = [f for f in _findings(root) if f.extensions]
    assert finding.status == "open" and finding.about == ["employment"]
    key = "ddl|stats-db|employment|year|nullability_differs|required|nullable"
    assert finding.extensions == {"alignment_key": key}
    (row,) = [r for r in _rows(root) if r[1] == "year"]
    assert row[6:9] == ("employment", "yes", finding.id)
    # the model still loads with the finding in it
    assert not inspect_model(root).issues


def test_fail_on(model: tuple[Path, str]) -> None:
    root, _ = model
    # a draft layer does not count: only `any` fails
    assert _sync(root, "--fail-on", "none").exit_code == 0
    assert _sync(root, "--fail-on", "used").exit_code == 0
    assert _sync(root, "--fail-on", "any").exit_code == 1
    _edit(root, "status: draft", "status: reviewed", LAYER)
    assert _sync(root, "--fail-on", "none").exit_code == 0
    used = _sync(root, "--fail-on", "used")
    assert used.exit_code == 1
    assert "--fail-on used: 1 difference not recorded as meant" in used.output
    assert "ddl|stats-db|employment|year|nullability_differs|required|nullable" in used.output
    assert _sync(root, "--fail-on", "any").exit_code == 1


def test_fail_on_used_passes_when_only_other_fields_differ(model: tuple[Path, str]) -> None:
    root, _ = model
    _edit(root, "status: draft", "status: reviewed", LAYER)
    _declare(root.parent, root, "ddl", DECLARED.replace("year INTEGER NOT NULL", "year INTEGER"))
    _snapshot(root, "ddl", "2026-11-02")
    assert _sync(root, "--fail-on", "used").exit_code == 0
    assert _sync(root, "--fail-on", "any").exit_code == 1


def _mean(root: Path, finding_id: str) -> None:
    """Answer a finding as meant: a decision that says why, and status wont_fix."""
    decision = {
        "kind": "decision",
        "id": "D-0001",
        "title": "The loader may relax a required column",
        "status": "accepted",
        "date": "2026-11-02",
        "context": "The declaration says year is required; the loader creates it nullable.",
        "decision": "The difference stays. Readers treat year as nullable.",
    }
    path = root / "registers" / "decisions" / "D-0001.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump(decision), encoding="utf-8")
    path = root / "registers" / "findings" / f"{finding_id}.yaml"
    doc = dict(load(path).data)
    doc.update({"status": "wont_fix", "decision": "D-0001", "closed_on": "2026-11-02"})
    path.write_text(dump(doc), encoding="utf-8")
    assert not inspect_model(root).issues


def test_a_difference_recorded_as_meant_does_not_fail_until_it_changes(
    model: tuple[Path, str],
) -> None:
    root, _ = model
    _edit(root, "status: draft", "status: reviewed", LAYER)
    assert _sync(root, "--fail-on", "used").exit_code == 1
    (finding,) = [f for f in _findings(root) if f.extensions]
    _mean(root, finding.id)
    assert _sync(root, "--fail-on", "used").exit_code == 0
    text = (root / REPORT).read_text(encoding="utf-8")
    meant = text[text.index("## Recorded as meant") :]
    assert "| employment | year | nullability_differs | required | nullable |" in meant
    assert "| D-0001 |" in meant
    assert "1 recorded as meant, 0 not" in text
    (row,) = [r for r in _rows(root) if r[1] == "year"]
    assert row[8:10] == (finding.id, "D-0001")
    # `any` still fails on the differences nobody answered
    assert _sync(root, "--fail-on", "any").exit_code == 1

    # one side changes: the field is now text in the declaration, so the key is another one
    _declare(
        root.parent, root, "ddl", DECLARED.replace("year INTEGER NOT NULL", "year TEXT NOT NULL")
    )
    _snapshot(root, "ddl", "2026-11-02")
    again = _sync(root, "--fail-on", "used")
    assert again.exit_code == 1
    assert "ddl|stats-db|employment|year|type_class_differs|text|integer" in again.output
    # the nullability did not change, so its record still stands
    assert "nullability_differs" not in again.output.split("--fail-on used")[1]

    # the declaration follows the deployed side: the answered difference is gone
    _declare(root.parent, root, "ddl", DECLARED.replace("year INTEGER NOT NULL", "year INTEGER"))
    _snapshot(root, "ddl", "2026-11-03")
    assert _sync(root, "--fail-on", "used").exit_code == 0
    text = (root / REPORT).read_text(encoding="utf-8")
    stale = text[text.index("## Findings that answer a difference that no longer exists") :]
    assert f"- {finding.id} (wont_fix)" in stale


def test_one_environment_against_another(tmp_path: Path) -> None:
    """Two folders that declare one schema and drifted; an array of text against text."""
    root, _ = toy._model(tmp_path)
    dev = (
        "CREATE TABLE employment (area_code TEXT, tags TEXT[], year INT, added_in_dev INT);"
        "CREATE TABLE areas (area_code VARCHAR(8) PRIMARY KEY, area_title TEXT);"
    )
    prod = (
        "CREATE TABLE employment (area_code TEXT, tags TEXT, year INT);"
        "CREATE TABLE areas (area_code CHARACTER VARYING(8), area_title TEXT);"
    )
    _declare(tmp_path, root, "ddl-dev", dev, "postgres")
    _declare(tmp_path, root, "ddl-prod", prod, "postgres")
    _snapshot(root, "ddl-dev")
    _snapshot(root, "ddl-prod")
    result = _sync(root, a="ddl-dev", b="ddl-prod")
    assert result.exit_code == 0, result.output
    # the spelling of a type is no row; the entities follow a third source and are named
    assert [row[:6] for row in _rows(root, "generated/alignment/ddl-dev--ddl-prod.tsv")] == [
        ("areas", "-", "constraint_differs", "primary_key(area_code)", "none", "areas"),
        ("areas", "area_code", "nullability_differs", "required", "nullable", "areas"),
        ("employment", "added_in_dev", "only_in_a", "present", "absent", "employment"),
        ("employment", "tags", "type_class_differs", "array of text", "text", "employment"),
    ]
    before = _tree(root)
    assert "0 files written" in _sync(root, a="ddl-dev", b="ddl-prod").output
    assert _tree(root) == before


def test_objects_no_entity_models_are_grouped_by_the_patterns(model: tuple[Path, str]) -> None:
    root, _ = model
    assert _sync(root).exit_code == 0
    text = (root / REPORT).read_text(encoding="utf-8")
    assert "| `stats-db` | unmatched | 2 | areas_backup_2024, tmp_load |" in text
    config = root / "factmodel.yaml"
    patterns = "unmodelled_objects:\n  'tmp_*': scratch\n  '*_backup_*': backup\n"
    config.write_text(config.read_text(encoding="utf-8") + patterns, encoding="utf-8")
    assert not inspect_model(root).issues
    assert _sync(root).exit_code == 0
    text = (root / REPORT).read_text(encoding="utf-8")
    assert "| `stats-db` | backup | 1 | areas_backup_2024 |" in text
    assert "| `stats-db` | scratch | 1 | tmp_load |" in text
    assert "unmatched objects: 0" in text
    assert [(row[0], row[10]) for row in _rows(root) if row[1] == "-"] == [
        ("areas_backup_2024", "backup"),
        ("tmp_load", "scratch"),
    ]
    # the first pattern that matches wins, and a name no pattern matches is `unmatched`
    first = {"tmp_*": "scratch", "*_backup_*": "backup"}
    assert alignment.group_of("tmp_backup_1", first) == "scratch"
    assert alignment.group_of("orders_old", first) == "unmatched"
    # a group is a slug
    config.write_text(
        config.read_text(encoding="utf-8") + "  'old_*': Not A Slug\n", encoding="utf-8"
    )
    assert {i.stage for i in inspect_model(root).issues} == {"schema"}


def test_a_snapshot_without_a_pin_is_refused(model: tuple[Path, str]) -> None:
    root, _ = model
    path = root / "sources" / "snapshots" / f"stats-db@{DAY}.yaml"
    doc = dict(load(path).data)
    del doc["pin"]
    path.write_text(dump(doc), encoding="utf-8")
    before = _tree(root)
    result = _sync(root, "--fail-on", "any")
    assert result.exit_code == 2
    assert f"stats-db@{DAY}.yaml has no pin" in result.output
    assert _tree(root) == before


def test_what_cannot_run_exits_2(model: tuple[Path, str]) -> None:
    root, _ = model
    assert _sync(root, b="nowhere").exit_code == 2
    assert _sync(root, b="ddl").exit_code == 2
    assert _sync(root, "--fail-on", "some").exit_code == 2
    alone = runner.invoke(app, ["sync", "--root", str(root), "--source", "ddl", "--fail-on", "any"])
    assert alone.exit_code == 2 and "--fail-on applies with --against only" in alone.output
    for name in root.joinpath("sources", "snapshots").glob("ddl@*"):
        name.unlink()
    none = _sync(root)
    assert none.exit_code == 2 and "no snapshot for source 'ddl'" in none.output


def test_status_shows_one_line_per_compared_pair(model: tuple[Path, str]) -> None:
    root, _ = model
    before = runner.invoke(app, ["status", "--root", str(root)]).output
    assert "sources compared" not in before
    _edit(root, "status: draft", "status: reviewed", LAYER)
    assert _sync(root).exit_code == 0
    out = runner.invoke(app, ["status", "--root", str(root)]).output
    assert "sources compared (fact sync --against): 1\n" in out
    assert (
        f"  ddl against stats-db: snapshots of {DAY} and {DAY}; differences on fields a "
        "reviewed layer reads: 0 recorded as meant, 1 not; other differences on modelled "
        "objects: 2; differences on objects no entity models: 2, of them unmatched objects: 2\n"
    ) in out


def test_the_gate_compares_no_two_sources(model: tuple[Path, str]) -> None:
    """The comparison runs only when called: the gate passes on two sources that differ and
    on a report that was edited by hand."""
    root, _ = model
    assert run_gate(root).passed
    assert _sync(root, "--fail-on", "any").exit_code == 1
    assert run_gate(root).passed
    (root / REPORT).write_text("# Alignment\n\nNo difference.\n", encoding="utf-8")
    (root / TABLE).write_text("", encoding="utf-8")
    assert run_gate(root).passed


def test_every_kind_is_in_the_vocabulary(model: tuple[Path, str]) -> None:
    root, _ = model
    kinds = set(vocabulary.load()["alignment_kind"])
    a = Snapshot.model_validate(load(root / "sources" / "snapshots" / f"ddl@{DAY}.yaml").data)
    b = Snapshot.model_validate(load(root / "sources" / "snapshots" / f"stats-db@{DAY}.yaml").data)
    found = alignment.compare(a, b, inspect_model(root).model, "ddl", "stats-db")
    assert {item.kind for item in found} <= kinds
    assert kinds == {
        "only_in_a", "only_in_b", "type_class_differs", "nullability_differs", "constraint_differs"
    }  # fmt: skip


def _two_environments(tmp_path: Path, dev: str, prod: str) -> Path:
    root, _ = toy._model(tmp_path)
    _edit(root, "status: draft", "status: reviewed", LAYER)
    _declare(tmp_path, root, "ddl-dev", dev)
    _declare(tmp_path, root, "ddl-prod", prod)
    _snapshot(root, "ddl-dev")
    _snapshot(root, "ddl-prod")
    return root


def test_entities_that_follow_a_third_source_are_paired(tmp_path: Path) -> None:
    """Two environments of a model whose entities follow the warehouse: the difference is
    about the entity all the same, and a reviewed layer reads the column one side lacks."""
    root = _two_environments(tmp_path, DECLARED.replace("employment INTEGER, ", ""), DECLARED)
    result = _sync(root, "--fail-on", "used", a="ddl-dev", b="ddl-prod")
    assert result.exit_code == 1, result.output
    assert "ddl-dev|ddl-prod|employment|employment|only_in_b|absent|present" in result.output
    (finding,) = _findings(root)
    assert finding.about == ["employment"]
    text = (root / "generated/alignment/ddl-dev--ddl-prod.md").read_text(encoding="utf-8")
    assert (
        "- Entity `employment` follows `stats-db`; `ddl-dev` and `ddl-prod` differ from each "
        "other: 1 not recorded as meant."
    ) in text
    assert "differences on fields a reviewed layer reads: 0 recorded as meant, 1 not" in text


def test_a_schema_in_the_physical_name_is_paired(model: tuple[Path, str]) -> None:
    """``stats.employment`` is the object ``employment`` of a snapshot."""
    root, _ = model
    _edit(root, "status: draft", "status: reviewed", LAYER)
    for name in ("employment", "areas", "industries"):
        _edit(
            root,
            f"physical_name: {name}",
            f"physical_name: stats.{name}",
            f"physical/entities/{name}.yaml",
        )
    result = _sync(root, "--fail-on", "used")
    assert result.exit_code == 1, result.output
    assert [row[5] for row in _rows(root) if row[0] == "employment"] == ["employment"] * 3
    assert [f.about for f in _findings(root)] == [["employment"]]


def test_two_entities_of_one_source_on_one_object_are_refused(model: tuple[Path, str]) -> None:
    root, _ = model
    path = root / "physical" / "entities" / "areas.yaml"
    text = path.read_text(encoding="utf-8")
    other = text.replace("id: areas", "id: areas-old", 1).replace(
        "physical_name: areas", "physical_name: old.areas", 1
    )
    (path.parent / "areas-old.yaml").write_text(other, encoding="utf-8")
    assert runner.invoke(app, ["project", "--root", str(root)]).exit_code == 0
    result = _sync(root)
    assert result.exit_code == 2
    assert "the entities areas, areas-old of one source all name the object 'areas'" in (
        result.output
    )


def test_an_entity_of_a_wins_over_one_of_b(model: tuple[Path, str]) -> None:
    root, _ = model
    path = root / "physical" / "entities" / "employment.yaml"
    text = path.read_text(encoding="utf-8")
    declared = text.replace("id: employment", "id: employment-declared", 1).replace(
        "source: stats-db", "source: ddl", 1
    )
    assert declared != text
    (path.parent / "employment-declared.yaml").write_text(declared, encoding="utf-8")
    assert _sync(root).exit_code in (0, 2)
    found = alignment.compare(*_pair(root), inspect_model(root).model, "ddl", "stats-db")
    assert {i.entity for i in found if i.object == "employment"} == {"employment-declared"}
    back = alignment.compare(*_pair(root)[::-1], inspect_model(root).model, "stats-db", "ddl")
    assert {i.entity for i in back if i.object == "employment"} == {"employment"}


def _pair(root: Path) -> tuple[Snapshot, Snapshot]:
    folder = root / "sources" / "snapshots"
    a = Snapshot.model_validate(load(folder / f"ddl@{DAY}.yaml").data)
    b = Snapshot.model_validate(load(folder / f"stats-db@{DAY}.yaml").data)
    return a, b


def test_a_whole_object_and_a_key_count_as_read(tmp_path: Path) -> None:
    """A table one side lacks is read by the layers that read a field of its entity, and a
    key by the layers that read one of its columns."""
    with_key = DECLARED.replace("year INTEGER NOT NULL,", "year INTEGER NOT NULL UNIQUE,")
    without_areas = "\n".join(x for x in DECLARED.splitlines() if "TABLE areas" not in x)
    root = _two_environments(tmp_path, with_key, without_areas)
    result = _sync(root, "--fail-on", "used", a="ddl-dev", b="ddl-prod")
    assert result.exit_code == 1
    rows = {(r[0], r[2]): r for r in _rows(root, "generated/alignment/ddl-dev--ddl-prod.tsv")}
    assert rows[("areas", "only_in_a")][5:8] == ("areas", "employment", "yes")
    assert rows[("employment", "constraint_differs")][3:8] == (
        "unique(year)", "none", "employment", "employment", "yes",
    )  # fmt: skip
    assert len(_findings(root)) == 2
    # a key on a column no layer reads is not read
    other = DECLARED.replace("prior_year INTEGER,", "prior_year INTEGER UNIQUE,")
    _declare(tmp_path, root, "ddl-dev", other)
    _declare(tmp_path, root, "ddl-prod", DECLARED)
    _snapshot(root, "ddl-dev", "2026-11-02")
    _snapshot(root, "ddl-prod", "2026-11-02")
    assert _sync(root, "--fail-on", "used", a="ddl-dev", b="ddl-prod").exit_code == 0


def test_a_resolved_finding_does_not_record_a_difference_as_meant(
    model: tuple[Path, str],
) -> None:
    root, _ = model
    _edit(root, "status: draft", "status: reviewed", LAYER)
    assert _sync(root, "--fail-on", "used").exit_code == 1
    (finding,) = _findings(root)
    path = root / "registers" / "findings" / f"{finding.id}.yaml"
    doc = dict(load(path).data)
    doc.update(
        {
            "status": "resolved",
            "resolution": "The declaration was corrected.",
            "evidence": ["ev-confirmed"],
            "closed_on": "2026-11-02",
        }
    )
    path.write_text(dump(doc), encoding="utf-8")
    assert not inspect_model(root).issues
    # the difference is still there: it counts, and no second finding opens
    assert _sync(root, "--fail-on", "used").exit_code == 1
    assert len(_findings(root)) == 1
    assert "0 recorded as meant, 1 not" in (root / REPORT).read_text(encoding="utf-8")
    # the difference goes: a resolved finding is not listed as answering nothing
    _declare(root.parent, root, "ddl", DECLARED.replace("year INTEGER NOT NULL", "year INTEGER"))
    _snapshot(root, "ddl", "2026-11-02")
    assert _sync(root, "--fail-on", "used").exit_code == 0
    assert "no longer exists" not in (root / REPORT).read_text(encoding="utf-8")


def test_a_model_that_does_not_load_is_refused(model: tuple[Path, str]) -> None:
    root, _ = model
    _edit(root, "status: draft", "status: reviewed\nnot_a_key: 1", LAYER)
    before = _tree(root)
    result = _sync(root, "--fail-on", "used")
    assert result.exit_code == 2 and "the model does not load" in result.output
    assert _tree(root) == before


def test_what_cannot_be_read_exits_2(model: tuple[Path, str]) -> None:
    root, _ = model
    assert _sync(root, "--fail-on", "").exit_code == 2
    path = root / "sources" / "snapshots" / f"stats-db@{DAY}.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("name: tmp_load", "name: 'tmp|load'"), encoding="utf-8")
    odd = _sync(root)
    assert odd.exit_code == 2 and "'tmp|load'" in odd.output
    path.write_text(text.replace("name: tmp_load", 'name: "tmp\\tload"'), encoding="utf-8")
    assert _sync(root).exit_code == 2
    path.write_text("kind: [snapshot\n", encoding="utf-8")
    broken = _sync(root, "--fail-on", "any")
    assert broken.exit_code == 2 and "does not read" in broken.output
    path.write_text("kind: snapshot\n", encoding="utf-8")
    assert _sync(root).exit_code == 2
    assert not (root / "generated" / "alignment").exists()


def test_a_list_read_without_its_element_class_is_no_difference() -> None:
    """The rule of `drift.same_class`: `array` says a list and not what it holds."""

    def obj(type_class: str, repeated: bool) -> Any:
        field = {"name": "tags", "type": "T", "type_class": type_class, "nullable": True}
        doc = {"name": "t", "object_type": "table", "fields": [{**field, "repeated": repeated}]}
        return Snapshot.model_validate(
            {"kind": "snapshot", "source": "s", "engine": "postgres", "target": "t"}
            | {"taken_on": DAY, "objects": [doc]}
        ).objects[0]

    def differs(a: Any, b: Any) -> list[tuple[str, str]]:
        found: list[tuple[str, str]] = []
        alignment._object("t", a, b, lambda *args: found.append((args[3], args[4])))
        return found

    assert differs(obj("text", True), obj("array", False)) == []
    assert differs(obj("array", False), obj("array", True)) == []
    assert differs(obj("array", True), obj("integer", True)) == [
        ("array of array", "array of integer")
    ]
    assert differs(obj("text", True), obj("integer", True)) == [
        ("array of text", "array of integer")
    ]
    assert differs(obj("text", False), obj("array", False)) == [("text", "array")]


def test_an_object_whose_own_name_holds_a_dot_is_paired(tmp_path: Path) -> None:
    """#93: the object ``geo.areas`` (a quoted name) and ``physical_name: geo.areas``. The
    whole name is tried first; its last part, ``areas``, names no object here."""
    root, url = toy._model(tmp_path)
    declared = DECLARED.replace("areas (area_code TEXT, area_title TEXT)", '"geo.areas" (x TEXT)')
    assert declared != DECLARED
    _declare(tmp_path, root, "ddl", declared)
    with sqlite3.connect(tmp_path / "stats.db") as conn:
        conn.executescript('ALTER TABLE areas RENAME TO "geo.areas"')
    _edit(root, "physical_name: areas", "physical_name: geo.areas", "physical/entities/areas.yaml")
    _edit(root, "status: draft", "status: reviewed", LAYER)
    _snapshot(root, "ddl")
    _snapshot(root, "stats-db", url=url)
    result = _sync(root, "--fail-on", "used")
    rows = [row for row in _rows(root) if row[0] == "geo.areas"]
    assert rows and {row[5] for row in rows} == {"areas"}, result.output
    assert result.exit_code == 1, result.output
    assert ["areas"] in [f.about for f in _findings(root)]


def test_the_last_part_is_tried_when_no_object_has_the_whole_name(tmp_path: Path) -> None:
    """``geo.areas`` beside the objects ``areas`` only: the schema ``geo``, as before."""
    root, url = toy._model(tmp_path)
    _declare(tmp_path, root, "ddl", DECLARED.replace("area_title TEXT", "x TEXT"))
    _edit(root, "physical_name: areas", "physical_name: geo.areas", "physical/entities/areas.yaml")
    _snapshot(root, "ddl")
    _snapshot(root, "stats-db", url=url)
    _sync(root)
    rows = [row for row in _rows(root) if row[0] == "areas"]
    assert rows and {row[5] for row in rows} == {"areas"}
