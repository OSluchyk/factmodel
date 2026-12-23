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
from factmodel.probes import fingerprint, on_counted_data, results_of, speaks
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


def _change_the_probe(root: Path) -> None:
    """Another bound on the probe: another fingerprint (D-033)."""
    path = root / "probes" / f"{JOIN}.yaml"
    text = path.read_text(encoding="utf-8")
    assert "  orphans_left:\n    max: 0\n" in text
    path.write_text(text.replace("  orphans_left:\n    max: 0\n", "  orphans_left:\n    max: 1\n"))


def test_named_synthetic_results_do_not_set_unnamed_real_records_aside(tmp_path: Path) -> None:
    # D-041: the records of the published rows name no fingerprint, the results of the
    # fixture name one; the real records stand and speak
    root = _copy(tmp_path)
    before, table = _classes(root), (root / TABLE).read_text(encoding="utf-8")
    said = _cli("probe", "intake", "--root", str(root), str(_results(root, named=True)))
    assert "74 on data the model does not count as representative, beside" in said
    assert _classes(root) == before and _layer(root).count("measured") == 34
    assert "generated/ is up to date" in _cli("project", "--root", str(root))
    assert (root / TABLE).read_text(encoding="utf-8") == table
    # no record of the published rows fails the gate. One citation does, as D-033 has it:
    # the layer cites only the record of the old fixture run of that probe, which names no
    # fingerprint and is on data the model does not count
    issues = [i for stage in run_gate(root).stages for i in stage.issues]
    assert [i.code for i in issues] == ["probe_changed"]
    assert issues[0].message.startswith("evidence ev-key-duplicates-area-titles-2026-10-27 ")


def test_one_named_synthetic_result_of_a_probe_nothing_cites_changes_nothing(
    tmp_path: Path,
) -> None:
    root = _copy(tmp_path)
    table = (root / TABLE).read_text(encoding="utf-8")
    line = next(
        json.loads(text)
        for text in SEEDED.read_text(encoding="utf-8").splitlines()[1:]
        if json.loads(text)["probe"] == JOIN
    )
    results = _results(root, named=True, only={JOIN: line["measurement"]})
    said = _cli("probe", "intake", "--root", str(root), str(results))
    assert "1 on data the model does not count as representative, beside" in said
    assert _layer(root).count("measured") == 34
    assert "generated/ is up to date" in _cli("project", "--root", str(root))
    assert (root / TABLE).read_text(encoding="utf-8") == table
    assert run_gate(root).passed


def test_a_changed_probe_sets_both_records_aside(tmp_path: Path) -> None:
    # the record that names a fingerprint shows the change, and the one that names none
    # stops standing with it: the hole D-033 closed stays closed
    root = _copy(tmp_path)
    line = {"source_rows": 9, "orphans_left": 0, "orphans_right": 3, "target_rows": 7}
    _cli("probe", "intake", "--root", str(root), str(_results(root, named=True, only={JOIN: line})))
    assert _classes(root)["qtrly.to-industry"] == "measured"
    _change_the_probe(root)
    model = load_model(root)
    mine = [r for r in model.evidence.values() if r.probe == JOIN]
    assert results_of(model.probes[JOIN], mine, False) == []
    element = next(e for e in _layer(root).elements if e.id == "qtrly.to-industry")
    assert (element.measure, element.reason) == ("not run", status.PROBE_CHANGED)
    # a new result of the fixture, by the probe as it is now, does not bring the real one back
    later = _results(root, name="later.jsonl", named=True, only={JOIN: line})
    text = later.read_text(encoding="utf-8").replace(LATER, "2026-12-23")
    later.write_text(text, encoding="utf-8")
    _cli("probe", "intake", "--root", str(root), str(later))
    model = load_model(root)
    mine = [r for r in model.evidence.values() if r.probe == JOIN]
    assert [r.id for r in results_of(model.probes[JOIN], mine, False)] == [f"ev-{JOIN}-2026-12-23"]
    assert _classes(root)["qtrly.to-industry"] == "inferred only"


def test_the_rule_of_the_records_that_stand() -> None:
    model = load_model(QCEW)
    probe = model.probes[JOIN]
    mine = {str(r.read_on): r for r in model.evidence.values() if r.probe == JOIN}
    synthetic, real = mine["2026-10-27"], mine["2026-11-28"]
    now, other = fingerprint(probe), "sha256:" + "0" * 64

    def stand(*records: object, treat: bool = False) -> list[object]:
        return list(results_of(probe, records, treat))  # type: ignore[arg-type]

    def named(record: object, value: str, day: str) -> object:
        return record.model_copy(  # type: ignore[attr-defined]
            update={"probe_fingerprint": value, "read_on": day, "id": f"ev-x-{day}"}
        )

    # no record names a fingerprint: every record stands, as before
    assert stand(synthetic, real) == [synthetic, real]
    # a record on other data names the fingerprint of the probe: the real one stands beside
    # it, the one on other data without a fingerprint does not
    fixture = named(synthetic, now, "2026-12-22")
    assert stand(synthetic, real, fixture) == [real, fixture]
    # a model that counts every record has no record on other data: D-033 as it was
    assert stand(synthetic, real, fixture, treat=True) == [fixture]
    # a record on data the model counts names a fingerprint: the one without stands no longer
    rerun = named(real, now, "2026-12-22")
    assert stand(real, rerun) == [rerun]
    assert stand(real, fixture, rerun) == [fixture, rerun]
    # a record names another fingerprint: the probe is seen to have changed
    old = named(synthetic, other, "2026-12-01")
    assert stand(real, old) == []
    assert stand(real, old, fixture) == [fixture]


def test_stamped_real_records_stand_beside_named_synthetic_results(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    _cli("migrate", "--root", str(root), "--stamp-probe-fingerprints")
    said = _cli("probe", "intake", "--root", str(root), str(_results(root, named=True)))
    assert "74 on data the model does not count as representative, beside" in said
    assert _layer(root).count("measured") == 34


def test_migrate_stamps_the_real_records_after_named_synthetic_results_too(
    tmp_path: Path,
) -> None:
    root = _copy(tmp_path)
    _cli("probe", "intake", "--root", str(root), str(_results(root, named=True)))
    assert f"ev-{JOIN}-2026-11-28" in status.no_fingerprint(load_model(root))
    _cli("migrate", "--root", str(root), "--stamp-probe-fingerprints")
    records = {r.id: r for r in load_model(root).evidence.values() if r.probe == JOIN}
    assert records[f"ev-{JOIN}-2026-11-28"].probe_fingerprint is not None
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
