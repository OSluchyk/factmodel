"""The rows of each side of a join that find no partner (issue #18, step 1): in a layer's
``generated/joins.tsv`` and in ``fact lookup --layer``, from the newest probe evidence."""

import shutil
from pathlib import Path

from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.core import derived
from factmodel.equivalence.fingerprint import fingerprint
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model

ROOT = Path(__file__).resolve().parents[2]
LAYER = "customer-purchases"
TABLE = Path("semantic") / LAYER / "generated" / "joins.tsv"
MINIMAL = ROOT / "tests" / "fixtures" / "hard-cases" / "layer-minimal"
runner = CliRunner()


def _copy(tmp_path: Path, source: Path = ROOT / "examples" / "chinook") -> Path:
    root = tmp_path / source.name
    shutil.copytree(source, root, ignore=shutil.ignore_patterns("out", "expected"))
    return root


def _rows(root: Path, table: Path = TABLE) -> dict[str, dict[str, str]]:
    lines = (root / table).read_text(encoding="utf-8").splitlines()
    assert lines[0] == derived.GENERATED_HEADER
    columns = lines[1].split("\t")
    return {
        row.split("\t")[0]: dict(zip(columns, row.split("\t"), strict=True)) for row in lines[2:]
    }


def _evidence(root: Path, name: str, probe: str, measurement: str, day: str, pin: str) -> None:
    (root / "evidence" / "probes" / name).write_text(
        "kind: evidence\nrecords:\n"
        f"- id: ev-{name.removesuffix('.yaml').replace('@', '-')}\n"
        "  source: chinook-sqlite\n"
        f"  pin: {pin}\n"
        f"  measurement: {measurement}\n"
        "  status: inferred\n"
        f"  read_on: '{day}'\n"
        f"  probe: {probe}\n"
        "  environment: local\n"
        "  data_quality: synthetic\n",
        encoding="utf-8",
    )


def _lookup(root: Path, layer: str = LAYER) -> str:
    out = runner.invoke(app, ["lookup", "--root", str(root), "--layer", layer])
    assert out.exit_code == 0, out.output
    return out.output


def test_the_chinook_join_to_genre_shows_the_tracks_with_no_genre() -> None:
    # 4 tracks have a null GenreId: join_match counts no orphan (it counts keyed rows only),
    # the source's row_count less the probe's source_rows does
    root = ROOT / "examples" / "chinook"
    row = _rows(root)["track.to-genre"]
    assert row["source_rows_without_target"] == "4"
    assert row["target_rows_without_source"] == "0"
    assert row["measured_on"] == "sqlite:chinook@2026-10-23"
    assert _rows(root)["invoice_line.to-track"]["target_rows_without_source"] == "1"
    joins = _lookup(root).split("joins:\n")[1].split("concepts:")[0].splitlines()
    assert joins[
        joins.index("  track.to-genre: track.GenreId = genre.GenreId (many_to_one, declared_fk)")
        + 1
    ] == (
        "    rows with no partner (an inner join drops them): track 4, genre 0; "
        "on sqlite:chinook@2026-10-23"
    )


def test_the_columns_follow_the_six_a_consumer_already_reads() -> None:
    lines = (
        (ROOT / "examples" / "qcew" / "semantic" / "employment-wages" / "generated" / "joins.tsv")
        .read_text(encoding="utf-8")
        .splitlines()
    )
    assert lines[1].split("\t") == [*derived.LAYER_JOIN_COLUMNS, *derived.UNMATCHED_COLUMNS]
    assert lines[1].split("\t")[:6] == [
        "relationship",
        "source",
        "target",
        "join",
        "cardinality",
        "status",
    ]


def test_a_join_with_no_join_match_evidence_says_so(tmp_path: Path) -> None:
    root = _copy(tmp_path, MINIMAL)
    table = Path("semantic") / "employment" / "generated" / "joins.tsv"
    row = _rows(root, table)["employment.in-area"]
    assert [row[c] for c in derived.UNMATCHED_COLUMNS] == ["not measured"] * 3
    assert "    rows with no partner: not measured (no join_match evidence)" in _lookup(
        root, "employment"
    )


