"""A ``null_rate`` for every field a layer reads, written by ``fact probe generate``."""

from pathlib import Path

from typer.testing import CliRunner

from factmodel import vocabulary
from factmodel.cli import app
from factmodel.model import uses
from factmodel.model.loader import inspect_model, load_model
from factmodel.model.types import Probe
from factmodel.probes import GENERATED_HEADER, generate, render, written_by_hand
from tests.gate.test_layers import _edit
from tests.test_status_measurement import LAYER, _model, _nested

runner = CliRunner()
DIALECTS = {"stats-db": "sqlite"}
FIELDS = [
    "employment.area_code",
    "areas.area_code",
    "employment.employment",
    "employment.industry_code",
    "employment.year",
]
ANCHOR = """anchor_reference:
  field: area_code
  evidence:
  - ev-confirmed
evidence:
"""


def _docs(root: Path, **kw: object) -> list[dict[str, object]]:
    model = inspect_model(root).model
    docs, _ = generate(model.entities, model.sources, DIALECTS, **kw)  # type: ignore[arg-type]
    return docs


def test_each_field_a_layer_reads_gets_one_null_rate(tmp_path: Path) -> None:
    root = _model(tmp_path)
    model = load_model(root)
    assert uses.fields(model.layers["employment"], model.entities) == FIELDS
    docs = _docs(root, layers=model.layers)
    null_rates = {d["fact"]: d for d in docs if d["probe_kind"] == "null_rate"}
    assert sorted(null_rates) == sorted(FIELDS)
    for fact, doc in null_rates.items():
        assert doc["id"] == "null-rate-" + fact.replace(".", "-").replace("_", "-")
        assert "volatile" not in doc and "expected" not in doc
    assert "null_rate" not in vocabulary.load()["volatile_probe_kind"]


def test_no_probe_of_before_changes(tmp_path: Path) -> None:
    root = _model(tmp_path)
    model = load_model(root)
    before = {d["id"]: d for d in _docs(root)}
    after = {d["id"]: d for d in _docs(root, layers=model.layers)}
    assert before.items() <= after.items()
    assert {after[i]["probe_kind"] for i in after.keys() - before.keys()} == {"null_rate"}


def test_an_anchor_field_gets_one_null_rate_not_two(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _edit(root, "evidence:\n", ANCHOR, "physical/entities/employment.yaml")
    model = inspect_model(root).model  # an anchor needs a profile subject; generate reads it
    assert model.entities["employment"].anchor_reference is not None
    alone = [d["id"] for d in _docs(root)]
    assert "null-rate-employment-area-code" in alone
    ids = [d["id"] for d in _docs(root, layers=model.layers)]
    assert ids.count("null-rate-employment-area-code") == 1
    assert len(ids) == len(set(ids))


def test_a_probe_written_by_hand_is_kept(tmp_path: Path) -> None:
    root = _model(tmp_path)
    (root / "probes").mkdir()
    hand = root / "probes" / "null-rate-employment-year.yaml"
    text = (
        "# written by hand\nkind: probe\nid: null-rate-employment-year\nprobe_kind: null_rate\n"
        "entity: employment\nfact: employment.year\ndialect: sqlite\n"
        "sql: SELECT COUNT(*) AS row_count, COUNT(year) AS non_null FROM employment\n"
    )
    hand.write_text(text, encoding="utf-8")
    assert written_by_hand(root / "probes") == {"null-rate-employment-year"}
    result = runner.invoke(app, ["probe", "generate", "--root", str(root)])
    assert result.exit_code == 0, result.output
    assert hand.read_text(encoding="utf-8") == text
    generated = (root / "probes" / "null-rate-employment-area-code.yaml").read_text()
    assert generated.startswith(GENERATED_HEADER)


def test_one_source_reads_the_joins_of_the_others(tmp_path: Path) -> None:
    """With --source, a field of that source's entity gets its probe; the fields of other
    sources get none."""
    root = _model(tmp_path)
    source = root / "sources" / "other.yaml"
    source.write_text(
        (root / "sources" / "stats-db.yaml").read_text().replace("id: stats-db", "id: other"),
        encoding="utf-8",
    )
    _edit(root, "source: stats-db", "source: other", "physical/entities/areas.yaml")
    result = runner.invoke(app, ["probe", "generate", "--root", str(root), "--source", "other"])
    assert result.exit_code == 0, result.output
    written = sorted(p.stem for p in (root / "probes").glob("null-rate-*.yaml"))
    assert written == ["null-rate-areas-area-code"]


def test_the_new_probes_render_for_every_dialect(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _nested(root)
    model = load_model(root)
    for dialect in ("sqlite", "postgres", "duckdb", "bigquery"):
        docs, skipped = generate(
            model.entities, model.sources, {"stats-db": dialect}, layers=model.layers
        )
        null_rates = [Probe.model_validate(d) for d in docs if d["probe_kind"] == "null_rate"]
        nested = [p for p in null_rates if p.fact == "employment.detail.code"]
        assert len(nested) == (dialect == "bigquery")
        flat = [p for p in null_rates if p not in nested]
        assert sorted(p.fact for p in flat) == sorted(FIELDS)
        for probe in null_rates:
            for target in ("sqlite", "postgres", "duckdb", "bigquery"):
                sql = render(probe, target)
                if probe in nested and target != "bigquery":
                    assert sql is None
                else:
                    assert sql and "COUNT(" in sql.upper(), (dialect, target, probe.id)
        reasons = {s.fact: s.reason for s in skipped}
        if dialect != "bigquery":
            assert reasons["employment.detail.code"] == "nested field on this dialect"
    layer = (root / LAYER).read_text()
    assert "employment.detail.code" in layer
