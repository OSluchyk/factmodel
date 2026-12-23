"""D-039: of the records that stand for a probe, the newest on data the model counts speaks,
and a record on other data only when there is none. On copies of the QCEW example, which holds
a run on its seeded rows (synthetic, October) and a run on the published rows (representative,
November), with the counts of the grown seed taken in under a later date."""

import json
import shutil
from pathlib import Path

from typer.testing import CliRunner

from factmodel import status
from factmodel.cli import app
from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import load
from factmodel.model.loader import inspect_model, load_model
from factmodel.probes import fingerprint, on_counted_data, speaks
from tests.model.helpers import dump

ROOT = Path(__file__).resolve().parents[2]
QCEW = ROOT / "examples" / "qcew"
SEEDED = ROOT / "tests" / "examples" / "seeded" / "qcew-sqlite.jsonl"
LAYER = "employment-wages"
TABLE = Path("semantic") / LAYER / "generated" / "joins.tsv"
JOIN = "join-match-qtrly-to-industry"
LATER = "2026-12-22"
runner = CliRunner()


def _cli(*args: str, code: int = 0) -> str:
    out = runner.invoke(app, list(args))
    assert out.exit_code == code, out.output
    return out.output


def _copy(tmp_path: Path, treat: bool = False) -> Path:
    root = tmp_path / "qcew"
    shutil.copytree(QCEW, root)
    if treat:
        config = load(root / "factmodel.yaml").data
        config["treat_synthetic_as_representative"] = True
        (root / "factmodel.yaml").write_text(dump(config), encoding="utf-8")
    return root


def _results(
    root: Path,
    name: str = "seeded.jsonl",
    quality: str = "synthetic",
    named: bool = False,
    only: dict[str, dict[str, float]] | None = None,
) -> Path:
    """A results file dated after the run on the published rows: the counts of the seed, or
    the lines of ``only``; with the fingerprint of each probe when ``named``."""
    lines = [json.loads(line) for line in SEEDED.read_text(encoding="utf-8").splitlines()]
    header = {
        "source": "qcew-sqlite",
        "pin": f"sqlite:qcew@{LATER}",
        "environment": "local",
        "data_quality": quality,
        "ran_on": LATER,
    }
    rows = lines[1:]
    if only is not None:
        rows = [{"probe": probe, "measurement": found} for probe, found in only.items()]
    if named:
        probes = load_model(root).probes
        rows = [{**row, "probe_fingerprint": fingerprint(probes[row["probe"]])} for row in rows]
    path = root.parent / name
    path.write_text("\n".join(json.dumps(line) for line in [header, *rows]) + "\n", "utf-8")
    return path


def _layer(root: Path) -> status.LayerMeasure:
    return next(m for m in status.measurement(inspect_model(root).model) if m.id == LAYER)


def _classes(root: Path) -> dict[str, str]:
    return {e.id: e.measure for e in _layer(root).elements}


def _all_synthetic(root: Path) -> None:
    """The records of November as records on synthetic data: no record of the model is on
    data it counts."""
    for path in (root / "evidence" / "probes").glob("*@2026-11-28.yaml"):
        text = path.read_text(encoding="utf-8")
        assert "data_quality: representative" in text
        text = text.replace("data_quality: representative", "data_quality: synthetic")
        path.write_text(text.replace("status: confirmed", "status: inferred"), encoding="utf-8")


