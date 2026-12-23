"""fact sync: drift kinds and classes, drafts, findings, triggers, idempotency."""

import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import load
from factmodel.model.types import Entity, Snapshot
from factmodel.sync.drift import DriftError, drift, object_name
from tests.model.helpers import dump

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "sync"
runner = CliRunner()


def _snap(name: str) -> Snapshot:
    return Snapshot.model_validate(load(FIXTURES / name).data)


def _entity(name: str, fields: list[str]) -> dict[str, Any]:
    return {
        "kind": "entity",
        "id": name,
        "physical_name": name,
        "source": "shop",
        "grain": f"one row per {name} row",
        "class": "data",
        "status": "reviewed",
        "keys": {"primary": [fields[0]]},
        "evidence": [f"ev-{name}"],
        "fields": [
            {"name": f, "type": "integer", "nullable": i > 0, "meaning": f"The {f}."}
            for i, f in enumerate(fields)
        ],
        "records": [
            {
                "id": f"ev-{name}",
                "source": "shop",
                "pin": "postgres:shop@2026-10-01",
                "quote": f"table {name}",
                "status": "confirmed",
                "read_on": "2026-10-01",
            }
        ],
    }


MODEL = {
    "customers": _entity("customers", ["customer_id", "email", "created"]),
    "orders": _entity("orders", ["order_id", "customer_id", "total", "note"]),
    "legacy_carts": _entity("legacy_carts", ["id"]),
}


def test_every_drift_kind_is_classified() -> None:
    entities = {k: Entity.model_validate(v) for k, v in MODEL.items()}
    items = drift(_snap("shop@2026-10-01.yaml"), _snap("shop@2026-11-01.yaml"), entities)
    got = [(i.object, i.field, i.kind, i.drift_class) for i in items]
    assert got == [
        ("customers", "created", "type_class_change", "changed_fact"),
        ("customers", "email", "type_text_change", "no_effect"),
        ("customers", "phone_hash", "new_field", "new_fact"),
        ("legacy_carts", "", "dropped_object", "lost_fact"),
        ("orders", "", "constraint_change", "changed_fact"),
        ("orders", "note", "dropped_field", "lost_fact"),
        ("orders", "tags", "type_class_change", "changed_fact"),
        ("orders", "total", "nullability_change", "changed_fact"),
        ("refunds", "", "new_object", "new_fact"),
        ("tmp_import", "", "dropped_object", "no_effect"),
    ]


def test_first_sync_without_previous_snapshot() -> None:
    entities = {"orders": Entity.model_validate(MODEL["orders"])}
    items = drift(None, _snap("shop@2026-11-01.yaml"), entities)
    assert [(i.object, i.kind, i.drift_class) for i in items] == [
        ("customers", "new_object", "new_fact"),
        ("orders", "new_object", "no_effect"),
        ("refunds", "new_object", "new_fact"),
    ]


def _model(tmp_path: Path) -> Path:
    root = tmp_path / "model"
    assert (
        runner.invoke(
            app, ["init", str(root), "--profile", "retail", "--anchor", "customers"]
        ).exit_code
        == 0
    )
    source = {
        "kind": "source",
        "id": "shop",
        "title": "Shop",
        "source_kind": "warehouse",
        "access_mode": "export_file",
        "adapter": "export",
        "engine": "postgres",
        "location": "shop",
    }
    (root / "sources" / "shop.yaml").write_text(dump(source), encoding="utf-8")
    for name, doc in MODEL.items():
        (root / "physical" / "entities" / f"{name}.yaml").write_text(dump(doc), encoding="utf-8")
    trigger = {
        "kind": "trigger",
        "id": "shop-moved",
        "event": "source_pin_moved",
        "follow_up": "Re-read evidence pinned to the old version.",
    }
    (root / "maintenance" / "shop-moved.yaml").write_text(dump(trigger), encoding="utf-8")
    for name in ("shop@2026-10-01.yaml", "shop@2026-11-01.yaml"):
        shutil.copy(FIXTURES / name, root / "sources" / "snapshots" / name)
    assert runner.invoke(app, ["project", "--root", str(root)]).exit_code == 0
    return root


