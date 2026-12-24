"""D-050: the probes of a key that names a nested field read its path, and are written only
for a dialect that reads nested paths."""

import shutil
from pathlib import Path

import pytest
import sqlglot

from factmodel.model.loader import load_model
from factmodel.probes import Skipped, generate, nested_dialects

NESTED = Path(__file__).resolve().parents[1] / "fixtures" / "hard-cases" / "nested-field"
EVENTS = "physical/entities/web_events.yaml"
PRIMARY = "keys:\n  primary:\n  - event_id\n"
KEYS = (
    "keys:\n  primary:\n  - context.user_id\n  - event_id\n  current_row_rule: tags IS NOT NULL\n"
)


def _probes(
    tmp_path: Path, dialect: str, keys: str = KEYS
) -> tuple[dict[str, dict], list[Skipped]]:
    root = tmp_path / "nested"
    shutil.copytree(NESTED, root)
    path = root / EVENTS
    text = path.read_text(encoding="utf-8")
    assert text.count(PRIMARY) == 1
    path.write_text(text.replace(PRIMARY, keys), encoding="utf-8")
    model = load_model(root)
    entities = {k: v.model_copy(update={"source": "shop-db"}) for k, v in model.entities.items()}
    docs, skipped = generate(entities, model.sources, {"shop-db": dialect})
    mine = {d["probe_kind"]: d for d in docs if d["entity"] == "web_events" and "key" in d["id"]}
    mine |= {d["probe_kind"]: d for d in docs if d["probe_kind"] == "current_row_ties"}
    return mine, [s for s in skipped if s.fact.startswith("web_events ")]


def test_the_key_probes_read_the_path_on_a_dialect_with_nested_paths(tmp_path: Path) -> None:
    assert "bigquery" in nested_dialects()
    probes, skipped = _probes(tmp_path, "bigquery")
    assert skipped == []
    for kind in ("key_duplicates", "current_row_ties"):
        sql = probes[kind]["sql"]
        assert "`t`.`context`.`user_id`" in sql and "`t`.`event_id`" in sql
        assert "`t`.`user_id`" not in sql
        sqlglot.parse_one(sql, dialect="bigquery")
        assert "postgres" in probes[kind]["unsupported_on_dialect"]
        assert "bigquery" not in probes[kind]["unsupported_on_dialect"]


@pytest.mark.parametrize("dialect", ["postgres", "duckdb", "sqlite"])
def test_the_key_probes_are_skipped_with_a_reason_on_any_other_dialect(
    tmp_path: Path, dialect: str
) -> None:
    probes, skipped = _probes(tmp_path, dialect)
    assert probes == {}
    assert skipped == [
        Skipped("web_events key", "nested field on this dialect"),
        Skipped("web_events current_row_rule", "nested field on this dialect"),
    ]


def test_a_key_on_top_level_fields_is_written_for_every_dialect(tmp_path: Path) -> None:
    keys = "keys:\n  primary:\n  - event_id\n  current_row_rule: tags IS NOT NULL\n"
    probes, skipped = _probes(tmp_path, "postgres", keys)
    assert sorted(probes) == ["current_row_ties", "key_duplicates"] and skipped == []
    assert "unsupported_on_dialect" not in probes["key_duplicates"]


PRIOR = """relationships:
- key: prior
  to: web_events
  join: web_events.sessions_id = web_events.event_id AND web_events.event_id <> 'none'
  first_period: context.user_id
  meaning: The event before.
  mechanism: derivation
  cardinality: many_to_one
  evidence:
  - ev-confirmed
"""


def _prior(tmp_path: Path, dialect: str) -> tuple[list[dict], list[Skipped]]:
    root = tmp_path / "nested"
    shutil.copytree(NESTED, root)
    path = root / EVENTS
    text = path.read_text(encoding="utf-8")
    assert text.count("relationships:\n") == 1
    path.write_text(text.replace("relationships:\n", PRIOR), encoding="utf-8")
    model = load_model(root)
    entities = {k: v.model_copy(update={"source": "shop-db"}) for k, v in model.entities.items()}
    docs, skipped = generate(entities, model.sources, {"shop-db": dialect})
    return (
        [d for d in docs if d["fact"] == "web_events.prior"],
        [s for s in skipped if s.fact == "web_events.prior"],
    )


def test_a_first_period_on_a_nested_field_is_read_by_its_path(tmp_path: Path) -> None:
    docs, skipped = _prior(tmp_path, "bigquery")
    assert skipped == [] and docs
    for doc in docs:
        sqlglot.parse_one(doc["sql"], dialect="bigquery")
        assert "postgres" in doc["unsupported_on_dialect"]
    (match,) = [d for d in docs if d["probe_kind"] == "join_match"]
    assert "MIN(`m`.`context`.`user_id`)" in match["sql"]
    assert "`s`.`context`.`user_id` <>" in match["sql"]


def test_a_first_period_on_a_nested_field_is_skipped_on_any_other_dialect(tmp_path: Path) -> None:
    docs, skipped = _prior(tmp_path, "postgres")
    assert docs == []
    assert skipped == [Skipped("web_events.prior", "nested field on this dialect")]
