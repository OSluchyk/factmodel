"""A current-row rule of several statements is no condition and gets no ``current_row_ties`` probe.

The probe held every statement, and ``fact probe render`` and ``fact probe run`` ended in a
traceback on it, so the other probes of its source got no script and no result.
"""

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.export.test_dbt_joins import _copy
from tests.probes.test_join_that_compares_nothing import _cli

PROBE = "current-row-ties-genre.yaml"
WHY = "the current-row rule holds several statements; write it as one condition"
TWO = "Name = 'Rock'; Name = 'Pop'"


def _write(root: Path, rule: str) -> None:
    """Put the rule on ``genre``, in its entity and in the layer."""
    entity = root / "physical" / "entities" / "genre.yaml"
    doc = yaml.safe_load(entity.read_text())
    doc["keys"]["current_row_rule"] = rule
    entity.write_text(yaml.safe_dump(doc, sort_keys=False))
    layer = root / "semantic" / "customer-purchases" / "layer.yaml"
    doc = yaml.safe_load(layer.read_text())
    doc["status"] = "draft"
    (item,) = [e for e in doc["entities"] if e["entity"] == "genre"]
    item["current_row_rule"] = rule
    layer.write_text(yaml.safe_dump(doc, sort_keys=False))


def _chinook(tmp_path: Path, rule: str) -> Path:
    _copy(tmp_path, "chinook")
    root = tmp_path / "chinook"
    _write(root, rule)
    return root


@pytest.mark.parametrize(
    "rule",
    [TWO, f"{TWO};", f"{TWO}; Name = 'Jazz'", "Name = 'Rock';; Name = 'Pop'"],
    ids=["two", "a semicolon at the end", "three", "two semicolons between"],
)
def test_a_rule_of_several_statements_gets_no_probe(tmp_path: Path, rule: str) -> None:
    root = _chinook(tmp_path, rule)
    out = _cli("probe", "generate", "--root", str(root))
    assert f"  skipped genre current_row_rule: {WHY}" in out.splitlines()
    assert not (root / "probes" / PROBE).exists()
    others = len(list((root / "probes").glob("*.yaml")))
    for dialect in ("sqlite", "duckdb", "postgres"):
        out = _cli("probe", "render", "--root", str(root), "--dialect", dialect)
        assert f": {others} probes" in out


def test_the_other_probes_of_the_source_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _chinook(tmp_path, TWO)
    db = tmp_path / "chinook.db"
    seed = Path(__file__).parents[2] / "examples" / "chinook" / "seed" / "seed.py"
    subprocess.run([sys.executable, str(seed), "sqlite", str(db)], check=True, capture_output=True)
    monkeypatch.setenv("FACT_DSN_CHINOOK_SQLITE", f"sqlite:///{db}")
    _cli("probe", "generate", "--root", str(root))
    others = len(list((root / "probes").glob("*.yaml")))
    where = ["--source", "chinook-sqlite", "--environment", "local", "--data-quality", "synthetic"]
    out = _cli("probe", "run", "--root", str(root), *where, "--date", "2026-01-01")
    assert f"{others} probes run, 0 failed" in out


@pytest.mark.parametrize(
    ("rule", "condition"),
    [
        ("Name = 'Rock'", "\"Name\" = 'Rock'"),
        ("Name = 'Rock';", "\"Name\" = 'Rock'"),
        ("Name = 'Rock';;", "\"Name\" = 'Rock'"),
        ("Name = 'Rock;Pop'", "\"Name\" = 'Rock;Pop'"),
        ("Name = 'Rock' /* a; b */", "\"Name\" = 'Rock' /* a; b */"),
    ],
    ids=["none", "at the end", "two at the end", "in a string", "in a comment"],
)
def test_a_semicolon_that_begins_no_statement_leaves_the_probe(
    tmp_path: Path, rule: str, condition: str
) -> None:
    root = _chinook(tmp_path, rule)
    assert "current_row_rule" not in _cli("probe", "generate", "--root", str(root))
    rows = f'FROM "Genre" AS "t" WHERE {condition}'
    assert yaml.safe_load((root / "probes" / PROBE).read_text())["sql"] == (
        f'SELECT COUNT(*) AS "tied_keys", (SELECT COUNT(*) {rows}) AS "rows_read" FROM '
        f'(SELECT "t"."GenreId" {rows} GROUP BY "t"."GenreId" HAVING COUNT(*) > 1) AS "d"'
    )


def test_the_probe_of_a_rule_goes_when_the_rule_gets_a_second_statement(tmp_path: Path) -> None:
    root = _chinook(tmp_path, "Name = 'Rock'")
    _cli("probe", "generate", "--root", str(root))
    assert (root / "probes" / PROBE).exists()
    _write(root, TWO)
    out = _cli("probe", "generate", "--root", str(root))
    assert f"  removed probes/{PROBE}: {WHY}" in out.splitlines()
    assert not (root / "probes" / PROBE).exists()