def test_sync_writes_drafts_findings_trigger_and_report(tmp_path: Path) -> None:
    root = _model(tmp_path)
    result = runner.invoke(app, ["sync", "--root", str(root), "--source", "shop"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("changed_fact 4, lost_fact 2, new_fact 2, no_effect 2;")
    drafts = sorted(p.name for p in (root / "drafts" / "shop" / "entities").glob("*.yaml"))
    assert drafts == ["customers.yaml", "refunds.yaml"]
    assert not (root / "physical" / "entities" / "refunds.yaml").exists()
    findings = {
        load(p).data["extensions"]["sync_key"]: load(p).data["id"]
        for p in (root / "registers" / "findings").glob("F-*.yaml")
    }
    assert findings == {
        "dropped_object:legacy_carts": "F-0001",
        "dropped_field:orders.note": "F-0002",
    }
    fired = load(root / "maintenance" / "shop-moved.yaml").data["fired"]
    assert fired == [
        {
            "on": "2026-11-01",
            "detail": "shop moved from postgres:shop@2026-10-01 to postgres:shop@2026-11-01",
        }
    ]
    report = (root / "generated" / "drift-shop.md").read_text(encoding="utf-8")
    assert report == (FIXTURES / "expected-drift-shop.md").read_text(encoding="utf-8")
    assert run_gate(root).failed == ["triggers"]


def test_the_vocabulary_names_the_report_sync_writes(tmp_path: Path) -> None:
    root = _model(tmp_path)
    runner.invoke(app, ["sync", "--root", str(root), "--source", "shop"])
    written = sorted(p.name for p in (root / "generated").glob("drift*.md"))
    assert written == ["drift-shop.md"]
    vocabulary = (FIXTURES.parents[2] / "spec" / "VOCABULARY.md").read_text(encoding="utf-8")
    assert "`generated/drift-<source>.md`" in vocabulary
    assert "generated/drift.md" not in vocabulary


def test_sync_is_idempotent(tmp_path: Path) -> None:
    root = _model(tmp_path)
    runner.invoke(app, ["sync", "--root", str(root), "--source", "shop"])
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    again = runner.invoke(app, ["sync", "--root", str(root), "--source", "shop"])
    assert again.exit_code == 0 and "; 0 files written" in again.output
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_follow_up_clears_the_triggers_stage(tmp_path: Path) -> None:
    root = _model(tmp_path)
    runner.invoke(app, ["sync", "--root", str(root), "--source", "shop"])
    path = root / "maintenance" / "shop-moved.yaml"
    doc = load(path).data
    doc["fired"][0]["follow_up_ref"] = "F-0001"
    path.write_text(dump(doc), encoding="utf-8")
    assert "triggers" not in run_gate(root).failed


def _field(type_class: str, repeated: bool = False, type_text: str = "T") -> dict[str, Any]:
    out = {"name": "tags", "type": type_text, "type_class": type_class, "nullable": True}
    return {**out, "repeated": True} if repeated else out


def _one(field: dict[str, Any], name: str = "t") -> Snapshot:
    doc = {
        "kind": "snapshot",
        "source": "shop",
        "engine": "postgres",
        "target": "shop",
        "taken_on": "2026-11-01",
        "objects": [{"name": name, "object_type": "table", "fields": [field]}],
    }
    return Snapshot.model_validate(doc)


@pytest.mark.parametrize(
    ("old", "new", "detail"),
    [
        (_field("text"), _field("text", True), "text -> array of text"),
        (_field("text", True), _field("text"), "array of text -> text"),
        (_field("text", True), _field("integer", True), "array of text -> array of integer"),
        (_field("text"), _field("array"), "text -> array"),
        (_field("array"), _field("integer"), "array -> integer"),
        # a list of lists is a known shape (D-040): it is no list of one class
        (_field("integer", True), _field("array", True), "array of integer -> array of array"),
        (_field("array", True), _field("text", True), "array of array -> array of text"),
    ],
)
def test_a_field_that_becomes_a_list_or_one_value_is_a_change(
    old: dict[str, Any], new: dict[str, Any], detail: str
) -> None:
    """#87: `repeated` is part of what a field's class says."""
    entity = Entity.model_validate({**_entity("t", ["tags"]), "physical_name": "sales.t"})
    for entities, cls, name in (({}, "no_effect", None), ({"t": entity}, "changed_fact", "t")):
        items = drift(_one(old), _one(new), entities)
        assert [(i.field, i.kind, i.drift_class, i.detail, i.entity) for i in items] == [
            ("tags", "type_class_change", cls, detail, name)
        ]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        # a read that knows a list and not its element, and a read that knows both
        (_field("array", type_text="ARRAY"), _field("text", True, "TEXT")),
        (_field("text", True, "TEXT"), _field("array", type_text="ARRAY")),
        (_field("array", type_text="ARRAY"), _field("array", True, "INT[]")),
    ],
)
def test_a_list_read_without_its_element_class_is_no_change_of_class(
    old: dict[str, Any], new: dict[str, Any]
) -> None:
    items = drift(_one(old), _one(new), {})
    assert [(i.kind, i.drift_class) for i in items] == [("type_text_change", "no_effect")]