def test_a_newer_result_on_synthetic_data_does_not_speak_for_a_probe(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    before, table = _classes(root), (root / TABLE).read_text(encoding="utf-8")
    assert _layer(root).count("measured") == 34
    said = _cli("probe", "intake", "--root", str(root), str(_results(root)))
    # the records are taken in and cited as D-014 says
    record = load(root / "evidence" / "probes" / f"{JOIN}@{LATER}.yaml").data["records"][0]
    assert (record["status"], record["data_quality"]) == ("inferred", "synthetic")
    assert record["measurement"]["orphans_right"] != 519
    assert (
        "74 on data the model does not count as representative, beside a record on data it "
        "counts: these results do not speak for their probes (D-039)"
    ) in said
    assert _classes(root) == before
    assert "generated/ is up to date" in _cli("project", "--root", str(root))
    assert (root / TABLE).read_text(encoding="utf-8") == table
    assert "duckdb:qcew@2026-11-28" in _cli("lookup", "--root", str(root), "--layer", LAYER)
    assert f"sqlite:qcew@{LATER}" not in _cli("lookup", "--root", str(root), "--layer", LAYER)
    assert run_gate(root).passed


def test_a_model_that_treats_synthetic_data_as_representative_reads_the_newer_one(
    tmp_path: Path,
) -> None:
    root = _copy(tmp_path, treat=True)
    said = _cli("probe", "intake", "--root", str(root), str(_results(root)))
    assert "do not speak" not in said
    _cli("project", "--root", str(root))
    table = (root / TABLE).read_text(encoding="utf-8")
    assert f"sqlite:qcew@{LATER}" in table and "duckdb:qcew@2026-11-28" not in table


def test_a_probe_with_synthetic_records_only_is_inferred_only(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    _all_synthetic(root)
    layer = _layer(root)
    assert layer.count("measured") == 0 and layer.count("inferred only") == 34
    # and its join table reads the newest of them, as before
    assert "generated/ is up to date" in _cli("project", "--root", str(root))


def test_an_older_result_on_representative_data_speaks_at_once(tmp_path: Path) -> None:
    # the synthetic results first, under the later date; then the published rows of November
    root = _copy(tmp_path)
    real = root.parent / "real"
    real.mkdir()
    for path in (root / "evidence" / "probes").glob("*@2026-11-28.yaml"):
        shutil.move(path, real / path.name)
    _cli("probe", "intake", "--root", str(root), str(_results(root)))
    assert _layer(root).count("measured") == 0
    for path in real.iterdir():
        shutil.move(path, root / "evidence" / "probes" / path.name)
    assert _layer(root).count("measured") == 34


def test_a_newer_empty_read_on_representative_data_still_decides(tmp_path: Path) -> None:
    # only the data ranks, not the status (D-032, D-037 item 3)
    root = _copy(tmp_path)
    empty = {"source_rows": 0, "orphans_left": 0, "orphans_right": 0, "target_rows": 0}
    results = _results(root, quality="representative", only={JOIN: empty})
    said = _cli("probe", "intake", "--root", str(root), str(results))
    assert "1 read no row" in said and "do not speak" not in said
    assert _classes(root)["qtrly.to-industry"] == "read no row"


def test_a_newer_synthetic_result_out_of_range_opens_a_finding_and_leaves_the_class(
    tmp_path: Path,
) -> None:
    root = _copy(tmp_path)
    assert _classes(root)["qtrly.to-industry"] == "measured"
    broken = {"source_rows": 10, "orphans_left": 4, "orphans_right": 0, "target_rows": 5}
    said = _cli("probe", "intake", "--root", str(root), str(_results(root, only={JOIN: broken})))
    assert said.startswith("0 in range, 1 out of range")
    assert "1 on data the model does not count as representative" in said
    assert _classes(root)["qtrly.to-industry"] == "measured"
    findings = [load(p).data for p in (root / "registers" / "findings").glob("*.yaml")]
    assert [f["status"] for f in findings if (f.get("extensions") or {}).get("probe") == JOIN] == [
        "open"
    ]


def test_a_second_result_on_synthetic_data_is_not_counted_without_a_record_that_counts(
    tmp_path: Path,
) -> None:
    root = _copy(tmp_path)
    _all_synthetic(root)
    assert "do not speak" not in _cli("probe", "intake", "--root", str(root), str(_results(root)))


def test_migrate_stamps_the_record_that_speaks(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    _cli("probe", "intake", "--root", str(root), str(_results(root)))
    model = load_model(root)
    assert f"ev-{JOIN}-2026-11-28" in status.no_fingerprint(model)
    assert f"ev-{JOIN}-{LATER}" not in status.no_fingerprint(model)
    _cli("migrate", "--root", str(root), "--stamp-probe-fingerprints")
    records = {r.id: r for r in load_model(root).evidence.values() if r.probe == JOIN}
    assert records[f"ev-{JOIN}-2026-11-28"].probe_fingerprint is not None
    assert records[f"ev-{JOIN}-{LATER}"].probe_fingerprint is None


SPEAK_NOW = (
    " on data the model does not count as representative speak for their probes now: each "
    "names a probe fingerprint and the records on data the model counts name none, so those "
    "records no longer stand (D-033). Run these probes on the representative data and take "
    "the results in; to keep such records standing, run fact migrate "
    "--stamp-probe-fingerprints before a file like this is taken in"
)


def test_named_synthetic_results_set_unnamed_real_ones_aside_and_intake_says_so(
    tmp_path: Path,
) -> None:
    # the open limit: D-033 item 4 is as it was, the records without a fingerprint stop
    # standing, and the line of intake must not say the results do not speak
    root = _copy(tmp_path)
    said = _cli("probe", "intake", "--root", str(root), str(_results(root, named=True)))
    assert "74" + SPEAK_NOW in said and f"  speaks now {JOIN}\n" in said
    assert "do not speak" not in said
    assert _layer(root).count("measured") == 0
    codes = {i.code for stage in run_gate(root).stages for i in stage.issues}
    assert "probe_changed" in codes


def test_one_named_synthetic_result_of_a_probe_nothing_cites_passes_the_gate(
    tmp_path: Path,
) -> None:
    # the open limit where it is silent in the gate: only intake says it
    root = _copy(tmp_path)
    line = next(
        json.loads(text)
        for text in SEEDED.read_text(encoding="utf-8").splitlines()[1:]
        if json.loads(text)["probe"] == JOIN
    )
    results = _results(root, named=True, only={JOIN: line["measurement"]})
    said = _cli("probe", "intake", "--root", str(root), str(results))
    assert "1" + SPEAK_NOW in said and f"  speaks now {JOIN}\n" in said
    assert "do not speak" not in said
    layer = _layer(root)
    assert (layer.count("measured"), layer.count("inferred only")) == (33, 1)
    _cli("project", "--root", str(root))
    assert f"sqlite:qcew@{LATER}" in (root / TABLE).read_text(encoding="utf-8")
    assert run_gate(root).passed


def test_stamped_real_records_stand_beside_named_synthetic_results(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    _cli("migrate", "--root", str(root), "--stamp-probe-fingerprints")
    said = _cli("probe", "intake", "--root", str(root), str(_results(root, named=True)))
    assert "74 on data the model does not count as representative, beside" in said
    assert "speak for their probes now" not in said
    assert _layer(root).count("measured") == 34


def test_the_rule_of_the_record_that_speaks() -> None:
    model = load_model(QCEW)
    mine = [r for r in model.evidence.values() if r.probe == JOIN]
    assert sorted(str(r.read_on) for r in mine) == ["2026-10-27", "2026-11-28"]
    older = min(mine, key=lambda r: str(r.read_on))
    assert not on_counted_data(older, False) and on_counted_data(older, True)
    assert speaks(mine, False) == speaks(mine, True) == max(mine, key=lambda r: str(r.read_on))
    assert speaks([older], False) is older
    assert speaks([], False) is None
