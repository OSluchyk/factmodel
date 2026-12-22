"""fact sync on a model whose entities name their object with its schema (`stats.areas`).

The hard case `layer-minimal` keeps ``physical_name`` as the specification writes it. A
snapshot names an object without its schema, so plain equality paired nothing: every modelled
object was lost and every object of the snapshot was new.
"""

import shutil
import uuid
from pathlib import Path

from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.io.yaml_strict import load
from tests.adapters.helpers import PG_DSN, needs_pg
from tests.sync.test_alignment import _declare, _rows

CASE = Path(__file__).resolve().parents[1] / "fixtures" / "hard-cases" / "layer-minimal"
runner = CliRunner()
SCHEMA = """
CREATE TABLE stats.areas (area_code TEXT PRIMARY KEY, area_title VARCHAR(8) NOT NULL);
CREATE TABLE stats.industries (industry_code TEXT PRIMARY KEY, industry_title TEXT NOT NULL,
  parent_code TEXT);
CREATE TABLE stats.employment (area_code TEXT NOT NULL, industry_code TEXT NOT NULL,
  year INTEGER NOT NULL, employment INTEGER NOT NULL, prior_year INTEGER, tags TEXT);
"""
# the next day: a field is a list, a field is gone, a table nobody models is new
LATER = (
    SCHEMA.replace("tags TEXT", "tags TEXT[]").replace(" prior_year INTEGER,", "")
    + "CREATE TABLE stats.tmp_load (x INTEGER);"
)


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "model"
    shutil.copytree(CASE, root, ignore=shutil.ignore_patterns("expected"))
    return root


def _run(root: Path, *args: str, url: str | None = None) -> str:
    env = {"FACT_TEST_STATS_DSN": url} if url else None
    result = runner.invoke(app, [args[0], "--root", str(root), *args[1:]], env=env)
    assert result.exit_code == 0, result.output
    return result.output


def _written(root: Path) -> tuple[list[str], list[str]]:
    drafts = sorted(p.name for p in (root / "drafts").rglob("*.yaml"))
    findings = sorted(
        load(p).data["extensions"]["sync_key"] for p in (root / "registers").rglob("F-*.yaml")
    )
    return drafts, findings


def _drift(root: Path) -> list[tuple[str, ...]]:
    lines = (root / "generated" / "drift-stats-db.md").read_text(encoding="utf-8").splitlines()
    rows = [tuple(c.strip() for c in line.strip("|").split("|")) for line in lines if "|" in line]
    return rows[2:]


def _check_first(root: Path, output: str) -> None:
    assert output.startswith("no_effect 3; 1 file written"), output
    assert _written(root) == ([], [])
    assert [row[:5] for row in _drift(root)] == [
        (name, "-", "new_object", "no_effect", name)
        for name in ("areas", "employment", "industries")
    ]


def _check_later(root: Path, output: str) -> None:
    assert output.startswith("changed_fact 1, lost_fact 1, new_fact 1;"), output
    assert _written(root) == (["tmp_load.yaml"], ["dropped_field:employment.prior_year"])
    assert _drift(root) == [
        ("employment", "prior_year", "dropped_field", "lost_fact", "employment", "-"),
        (
            "employment",
            "tags",
            "type_class_change",
            "changed_fact",
            "employment",
            "text -> array of text",
        ),
        ("tmp_load", "-", "new_object", "new_fact", "-", "draft entity tmp_load"),
    ]
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert "; 0 files written" in _run(root, "sync", "--source", "stats-db")
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_layer_minimal_through_fact_sync_on_declared_ddl(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _declare(tmp_path, root, "stats-db", SCHEMA, "postgres")
    _run(root, "snapshot", "--source", "stats-db", "--date", "2026-11-01")
    _check_first(root, _run(root, "sync", "--source", "stats-db"))
    _declare(tmp_path, root, "stats-db", LATER, "postgres")
    _run(root, "snapshot", "--source", "stats-db", "--date", "2026-11-02")
    _check_later(root, _run(root, "sync", "--source", "stats-db"))


@needs_pg
def test_layer_minimal_through_fact_sync_on_postgres(tmp_path: Path) -> None:
    """The catalog of a schema, and then the DDL of the same schema against it."""
    from sqlalchemy import create_engine, text

    assert PG_DSN is not None
    schema = f"t_{uuid.uuid4().hex[:8]}"
    engine = create_engine(PG_DSN)

    def deploy(ddl: str) -> None:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            for statement in filter(str.strip, ddl.replace("stats.", f"{schema}.").split(";")):
                conn.execute(text(statement))

    root = _root(tmp_path)
    source = root / "sources" / "stats-db.yaml"
    added = "adapter: sql\ndsn_env: FACT_TEST_STATS_DSN\n"
    source.write_text(source.read_text(encoding="utf-8") + added, encoding="utf-8")
    url = f"{PG_DSN}?options=-csearch_path%3D{schema}"
    try:
        deploy(SCHEMA)
        _run(root, "snapshot", "--source", "stats-db", "--date", "2026-11-01", url=url)
        _check_first(root, _run(root, "sync", "--source", "stats-db"))
        deploy(LATER)
        _run(root, "snapshot", "--source", "stats-db", "--date", "2026-11-02", url=url)
        _check_later(root, _run(root, "sync", "--source", "stats-db"))
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()
    # the DDL of the deployed schema against its catalog: a list on both sides is no difference
    _declare(tmp_path, root, "ddl", LATER, "postgres")
    _run(root, "snapshot", "--source", "ddl", "--date", "2026-11-02")
    output = _run(root, "sync", "--source", "ddl", "--against", "stats-db", "--fail-on", "any")
    assert "other differences on modelled objects: 0" in output
    assert _rows(root, "generated/alignment/ddl--stats-db.tsv") == []