def test_an_entity_is_paired_by_its_name_without_the_schema() -> None:
    """#90: a snapshot names an object without its schema, `physical_name` may hold one."""
    assert object_name("sales.orders") == "orders"
    assert object_name("db.sales.orders") == "orders"
    assert object_name("orders") == "orders"
    assert object_name("sales.orders", {"sales.orders", "orders"}) == "sales.orders"
    model = {k: {**v, "physical_name": f"shop_db.sales.{k}"} for k, v in MODEL.items()}
    entities = {k: Entity.model_validate(v) for k, v in model.items()}
    before, after = _snap("shop@2026-10-01.yaml"), _snap("shop@2026-11-01.yaml")
    plain = {k: Entity.model_validate(v) for k, v in MODEL.items()}
    assert drift(before, after, entities) == drift(before, after, plain)
    assert drift(None, after, entities) == drift(None, after, plain)
    # an entity of another source is not paired, whatever its name
    other = Entity.model_validate({**MODEL["orders"], "source": "elsewhere"})
    assert [i.entity for i in drift(None, after, {"orders": other})] == [None, None, None]


def test_a_snapshot_object_whose_name_holds_the_dot_keeps_its_entity() -> None:
    entity = Entity.model_validate({**_entity("t", ["tags"]), "physical_name": "a.t"})
    items = drift(_one(_field("text"), "a.t"), _one(_field("date"), "a.t"), {"t": entity})
    assert [(i.object, i.drift_class, i.entity) for i in items] == [("a.t", "changed_fact", "t")]


def test_two_entities_of_one_source_on_one_object_name_are_refused(tmp_path: Path) -> None:
    root = _model(tmp_path)
    for schema in ("sales", "archive"):
        doc = {**MODEL["orders"], "id": f"{schema}_orders", "physical_name": f"{schema}.orders"}
        doc["evidence"] = [f"ev-{schema}-orders"]
        doc["records"] = [{**doc["records"][0], "id": f"ev-{schema}-orders"}]
        path = root / "physical" / "entities" / f"{schema}_orders.yaml"
        path.write_text(dump(doc), encoding="utf-8")
    (root / "physical" / "entities" / "orders.yaml").unlink()
    entities = {
        f"{s}_orders": Entity.model_validate({**MODEL["orders"], "physical_name": f"{s}.orders"})
        for s in ("sales", "archive")
    }
    with pytest.raises(DriftError, match="both name the object 'orders'"):
        drift(None, _snap("shop@2026-11-01.yaml"), entities)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    result = runner.invoke(app, ["sync", "--root", str(root), "--source", "shop"])
    assert result.exit_code == 1
    assert (
        "the entities archive_orders (archive.orders) and sales_orders (sales.orders) of source "
        "'shop' both name the object 'orders'"
    ) in result.output
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_one_table_described_by_two_entities_runs_as_before(tmp_path: Path) -> None:
    """Two entities with one `physical_name` are no clash of schemas: the later one stands
    for the object, with a schema in the name or without."""
    before, after = _snap("shop@2026-10-01.yaml"), _snap("shop@2026-11-01.yaml")
    for name in ("orders", "sales.orders"):
        docs = {
            key: {**MODEL["orders"], "id": key, "physical_name": name}
            for key in ("orders", "orders_again")
        }
        entities = {key: Entity.model_validate(doc) for key, doc in docs.items()}
        items = [i for i in drift(before, after, entities) if i.object == "orders"]
        assert [(i.field, i.kind, i.drift_class, i.entity) for i in items] == [
            ("", "constraint_change", "changed_fact", "orders_again"),
            ("note", "dropped_field", "lost_fact", "orders_again"),
            ("tags", "type_class_change", "changed_fact", "orders_again"),
            ("total", "nullability_change", "changed_fact", "orders_again"),
        ]
    root = _model(tmp_path)
    twin = {**MODEL["orders"], "id": "orders_again"}
    (root / "physical" / "entities" / "orders_again.yaml").write_text(dump(twin), encoding="utf-8")
    result = runner.invoke(app, ["sync", "--root", str(root), "--source", "shop"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("changed_fact 4, lost_fact 2, new_fact 2, no_effect 2;")
