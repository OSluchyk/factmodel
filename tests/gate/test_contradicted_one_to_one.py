"""A join declared ``one_to_one`` whose own counts contradict it (D-074).

``one_to_one`` promises at most one source row for a target row. The checks of a repeated row
(D-029, D-060, D-064) believe it, and no probe measures it. The ``join_match`` record of the
relationship counts both ends: more matched source rows than matched target rows force a target
row that meets two source rows.

The Chinook copy is the one of the issue: ``invoice_line.to-invoice`` declared ``one_to_one``, and
a corpus item that adds ``invoice.Total`` up over the invoice lines. 1893 lines meet 630 invoices.
"""

import itertools
import shutil
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel import migrate
from factmodel.cli import app
from factmodel.core.one_to_one import source_side
from factmodel.equivalence import harness
from factmodel.gate.runner import run_gate
from factmodel.model.loader import LoadIssue, load_model
from factmodel.model.types import Probe
from factmodel.probes import build, fingerprint, generate, metrics
from factmodel.probes.intake import in_range
from tests.equivalence.test_repeated_reference import LAYER, ROOT, _run, chinook
from tests.gate.test_roles_of_an_entity import _with_roles

CODE = "contradicted_one_to_one"
JOIN = "invoice_line.to-invoice"
LINE = "physical/entities/invoice_line.yaml"
TRACK = "physical/entities/track.yaml"
LAYER_FILE = f"semantic/{LAYER}/layer.yaml"
PROBE = "join-match-invoice-line-to-invoice"
RECORD = f"evidence/probes/{PROBE}@2026-10-23.yaml"
NEWER = f"evidence/probes/{PROBE}@2026-11-01.yaml"
BOTH = "1893 matched source rows and 630 matched target rows"
BLOCK = "relationships declared one_to_one"
runner = CliRunner()


def _edit(root: Path, rel: str, change: Callable[[dict[str, Any]], Any]) -> None:
    path = root / rel
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(doc)
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def _declare(root: Path, rel: str, key: str, **keys: Any) -> None:
    def change(doc: dict[str, Any]) -> None:
        next(r for r in doc["relationships"] if r["key"] == key).update(keys)

    _edit(root, rel, change)


def _counts(root: Path, *without: str, **counts: Any) -> None:
    """Write counts into the committed record, take some out, and derive the join table again."""

    def change(doc: dict[str, Any]) -> None:
        measured = doc["records"][0]["measurement"]
        measured.update(counts)
        for key in without:
            del measured[key]

    _edit(root, RECORD, change)
    _project(root)


def _project(root: Path) -> None:
    done = runner.invoke(app, ["project", "--root", str(root)])
    assert done.exit_code == 0, done.output