def test_the_newest_record_counts_and_the_row_count_of_its_pin(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    pin = "sqlite:chinook@2026-12-01"
    _evidence(
        root,
        "join-match-track-to-genre@2026-12-01.yaml",
        "join-match-track-to-genre",
        "{source_rows: 290, orphans_left: 2, orphans_right: 5}",
        "2026-12-01",
        pin,
    )
    model = load_model(root)
    # no row_count on the new pin: the source side is not measured, the target side is
    assert derived.unmatched(model, "track.to-genre").cells() == ["not measured", "5", pin]
    _evidence(
        root,
        "row-count-track@2026-12-01.yaml",
        "row-count-track",
        "{row_count: 301}",
        "2026-12-01",
        pin,
    )
    assert derived.unmatched(load_model(root), "track.to-genre").cells() == ["13", "5", pin]


def test_a_retracted_record_does_not_count(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    _evidence(
        root,
        "join-match-track-to-genre@2026-12-01.yaml",
        "join-match-track-to-genre",
        "{source_rows: 290, orphans_left: 2, orphans_right: 5}",
        "2026-12-01",
        "sqlite:chinook@2026-12-01",
    )
    path = root / "evidence" / "probes" / "join-match-track-to-genre@2026-12-01.yaml"
    text = path.read_text(encoding="utf-8").replace("status: inferred", "status: retracted")
    text += "  named_error: a test\n  superseded_by: ev-join-match-track-to-genre-2026-10-23\n"
    path.write_text(text, encoding="utf-8")
    cells = derived.unmatched(load_model(root), "track.to-genre").cells()
    assert cells == ["4", "0", "sqlite:chinook@2026-10-23"]


def test_a_target_filter_of_the_join_leaves_the_target_side_unmeasured(tmp_path: Path) -> None:
    # the probe counts only the target rows the filter keeps (D-017)
    root = _copy(tmp_path)
    path = root / "physical" / "entities" / "track.yaml"
    text = path.read_text(encoding="utf-8")
    old = "join: track.GenreId = genre.GenreId"
    assert old in text
    path.write_text(text.replace(old, f"{old} AND genre.Name <> 'x'"), encoding="utf-8")
    cells = derived.unmatched(load_model(root), "track.to-genre").cells()
    assert cells == ["4", "not measured", "sqlite:chinook@2026-10-23"]


def test_new_evidence_needs_fact_project_and_leaves_the_fingerprint(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    before = fingerprint(root, load_model(root), LAYER)
    project = runner.invoke(app, ["project", "--root", str(root)])
    assert project.exit_code == 0 and "generated/ is up to date" in project.output
    _evidence(
        root,
        "join-match-track-to-genre@2026-12-01.yaml",
        "join-match-track-to-genre",
        "{source_rows: 290, orphans_left: 2, orphans_right: 5}",
        "2026-12-01",
        "sqlite:chinook@2026-10-23",
    )
    # the counts are derived: the committed table is now out of date, and no hand edit is asked
    report = run_gate(root)
    stage = next(s for s in report.stages if s.name == "derived-not-authored")
    assert [i.code for i in stage.issues] == ["derived_file"]
    # a new read of the data changes no answer of the layer: the accepted run stays valid
    assert fingerprint(root, load_model(root), LAYER) == before
    first = runner.invoke(app, ["project", "--root", str(root)])
    assert first.exit_code == 0 and f"wrote {TABLE.as_posix()}" in first.output
    assert _rows(root)["track.to-genre"]["source_rows_without_target"] == "12"
    second = runner.invoke(app, ["project", "--root", str(root)])
    assert second.exit_code == 0 and "generated/ is up to date" in second.output
    stage = next(s for s in run_gate(root).stages if s.name == "derived-not-authored")
    assert not stage.issues


def test_a_row_count_below_the_probes_source_rows_is_not_measured(tmp_path: Path) -> None:
    # evidence that does not add up gives no count, never a wrong or negative one
    root = _copy(tmp_path)
    pin = "sqlite:chinook@2026-12-01"
    _evidence(
        root,
        "join-match-track-to-genre@2026-12-01.yaml",
        "join-match-track-to-genre",
        "{source_rows: 290, orphans_left: 2, orphans_right: 5}",
        "2026-12-01",
        pin,
    )
    _evidence(
        root,
        "row-count-track@2026-12-01.yaml",
        "row-count-track",
        "{row_count: 289}",
        "2026-12-01",
        pin,
    )
    cells = derived.unmatched(load_model(root), "track.to-genre").cells()
    assert cells == ["not measured", "5", pin]
