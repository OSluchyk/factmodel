"""D-033: a probe result belongs to the probe that made it.

A probe has a fingerprint of what it tests: its query and its ``expected`` bounds. A result line
and the evidence record name it. When the join, the current-row rule, the ``values`` list or a
bound changes, ``fact probe generate`` writes the probe again under the same ID; the record made
before is then not a result of that probe: ``fact status`` says ``not run``, and the gate fails
the fact that still cites it. A probe whose query did not change keeps its fingerprint and its
evidence. A record without a fingerprint keeps its standing and is counted, and
``fact migrate --stamp-probe-fingerprints`` gives it the fingerprint of its probe as it is.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import load
from factmodel.model.loader import load_model
from factmodel.model.types import Probe
from factmodel.probes import GENERATED_HEADER, fingerprint, generate, render
from factmodel.probes.intake import intake, read_results
from factmodel.status import PROBE_CHANGED, status
from tests import test_status_measurement as layer_model
from tests.adapters.helpers import PG_DSN, needs_pg
from tests.model.helpers import dump
from tests.probes.helpers import DDL, ROWS, build_model, create_sqlite

runner = CliRunner()
ROOT = Path(__file__).resolve().parents[2]
CHINOOK = ROOT / "examples" / "chinook"
DAY = "2026-10-23"
JOIN = "join-match-order-to-customer"
RULE = "current-row-ties-customer-version"
VALUES = "value-set-customer-email-hash"
KEY = "key-duplicates-customer"


def _cli(*args: str, code: int = 0) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == code, result.output
    return result.output


def _edit(root: Path, entity: str, change: Callable[[dict[str, Any]], None]) -> None:
    path = root / "physical" / "entities" / f"{entity}.yaml"
    doc = load(path).data
    change(doc)
    path.write_text(dump(doc), encoding="utf-8")


def _domain(doc: dict[str, Any], values: list[str]) -> None:
    next(f for f in doc["fields"] if f["name"] == "EmailHash")["values"] = values


def _db(path: Path) -> str:
    """The shop rows without the order of a missing customer and without the tied version, so
    every probe is in range and its result is cited."""
    url = create_sqlite(path)
    with sqlite3.connect(path) as conn:
        conn.execute('DELETE FROM "Order" WHERE "OrderId" = 15')
        conn.execute('DELETE FROM "CustomerVersion" WHERE "VersionId" = 3')
    return url


def _measured(tmp_path: Path, quality: str = "representative") -> Path:
    """The shop model with a declared domain, its probes run on SQLite and taken in."""
    root = build_model(tmp_path)
    _edit(root, "customer", lambda d: _domain(d, ["h1", "h2", "h5"]))
    _cli("probe", "generate", "--root", str(root))
    os.environ["FACT_TEST_SHOP_DSN"] = _db(tmp_path / "shop.db")
    try:
        _cli("probe", "run", "--root", str(root), "--source", "shop", "--date", DAY)
    finally:
        del os.environ["FACT_TEST_SHOP_DSN"]
    results = root / "probes" / "results" / f"shop@{DAY}.jsonl"
    text = results.read_text(encoding="utf-8").replace('"unknown"', f'"{quality}"', 1)
    results.write_text(text, encoding="utf-8")
    intake(root, results)
    return root


def _prints(root: Path) -> dict[str, str]:
    return {pid: fingerprint(p) for pid, p in load_model(root).probes.items()}


def _codes(root: Path) -> list[tuple[str, str]]:
    return [(s.name, i.code) for s in run_gate(root).stages for i in s.issues]


# --- the fingerprint ---------------------------------------------------------------------


def test_a_result_line_and_its_record_name_the_fingerprint_of_the_probe(tmp_path: Path) -> None:
    root = _measured(tmp_path)
    prints = _prints(root)
    _, rows = read_results(root / "probes" / "results" / f"shop@{DAY}.jsonl")
    assert {r["probe"]: r["probe_fingerprint"] for r in rows} == prints
    model = load_model(root)
    records = {r.probe: r.probe_fingerprint for r in model.evidence.values() if r.probe}
    assert records == prints
    assert all(p.startswith("sha256:") and len(p) == 71 for p in prints.values())
    # the long value stays on its own line of the file
    text = (root / "evidence" / "probes" / f"{JOIN}@{DAY}.yaml").read_text(encoding="utf-8")
    assert f"  probe_fingerprint: {prints[JOIN]}\n" in text


def test_a_probe_generated_again_keeps_its_fingerprint_and_its_evidence(tmp_path: Path) -> None:
    root = _measured(tmp_path)
    before = _prints(root)
    for path in (root / "probes").glob("*.yaml"):
        path.unlink()
    assert "0 written" not in _cli("probe", "generate", "--root", str(root))
    assert _prints(root) == before
    assert status(root).no_fingerprint == []
    assert ("evidence", "probe_changed") not in _codes(root)
    assert "0 written" in _cli("probe", "generate", "--root", str(root))


@pytest.mark.parametrize("dialect", ["sqlite", "postgres", "duckdb"])
def test_the_fingerprint_is_the_same_in_every_dialect(tmp_path: Path, dialect: str) -> None:
    """The probes of one model generated for SQLite, PostgreSQL and DuckDB have one fingerprint
    each, and so has a probe rendered for another dialect."""
    root = build_model(tmp_path)
    _edit(root, "customer", lambda d: _domain(d, ["h1", "h2"]))
    model = load_model(root)
    home = {
        doc["id"]: fingerprint(Probe.model_validate(doc))
        for doc in generate(model.entities, model.sources, {"shop": "sqlite"})[0]
    }
    assert len(home) == 11
    docs, _ = generate(model.entities, model.sources, {"shop": dialect})
    assert {doc["id"]: fingerprint(Probe.model_validate(doc)) for doc in docs} == home
    for doc in generate(model.entities, model.sources, {"shop": "sqlite"})[0]:
        probe = Probe.model_validate(doc)
        there = probe.model_copy(update={"sql": render(probe, dialect), "dialect": dialect})
        assert fingerprint(there) == home[probe.id]


@pytest.mark.parametrize("example", ["chinook", "qcew", "tpch"])
def test_every_probe_of_the_examples_has_one_fingerprint_in_the_three_dialects(
    example: str,
) -> None:
    for probe in load_model(ROOT / "examples" / example).probes.values():
        for dialect in ("sqlite", "postgres", "duckdb"):
            sql = render(probe, dialect)
            if sql is not None:
                there = probe.model_copy(update={"sql": sql, "dialect": dialect})
                assert fingerprint(there) == fingerprint(probe), (probe.id, dialect)


def test_a_probe_written_by_hand_is_fingerprinted_the_same_way(tmp_path: Path) -> None:
    """The layout of the SQL, a comment in the file and the note change nothing; another
    query or another bound does."""
    root = _measured(tmp_path)
    path = root / "probes" / f"{KEY}.yaml"
    generated = _prints(root)[KEY]
    doc = load(path).data
    by_hand = dict(doc, note="Kept by hand.")
    by_hand["sql"] = doc["sql"].replace("SELECT", "select\n  ").replace(" FROM ", "\nfrom ")
    assert by_hand["sql"] != doc["sql"]
    path.write_text("# kept by hand\n" + dump(by_hand), encoding="utf-8")
    assert not path.read_text(encoding="utf-8").startswith(GENERATED_HEADER)
    assert _prints(root)[KEY] == generated
    assert status(root).no_fingerprint == [] and ("evidence", "probe_changed") not in _codes(root)
    # the person changes what the probe counts: the record is of another query
    by_hand["sql"] = doc["sql"].replace("> 1", "> 2")
    path.write_text("# kept by hand\n" + dump(by_hand), encoding="utf-8")
    assert _prints(root)[KEY] != generated
    assert ("evidence", "probe_changed") in _codes(root)
    # and so does another bound on the same query
    by_hand["sql"] = doc["sql"]
    by_hand["expected"] = {"duplicate_keys": {"max": 3}}
    path.write_text("# kept by hand\n" + dump(by_hand), encoding="utf-8")
    assert _prints(root)[KEY] != generated


def test_sql_that_does_not_parse_is_fingerprinted_as_text() -> None:
    probe = Probe.model_validate(
        {
            "kind": "probe",
            "id": "by-hand",
            "probe_kind": "row_count",
            "fact": "customer",
            "dialect": "sqlite",
            "sql": "SELECT COUNT(*) AS row_count FROM (((",
        }
    )
    spaced = probe.model_copy(update={"sql": "SELECT  COUNT(*)  AS row_count\nFROM ((("})
    other = probe.model_copy(update={"sql": "SELECT COUNT(*) AS row_count FROM (("})
    assert fingerprint(probe) == fingerprint(spaced) != fingerprint(other)


# --- a changed fact ----------------------------------------------------------------------


def _join(doc: dict[str, Any]) -> None:
    doc["relationships"][0]["join"] = "order.CustomerId = customer.CustomerId AND order.OrderId > 0"


def _rule(doc: dict[str, Any]) -> None:
    doc["keys"]["current_row_rule"] = '"IsCurrent" = 1 AND "VersionId" > 0'


def _bound(doc: dict[str, Any]) -> None:
    doc["relationships"][0]["expected"] = {
        "orphans_left": 1,
        "reason": "One order of the fixture names a customer that was removed.",
    }


@pytest.mark.parametrize(
    ("entity", "change", "probe"),
    [
        ("order", _join, JOIN),
        ("customer_version", _rule, RULE),
        ("customer", lambda d: _domain(d, ["h1", "h2", "h5", "h9"]), VALUES),
        ("order", _bound, JOIN),
    ],
    ids=["join", "current-row rule", "values list", "expected bound"],
)
def test_a_changed_fact_leaves_the_old_result_behind(
    tmp_path: Path, entity: str, change: Callable[[dict[str, Any]], None], probe: str
) -> None:
    root = _measured(tmp_path)
    before = _prints(root)
    assert ("evidence", "probe_changed") not in _codes(root)
    _edit(root, entity, change)
    _cli("probe", "generate", "--root", str(root))
    after = _prints(root)
    assert probe in {pid for pid in before if before[pid] != after[pid]}
    # the record is kept, and the gate fails the fact that cites it
    record = load_model(root).evidence[f"ev-{probe}-{DAY}"]
    assert record.probe_fingerprint == before[probe] and record.status == "confirmed"
    issues = [i for s in run_gate(root).stages for i in s.issues if i.code == "probe_changed"]
    issue = next(i for i in issues if f"probe {probe} " in i.message)
    assert issue.stage == "evidence" and issue.file == f"physical/entities/{entity}.yaml"
    assert f"evidence ev-{probe}-{DAY} was measured by probe {probe} before the probe" in (
        issue.message
    )
    assert issue.hint is not None and issue.hint.startswith("run the probe again")
    # a result of the probe as it is now, cited beside the old one, ends the failure
    os.environ["FACT_TEST_SHOP_DSN"] = _db(tmp_path / "shop2.db")
    try:
        _cli("probe", "run", "--root", str(root), "--source", "shop", "--date", "2026-10-24")
    finally:
        del os.environ["FACT_TEST_SHOP_DSN"]
    intake(root, root / "probes" / "results" / "shop@2026-10-24.jsonl")
    model = load_model(root)
    assert model.evidence[f"ev-{probe}-2026-10-24"].probe_fingerprint == after[probe]
    assert f"ev-{probe}-{DAY}" in model.evidence
    assert ("evidence", "probe_changed") not in _codes(root)


def test_removing_the_citation_ends_the_failure(tmp_path: Path) -> None:
    root = _measured(tmp_path)
    _edit(root, "order", _join)
    _cli("probe", "generate", "--root", str(root))
    assert ("evidence", "probe_changed") in _codes(root)

    def uncite(doc: dict[str, Any]) -> None:
        doc["relationships"][0]["evidence"].remove(f"ev-{JOIN}-{DAY}")

    _edit(root, "order", uncite)
    assert ("evidence", "probe_changed") not in _codes(root)
    assert f"ev-{JOIN}-{DAY}" in load_model(root).evidence


def test_a_retracted_record_of_a_changed_probe_is_not_judged(tmp_path: Path) -> None:
    root = _measured(tmp_path)
    _edit(root, "order", _join)
    _cli("probe", "generate", "--root", str(root))
    path = root / "evidence" / "probes" / f"{JOIN}@{DAY}.yaml"
    doc = load(path).data
    doc["records"][0].update(
        status="retracted", named_error="Measured on another join.", superseded_by="ev-catalog"
    )
    path.write_text(dump(doc), encoding="utf-8")
    assert ("evidence", "probe_changed") not in _codes(root)


# --- the reproduction of the report on the Chinook example ---------------------------------


def test_a_changed_join_in_chinook_is_not_run_and_fails_the_evidence_stage(
    tmp_path: Path,
) -> None:
    root = tmp_path / "chinook"
    shutil.copytree(CHINOOK, root, ignore=shutil.ignore_patterns("out"))
    assert status(root).layers[0].count("measured") == 19
    path = root / "physical" / "entities" / "invoice_line.yaml"
    text = path.read_text(encoding="utf-8")
    old, new = "invoice_line.TrackId = track.TrackId", "invoice_line.InvoiceLineId = track.TrackId"
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")
    assert "56 probes, 1 written" in _cli("probe", "generate", "--root", str(root))
    out = _cli("status", "--root", str(root))
    assert f"    not run: join invoice_line.to-track ({PROBE_CHANGED})\n" in out
    assert "measured 17, " in out and "not run 1, " in out
    check = _cli("check", "--root", str(root), code=1)
    line = next(ln for ln in check.splitlines() if "[probe_changed]" in ln)
    assert "FAIL  evidence (1)" in check
    assert "ev-join-match-invoice-line-to-track-2026-10-23 was measured by probe" in line
    assert "(fix: run the probe again and take its result in with fact probe intake" in line
    # the join table no longer shows the counts of the old join
    _cli("project", "--root", str(root))
    table = (root / "semantic" / "customer-purchases" / "generated" / "joins.tsv").read_text()
    row = next(ln for ln in table.splitlines() if ln.startswith("invoice_line.to-track\t"))
    assert row.endswith("not measured\tnot measured\tnot measured")


# --- fact status ---------------------------------------------------------------------------


def _layer_measured(tmp_path: Path) -> Path:
    root = layer_model._model(tmp_path)
    layer_model._generate(root)
    return root


def _record(root: Path, probe: str, day: str, **extra: Any) -> None:
    record = {
        "id": f"ev-{day}",
        "source": "stats-db",
        "pin": f"sqlite:stats@{day}",
        "measurement": {"duplicate_keys": 0, "rows_read": 4},
        "status": "confirmed",
        "read_on": day,
        "probe": probe,
        "environment": "local",
        "data_quality": "representative",
        **extra,
    }
    (root / "evidence" / f"by-hand-{day}.yaml").write_text(
        json.dumps({"kind": "evidence", "records": [record]}), encoding="utf-8"
    )


def test_status_reads_only_the_records_of_the_probe_as_it_is(tmp_path: Path) -> None:
    root = _layer_measured(tmp_path)
    probe = "key-duplicates-areas"
    key = ("key", "areas(area_code)")
    now = _prints(root)[probe]
    other = "sha256:" + "0" * 64
    assert layer_model._classes(root)[key] == "not run"
    assert "(the probe changed" not in layer_model._cli("status", "--root", str(root))
    # a record of another query is no record of the probe: not run, and status says why
    _record(root, probe, "2026-12-02", probe_fingerprint=other)
    assert layer_model._classes(root)[key] == "not run"
    out = layer_model._cli("status", "--root", str(root))
    assert f"    not run: key areas(area_code) ({PROBE_CHANGED})\n" in out
    assert "probe records without a probe fingerprint: 0\n" in out
    # an older record made by the probe as it is now is its newest record
    _record(root, probe, "2026-12-01", probe_fingerprint=now)
    assert layer_model._classes(root)[key] == "measured"
    assert PROBE_CHANGED not in layer_model._cli("status", "--root", str(root))


def test_a_record_without_a_fingerprint_keeps_its_standing_and_is_counted(tmp_path: Path) -> None:
    root = _layer_measured(tmp_path)
    _record(root, "key-duplicates-areas", "2026-12-01")
    assert layer_model._classes(root)[("key", "areas(area_code)")] == "measured"
    assert status(root).no_fingerprint == ["ev-2026-12-01"]
    out = layer_model._cli("status", "--root", str(root))
    assert "probe records without a probe fingerprint: 1\n" in out
    assert (
        "  - run the probes of 1 records again, or run fact migrate --stamp-probe-fingerprints "
        "to state that each was made by its probe as the probe is now\n"
    ) in out
    assert ("evidence", "probe_changed") not in _codes(root)
    # only the newest record of a probe is counted
    _record(
        root,
        "key-duplicates-areas",
        "2026-12-02",
        probe_fingerprint=_prints(root)["key-duplicates-areas"],
    )
    assert status(root).no_fingerprint == []


# --- fact probe intake ---------------------------------------------------------------------


def _results(root: Path, lines: list[dict[str, Any]], day: str = "2026-10-24") -> Path:
    header = {
        "source": "shop",
        "pin": f"sqlite:shop@{day}",
        "environment": "prod",
        "data_quality": "representative",
        "ran_on": day,
    }
    path = root / "probes" / "results" / f"by-hand@{day}.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in [header, *lines]), encoding="utf-8")
    return path


def test_intake_rejects_a_result_made_by_another_version_of_the_probe(tmp_path: Path) -> None:
    root = _measured(tmp_path)
    measurement = {"duplicate_keys": 0, "rows_read": 5}
    stale = {"probe": KEY, "probe_fingerprint": "sha256:" + "1" * 64, "measurement": measurement}
    out = intake(root, _results(root, [stale]))
    assert out.confirmed == [] and out.written == []
    assert out.rejected == [
        f"{KEY}: the probe changed since this result was made; render or run the probe again"
    ]
    assert not (root / "evidence" / "probes" / f"{KEY}@2026-10-24.yaml").exists()
    text = _cli("probe", "intake", "--root", str(root), str(_results(root, [stale])))
    assert text.splitlines()[0] == (
        "0 in range, 0 out of range, 0 failed, 1 rejected; 0 files written"
    )


def test_intake_takes_a_result_without_a_fingerprint_and_says_so(tmp_path: Path) -> None:
    """An older script or a runner written by hand: the record holds no fingerprint. It is not
    given the fingerprint of the probe as it is now, for nothing says that probe made it."""
    root = _measured(tmp_path)
    _strip(root)
    line = {"probe": KEY, "measurement": {"duplicate_keys": 0, "rows_read": 5}}
    results = _results(root, [line])
    text = _cli("probe", "intake", "--root", str(root), str(results))
    assert (
        text.splitlines()[0] == "1 in range, 0 out of range, 0 failed, 0 rejected; 2 files written"
    )
    assert text.splitlines()[1].startswith("1 without a probe fingerprint: ")
    record = load_model(root).evidence[f"ev-{KEY}-2026-10-24"]
    assert record.probe_fingerprint is None and record.status == "confirmed"
    assert f"ev-{KEY}-2026-10-24" in status(root).no_fingerprint
    assert len(status(root).no_fingerprint) == 11
    # a second intake of the same file writes nothing
    assert intake(root, results).written == []


def test_intake_rejects_a_result_without_a_fingerprint_once_the_probe_has_one(
    tmp_path: Path,
) -> None:
    """An older script run after the model's records name fingerprints: its lines would
    replace or outrank results that say which query made them."""
    root = _measured(tmp_path)
    kept = (root / "evidence" / "probes" / f"{KEY}@{DAY}.yaml").read_text(encoding="utf-8")
    line = {"probe": KEY, "measurement": {"duplicate_keys": 0, "rows_read": 5}}
    for day in (DAY, "2026-10-24"):
        out = intake(root, _results(root, [line], day))
        assert out.written == [] and out.confirmed == [] and out.no_fingerprint == []
        assert out.rejected == [
            f"{KEY}: the result names no probe fingerprint and the model holds one that does; "
            "render or run the probe again with this version"
        ]
    assert (root / "evidence" / "probes" / f"{KEY}@{DAY}.yaml").read_text("utf-8") == kept
    assert not (root / "evidence" / "probes" / f"{KEY}@2026-10-24.yaml").exists()


def test_the_rendered_script_prints_the_fingerprint_of_each_probe(tmp_path: Path) -> None:
    root = _measured(tmp_path)
    _cli("probe", "render", "--root", str(root), "--dialect", "sqlite")
    script = root / "probes" / "scripts" / "shop.sqlite.sh"
    prints = _prints(root)
    text = script.read_text(encoding="utf-8")
    assert all(f"run_probe '{pid}' {fp} '" in text for pid, fp in prints.items())
    if shutil.which("sqlite3") is None or shutil.which("bash") is None:
        pytest.skip("needs bash and the sqlite3 shell")
    env = {
        **os.environ,
        "SQLITE_DB": str(tmp_path / "shop.db"),
        "PIN": "sqlite:shop@2026-10-25",
        "RAN_ON": "2026-10-25",
        "DATA_QUALITY": "representative",
    }
    done = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    results = tmp_path / "from-script.jsonl"
    results.write_text(done.stdout, encoding="utf-8")
    _, rows = read_results(results)
    assert {r["probe"]: r["probe_fingerprint"] for r in rows} == prints
    out = intake(root, results)
    assert out.rejected == [] and out.no_fingerprint == []
    # the script of the probes as they were is refused after a probe changes
    _edit(root, "order", _join)
    _cli("probe", "generate", "--root", str(root))
    late = intake(root, results)
    assert [r.partition(":")[0] for r in late.rejected] == [JOIN]


@needs_pg
@pytest.mark.skipif(shutil.which("psql") is None, reason="psql not installed")
def test_a_script_run_on_postgres_names_the_same_fingerprints(tmp_path: Path) -> None:
    """The probes are held in the SQLite dialect and rendered for PostgreSQL: each line of the
    script run through psql names the fingerprint of the probe file, and intake takes it."""
    from sqlalchemy import create_engine, text

    assert PG_DSN is not None
    schema = f"f_{uuid.uuid4().hex[:8]}"
    engine = create_engine(PG_DSN)
    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        conn.execute(text(f'SET search_path TO "{schema}"'))
        for statement in [*filter(str.strip, DDL.split(";")), *ROWS]:
            conn.execute(text(statement))
    try:
        root = _measured(tmp_path)
        prints = _prints(root)
        _cli("probe", "render", "--root", str(root), "--dialect", "postgres")
        env = {
            **os.environ,
            "FACT_PG_DSN": f"{PG_DSN}?options=-csearch_path%3D{schema}",
            "PIN": "postgres:shop@2026-10-26",
            "RAN_ON": "2026-10-26",
            "DATA_QUALITY": "representative",
        }
        script = root / "probes" / "scripts" / "shop.postgres.sh"
        done = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        results = tmp_path / "from-psql.jsonl"
        results.write_text(done.stdout, encoding="utf-8")
        _, rows = read_results(results)
        assert {r["probe"]: r["probe_fingerprint"] for r in rows} == prints
        assert all("measurement" in r for r in rows)
        out = intake(root, results)
        assert out.rejected == [] and out.no_fingerprint == [] and len(out.written) > 11
        records = load_model(root).evidence
        assert records[f"ev-{KEY}-2026-10-26"].probe_fingerprint == prints[KEY]
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()


# --- fact migrate --------------------------------------------------------------------------


def _strip(root: Path) -> list[str]:
    """Take the fingerprint out of every probe record, as a model from before D-033 holds
    them, and return the record IDs."""
    ids = []
    for path in sorted((root / "evidence" / "probes").glob("*.yaml")):
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        path.write_text(
            "".join(ln for ln in lines if "probe_fingerprint:" not in ln), encoding="utf-8"
        )
        ids.append(load(path).data["records"][0]["id"])
    return ids


def test_migrate_counts_the_records_without_a_fingerprint_and_stamps_them(tmp_path: Path) -> None:
    root = _measured(tmp_path)
    kept = {p: p.read_text(encoding="utf-8") for p in (root / "evidence" / "probes").iterdir()}
    ids = _strip(root)
    assert len(ids) == 11 and status(root).no_fingerprint == sorted(ids)
    out = _cli("migrate", "--root", str(root))
    assert "probe records without a probe fingerprint (D-033): 11; " in out
    assert "fact migrate --stamp-probe-fingerprints" in out
    # the report writes nothing
    assert status(root).no_fingerprint == sorted(ids)
    out = _cli("migrate", "--root", str(root), "--stamp-probe-fingerprints")
    assert out.splitlines()[0] == "11 probe records stamped with the fingerprint of its probe"
    assert [ln.strip() for ln in out.splitlines()[1:12]] == sorted(ids)
    assert "probe records without a probe fingerprint" not in out
    # each file is as intake wrote it: one line more, nothing else
    assert {p: p.read_text(encoding="utf-8") for p in kept} == kept
    assert status(root).no_fingerprint == []
    again = _cli("migrate", "--root", str(root), "--stamp-probe-fingerprints")
    assert again.splitlines()[0] == "0 probe records stamped with the fingerprint of its probe"
    assert "not stamped" not in again
    # from now on a change to the probe is seen
    _edit(root, "order", _join)
    _cli("probe", "generate", "--root", str(root))
    assert ("evidence", "probe_changed") in _codes(root)


def test_migrate_stamps_only_the_newest_record_of_a_probe(tmp_path: Path) -> None:
    root = _measured(tmp_path)
    _strip(root)
    older = root / "evidence" / "probes" / f"{KEY}@2026-10-01.yaml"
    doc = load(root / "evidence" / "probes" / f"{KEY}@{DAY}.yaml").data
    doc["records"][0].update(id=f"ev-{KEY}-2026-10-01", read_on="2026-10-01")
    older.write_text(dump(doc), encoding="utf-8")
    before = older.read_text(encoding="utf-8")
    _cli("migrate", "--root", str(root), "--stamp-probe-fingerprints")
    model = load_model(root)
    assert model.evidence[f"ev-{KEY}-{DAY}"].probe_fingerprint == _prints(root)[KEY]
    assert model.evidence[f"ev-{KEY}-2026-10-01"].probe_fingerprint is None
    assert older.read_text(encoding="utf-8") == before


def test_an_unchanged_model_from_before_passes_until_it_is_stamped(tmp_path: Path) -> None:
    """Without a fingerprint a change to the probe is not seen: the standing a record had
    before D-033. The count in fact status is what says so."""
    root = _measured(tmp_path)
    _strip(root)
    _edit(root, "order", _join)
    _cli("probe", "generate", "--root", str(root))
    assert ("evidence", "probe_changed") not in _codes(root)
    assert len(status(root).no_fingerprint) == 11


def test_migrate_stamps_a_record_that_sits_in_an_entity_file(tmp_path: Path) -> None:
    root = _measured(tmp_path)
    path = root / "evidence" / "probes" / f"{KEY}@{DAY}.yaml"
    record = load(path).data["records"][0]
    del record["probe_fingerprint"]
    path.unlink()

    def inline(doc: dict[str, Any]) -> None:
        doc["records"] = [record]

    _edit(root, "customer", inline)
    assert ("schema", "schema") not in _codes(root)
    assert status(root).no_fingerprint == [record["id"]]
    out = _cli("migrate", "--root", str(root), "--stamp-probe-fingerprints")
    assert out.splitlines()[:2] == [
        "1 probe record stamped with the fingerprint of its probe",
        f"  {record['id']}",
    ]
    assert "not stamped" not in out
    assert load_model(root).evidence[record["id"]].probe_fingerprint == _prints(root)[KEY]
    assert status(root).no_fingerprint == []


def test_migrate_stamps_nothing_in_a_model_that_does_not_validate(tmp_path: Path) -> None:
    root = _measured(tmp_path)
    _strip(root)
    config = root / "factmodel.yaml"
    config.write_text(config.read_text(encoding="utf-8") + "no_such_key: 1\n", encoding="utf-8")
    kept = {p: p.read_text(encoding="utf-8") for p in (root / "evidence" / "probes").iterdir()}
    result = runner.invoke(app, ["migrate", "--root", str(root), "--stamp-probe-fingerprints"])
    assert result.exit_code == 1
    assert "nothing stamped: 1 file(s) do not validate, factmodel.yaml" in result.output
    assert {p: p.read_text(encoding="utf-8") for p in kept} == kept


# --- a model with history: an older record without a fingerprint ---------------------------


def _with_history(tmp_path: Path) -> Path:
    """A model from before D-033 whose probes were then run again on another day: each probe
    has a record without a fingerprint and a newer one with it, and the fact cites both."""
    root = _measured(tmp_path)
    for path in sorted((root / "evidence" / "probes").glob("*.yaml")):
        doc = load(path).data
        old = dict(doc["records"][0], id=doc["records"][0]["id"][:-10] + "2026-09-01")
        old["read_on"] = "2026-09-01"
        del old["probe_fingerprint"]
        name = path.name.replace(DAY, "2026-09-01")
        (path.parent / name).write_text(dump({"kind": "evidence", "records": [old]}), "utf-8")

    def cite(doc: dict[str, Any]) -> None:
        doc["relationships"][0]["evidence"].append(f"ev-{JOIN}-2026-09-01")

    _edit(root, "order", cite)
    return root


def test_an_older_record_without_a_fingerprint_does_not_stand_in(tmp_path: Path) -> None:
    root = _with_history(tmp_path)
    old, new = f"ev-{JOIN}-2026-09-01", f"ev-{JOIN}-{DAY}"
    assert status(root).no_fingerprint == [] and ("evidence", "probe_changed") not in _codes(root)
    _edit(root, "order", _join)
    _cli("probe", "generate", "--root", str(root))
    model = load_model(root)
    # neither record is a result of the probe as it is now
    from factmodel.probes import results_of
    from factmodel.status import _changed, _newest

    mine = [r for r in model.evidence.values() if r.probe == JOIN]
    assert {r.id for r in mine} == {old, new}
    assert results_of(model.probes[JOIN], mine) == []
    assert JOIN not in _newest(model) and JOIN in _changed(model, model.probes)
    assert status(root).no_fingerprint == []
    assert "0 probe records stamped" in _cli(
        "migrate", "--root", str(root), "--stamp-probe-fingerprints"
    )
    # the gate names both, and taking the newer citation out does not end the failure
    messages = [
        i.message for s in run_gate(root).stages for i in s.issues if i.code == "probe_changed"
    ]
    assert any(
        m.startswith(f"evidence {new} was measured by probe {JOIN} before") for m in messages
    )
    assert any(m.startswith(f"evidence {old} names no fingerprint and probe") for m in messages)

    def uncite(doc: dict[str, Any]) -> None:
        doc["relationships"][0]["evidence"].remove(new)

    _edit(root, "order", uncite)
    messages = [
        i.message for s in run_gate(root).stages for i in s.issues if i.code == "probe_changed"
    ]
    assert [m.partition(" names ")[0] for m in messages if JOIN in m] == [f"evidence {old}"]


def test_status_says_not_run_for_a_changed_probe_with_history(tmp_path: Path) -> None:
    root = _layer_measured(tmp_path)
    probe, key = "key-duplicates-areas", ("key", "areas(area_code)")
    _record(root, probe, "2026-12-01")
    assert layer_model._classes(root)[key] == "measured"
    _record(root, probe, "2026-12-02", probe_fingerprint="sha256:" + "0" * 64)
    assert layer_model._classes(root)[key] == "not run"
    out = layer_model._cli("status", "--root", str(root))
    assert f"    not run: key areas(area_code) ({PROBE_CHANGED})\n" in out
    assert "probe records without a probe fingerprint: 0\n" in out
    # a newer record without a fingerprint does not stand either, once one names one
    _record(root, probe, "2026-12-03")
    assert layer_model._classes(root)[key] == "not run"
    assert status(root).no_fingerprint == []


def test_a_record_without_a_fingerprint_stands_beside_a_newer_current_one(tmp_path: Path) -> None:
    """History is kept: the old citation beside a result of the probe as it is passes."""
    root = _with_history(tmp_path)
    assert ("evidence", "probe_changed") not in _codes(root)
    model = load_model(root)
    from factmodel.probes import results_of

    mine = [r for r in model.evidence.values() if r.probe == JOIN]
    assert [r.id for r in results_of(model.probes[JOIN], mine)] == [f"ev-{JOIN}-{DAY}"]


# --- the schema ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value", ["sha256:abc", "md5:" + "0" * 64, "sha256:" + "G" * 64, "0" * 64, 7]
)
def test_a_fingerprint_of_another_form_fails_the_schema(tmp_path: Path, value: Any) -> None:
    root = _measured(tmp_path)
    path = root / "evidence" / "probes" / f"{KEY}@{DAY}.yaml"
    doc = load(path).data
    doc["records"][0]["probe_fingerprint"] = value
    path.write_text(dump(doc), encoding="utf-8")
    assert ("schema", "schema") in _codes(root)


def test_a_fingerprint_needs_the_probe_it_names(tmp_path: Path) -> None:
    root = _measured(tmp_path)
    path = root / "evidence" / "catalog.yaml"
    doc = load(path).data
    doc["records"][0]["probe_fingerprint"] = "sha256:" + "0" * 64
    path.write_text(dump(doc), encoding="utf-8")
    assert ("schema", "schema") in _codes(root)