@pytest.fixture(scope="module")
def proven(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The copy with the wrong declaration, run and accepted: every item passes."""
    root, url = chinook(tmp_path_factory.mktemp("one-to-one"))
    _declare(root, LINE, "to-invoice", cardinality="one_to_one")
    _project(root)
    result = _run(root, url)
    assert result.proven() and {i.outcome for i in result.items} == {"pass"}
    harness.write(root, result)
    assert harness.accept(root, LAYER)
    return root


@pytest.fixture
def root(proven: Path, tmp_path: Path) -> Path:
    return Path(shutil.copytree(proven, tmp_path / "model"))


def _codes(root: Path) -> list[str]:
    return [i.code for s in run_gate(root).stages for i in s.issues]


def _issues(root: Path) -> list[LoadIssue]:
    (stage,) = run_gate(root, only="layers").stages
    return [i for i in stage.issues if i.code == CODE]


def _not_checked(root: Path) -> list[str]:
    return [str(n) for n in run_gate(root, only="layers").not_checked if "D-074" in str(n)]


def _status(root: Path) -> str:
    done = runner.invoke(app, ["status", "--root", str(root)])
    assert done.exit_code == 0, done.output
    return done.output


# --- the gate and fact migrate ---------------------------------------------------------------


def test_the_wrong_total_is_proven_and_only_this_code_stops_it(root: Path) -> None:
    (issue,) = _issues(root)
    assert issue.message == (
        f"layer '{LAYER}' reads '{JOIN}', declared one_to_one, and its join_match record counts "
        f"{BOTH}: a target row meets more than one source row"
    )
    line = (root / LAYER_FILE).read_text(encoding="utf-8").splitlines()[issue.line - 1]
    assert issue.file == LAYER_FILE and line == f"- {JOIN}"
    assert _codes(root) == [CODE]
    done = runner.invoke(app, ["check", "--root", str(root)])
    assert done.exit_code == 1 and done.output.rstrip().endswith("gate: fail")


def test_fact_migrate_names_the_layer_and_what_to_do(root: Path) -> None:
    report = migrate.report(root)
    assert report.one_to_one == (LAYER,) and report.unanswered == ()
    (line,) = [i for i in report.lines() if "D-074" in i]
    assert line.startswith(f"correct the cardinality (D-074): layer {LAYER} is reviewed")
    assert "State the cardinality the rows have" in line and "run the probe again" in line


@pytest.mark.parametrize("cardinality", ["many_to_one", "one_to_many", "many_to_many", "unknown"])
def test_no_other_cardinality_is_judged(root: Path, cardinality: str) -> None:
    _declare(root, LINE, "to-invoice", cardinality=cardinality)
    assert source_side(load_model(root), JOIN) is None
    assert _issues(root) == [] and _not_checked(root) == []
    assert BLOCK not in _status(root)
    assert migrate.report(root).one_to_one == ()


def test_stated_repeated_rows_are_no_exception(root: Path) -> None:
    """``expected.repeated_rows`` is about a source row that meets several target rows."""
    stated = {"repeated_rows": 5000, "reason": "Known."}
    _declare(root, LINE, "to-invoice", expected=stated)
    (issue,) = _issues(root)
    assert BOTH in str(issue.message)


# --- layers that are not reviewed, and joins no layer reads ----------------------------------


def test_a_draft_is_not_stopped_and_fact_status_names_the_join(root: Path) -> None:
    _edit(root, LAYER_FILE, lambda d: d.update(status="draft"))
    assert _codes(root) == []
    said = _status(root)
    assert f"  contradicted: {JOIN} (read by {LAYER} (draft)): {BOTH}\n" in said
    assert f"  - state the cardinality the rows of {JOIN} have" in said


def test_a_join_no_layer_reads_is_named_by_fact_status(root: Path) -> None:
    _declare(root, LINE, "to-invoice", cardinality="many_to_one")
    before = _codes(root)
    _declare(root, TRACK, "to-album", cardinality="one_to_one")
    assert CODE not in _codes(root) and len(_codes(root)) == len(before)
    side = source_side(load_model(root), "track.to-album")
    assert side is not None and side.contradicted
    assert f"  contradicted: track.to-album (read by no layer): {side.text}\n" in _status(root)


# --- which record ----------------------------------------------------------------------------


def _second(root: Path, **over: Any) -> None:
    """A record of the same probe on a later day, as the committed one but for ``over``."""
    doc = yaml.safe_load((root / RECORD).read_text(encoding="utf-8"))
    counts = over.pop("counts", {})
    doc["records"][0] |= {"id": f"ev-{PROBE}-2026-11-01", "read_on": "2026-11-01"} | over
    doc["records"][0]["measurement"] |= counts
    (root / NEWER).write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


@pytest.mark.parametrize("why", ["another query", "synthetic data"])
@pytest.mark.parametrize("older_contradicts", [True, False])
def test_the_record_that_speaks_is_read_and_not_the_newest(
    root: Path, why: str, older_contradicts: bool
) -> None:
    """The newer record is the result of another query (D-033), or is on data the model does not
    count beside one that is (D-039). The older one speaks, whichever of the two contradicts."""
    if why == "synthetic data":
        _edit(root, "factmodel.yaml", lambda d: d.update(treat_synthetic_as_representative=False))
        _edit(root, RECORD, lambda d: d["records"][0].update(data_quality="representative"))
        over: dict[str, Any] = {"status": "inferred", "data_quality": "synthetic"}
    else:
        over = {"probe_fingerprint": "sha256:" + "0" * 64}
    _second(root, counts={"source_rows": 630 if older_contradicts else 1893}, **over)
    if not older_contradicts:
        _counts(root, source_rows=630)
    assert bool(_issues(root)) is older_contradicts
    assert (f"contradicted: {JOIN}" in _status(root)) is older_contradicts


def test_a_newer_record_that_stands_speaks(root: Path) -> None:
    _second(root, counts={"source_rows": 630})
    assert _issues(root) == []


# --- counts that cannot be compared ----------------------------------------------------------


def _no_record(root: Path) -> None:
    _edit(root, RECORD, lambda d: d["records"][0].update(probe_fingerprint="sha256:" + "0" * 64))


UNKNOWN: dict[str, tuple[Callable[[Path], None], str]] = {
    "contradict each other": (
        lambda root: _counts(root, orphans_left=2000),
        "contradict each other (orphans_left is 2000, above source_rows, 1893)",
    ),
    "no record that speaks": (_no_record, "no result of its join_match probe stands"),
    "no target row read": (lambda root: _counts(root, target_rows=0), "read no target row"),
    **{
        f"no {key}": (lambda root, key=key: _counts(root, key), f"holds no usable {key}")  # type: ignore[misc]
        for key in build.JOIN_COUNTS
    },
}


@pytest.mark.parametrize("case", UNKNOWN)
def test_counts_that_cannot_be_compared_are_named_and_stop_nothing(root: Path, case: str) -> None:
    change, why = UNKNOWN[case]
    change(root)
    assert CODE not in _codes(root)
    (line,) = _not_checked(root)
    assert repr(JOIN) in line and why in line
    (said,) = [i for i in _status(root).splitlines() if "source side not compared" in i]
    assert f"{JOIN} (read by {LAYER} (reviewed))" in said and why in said


def test_contradictory_counts_leave_the_gate_green_and_the_join_not_run(root: Path) -> None:
    _counts(root, orphans_left=2000)
    assert _codes(root) == []
    assert (
        f"    not run: join {JOIN} (the counts of its record contradict each other)\n"
        in _status(root)
    )


def test_a_join_of_no_layer_that_cannot_be_compared_is_not_named(root: Path) -> None:
    _counts(root, source_rows=630)
    _declare(root, TRACK, "to-album", cardinality="one_to_one")
    record = "evidence/probes/join-match-track-to-album@2026-10-23.yaml"
    _edit(root, record, lambda d: d["records"][0]["measurement"].update(target_rows=0))
    side = source_side(load_model(root), "track.to-album")
    assert side is not None and side.unknown is not None
    assert BLOCK not in _status(root)


@pytest.mark.parametrize("rows", [630, 600])
def test_equal_or_fewer_source_rows_are_no_contradiction(root: Path, rows: int) -> None:
    _counts(root, source_rows=rows)
    assert _codes(root) == [] and _not_checked(root) == []
    assert BLOCK not in _status(root)


def test_the_rows_without_a_partner_are_taken_off_both_ends(root: Path) -> None:
    """700 of 1000 source rows meet 700 of 800 target rows; one source row more is one too many."""
    counts = {"source_rows": 1000, "orphans_left": 300, "target_rows": 800, "orphans_right": 100}
    _counts(root, **counts)
    assert _issues(root) == []
    _counts(root, orphans_left=299)
    (issue,) = _issues(root)
    assert "701 matched source rows and 700 matched target rows" in str(issue.message)


# --- a layer that reads an entity in roles ---------------------------------------------------


def test_a_join_to_a_role_is_judged_by_its_relationship(tmp_path: Path) -> None:
    root = _with_roles(tmp_path)
    _edit(root, "semantic/visits/layer.yaml", lambda d: d.update(status="reviewed"))
    _declare(root, "physical/entities/visit.yaml", "to-version", cardinality="one_to_one")
    done = runner.invoke(app, ["probe", "generate", "--root", str(root)])
    assert done.exit_code == 0, done.output
    assert "'visit.to-version'" in _not_checked(root)[0]
    model = load_model(root)
    probe = next(
        p
        for p in model.probes.values()
        if (p.probe_kind, p.fact) == ("join_match", "visit.to-version")
    )
    record = {
        "id": "ev-roles",
        "source": next(iter(model.sources)),
        "pin": "clinic@1",
        "measurement": {"source_rows": 9, "orphans_left": 0, "orphans_right": 0, "target_rows": 3},
        "status": "inferred",
        "read_on": "2026-12-01",
        "probe": probe.id,
        "probe_fingerprint": fingerprint(probe),
        "environment": "local",
        "data_quality": "synthetic",
    }
    path = root / "evidence" / "roles.yaml"
    path.write_text(yaml.safe_dump({"kind": "evidence", "records": [record]}), encoding="utf-8")
    (issue,) = _issues(root)
    assert "'visit.to-version'" in str(issue.message) and "9 matched source rows" in issue.message


# --- the comparison against rows -------------------------------------------------------------


def _measured(source: list[int | None], target: list[int]) -> tuple[dict[str, int], int, int]:
    """The counts of the probe over the two tables, and the most rows of the other end that a
    source row and a target row meet."""
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE s (k INTEGER)")
    db.execute("CREATE TABLE t (k INTEGER)")
    db.executemany("INSERT INTO s VALUES (?)", [(k,) for k in source])
    db.executemany("INSERT INTO t VALUES (?)", [(k,) for k in target])
    query = build.join_match("s", "t", [("k", "k")]).sql(dialect="sqlite", identify=True)
    counts = dict(zip(build.JOIN_COUNTS, db.execute(query).fetchone(), strict=True))
    db.close()
    met = [target.count(k) for k in source if k is not None]
    return counts, max(met, default=0), max((source.count(k) for k in target), default=0)


def test_it_stops_no_true_declaration_and_equal_counts_prove_it_only_with_a_fan_out() -> None:
    """Every pair of small tables. A contradiction always has a target row with two source rows.
    Where no source row meets two target rows (``max_fan_out`` at most 1), each is seen."""
    unseen = 0
    keys = (None, 1, 2, 3)
    for source in itertools.combinations_with_replacement(keys, 4):
        for size in range(1, 5):
            for target in itertools.combinations_with_replacement((1, 2, 3), size):
                counts, of_source, of_target = _measured(list(source), list(target))
                more = (
                    counts["source_rows"] - counts["orphans_left"]
                    > counts["target_rows"] - counts["orphans_right"]
                )
                if more:
                    assert of_target > 1
                elif of_target > 1:
                    assert of_source > 1
                    unseen += 1
    assert unseen > 0


def test_equal_counts_where_both_ends_repeat_pass(root: Path) -> None:
    """Two source rows and two target rows of one key: each meets two, and the counts are equal."""
    counts, of_source, of_target = _measured([1, 1], [1, 1])
    assert (of_source, of_target) == (2, 2)
    _counts(root, **counts)
    assert _codes(root) == [] and _not_checked(root) == []


def _generated(root: Path, lines: list[int], invoices: list[int]) -> dict[str, int]:
    """The counts of the two probes ``fact probe generate`` writes for the join, with two repeated
    rows stated (D-056), over these keys. Both results are in range."""
    _declare(root, LINE, "to-invoice", expected={"repeated_rows": 2, "reason": "Known."})
    model = load_model(root)
    docs, _ = generate(model.entities, model.sources, {"chinook-sqlite": "sqlite"})
    db = sqlite3.connect(":memory:")
    for name, keys in (("invoice_line", lines), ("invoice", invoices)):
        table = model.entities[name].physical_name
        db.execute(f'CREATE TABLE "{table}" (InvoiceId INTEGER)')
        db.executemany(f'INSERT INTO "{table}" VALUES (?)', [(k,) for k in keys])
    counts: dict[str, int] = {}
    for doc in docs:
        if doc["fact"] == JOIN:
            probe = Probe.model_validate(doc)
            found = dict(zip(metrics(probe), db.execute(probe.sql).fetchone(), strict=True))
            assert in_range(probe, found) is True
            counts |= found
    db.close()
    return counts


def test_a_stated_allowance_met_by_the_fan_out_proves_nothing(root: Path) -> None:
    """Two source rows and two target rows of one key: 2 and 2 are matched, and each target row
    meets two source rows. Only ``max_fan_out`` or ``repeated_rows`` of the result says so."""
    counts = _generated(root, [1, 1], [1, 1])
    assert (counts["source_rows"], counts["target_rows"]) == (2, 2)
    assert (counts["orphans_left"], counts["orphans_right"]) == (0, 0)
    assert (counts["max_fan_out"], counts["repeated_rows"]) == (2, 2)
    _counts(root, **{key: counts[key] for key in build.JOIN_COUNTS})
    assert _issues(root) == []


def test_the_proof_says_at_most_one_and_not_exactly_one(root: Path) -> None:
    """One line and two invoices: 1 and 1 are matched and no row is repeated, so the counts prove
    the promise. The second invoice meets no line, which ``one_to_one`` allows."""
    counts = _generated(root, [1], [1, 2])
    assert counts["source_rows"] - counts["orphans_left"] == 1
    assert (counts["target_rows"], counts["orphans_right"]) == (2, 1)
    assert (counts["max_fan_out"], counts["repeated_rows"]) == (1, 0)
    _counts(root, **{key: counts[key] for key in build.JOIN_COUNTS})
    assert _issues(root) == [] and _not_checked(root) == []


def test_the_examples_have_no_new_line() -> None:
    for name in ("chinook", "qcew", "tpch"):
        example = ROOT / "examples" / name
        assert _issues(example) == [] and _not_checked(example) == []
        assert BLOCK not in _status(example)
