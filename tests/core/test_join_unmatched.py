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
from factmodel.probes import fingerprint as probe_fingerprint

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
    """A record of the probe as the model holds it (D-033): the records of the example name
    fingerprints, so one without would not stand beside them."""
    made_by = probe_fingerprint(load_model(root).probes[probe])
    (root / "evidence" / "probes" / name).write_text(
        "kind: evidence\nrecords:\n"
        f"- id: ev-{name.removesuffix('.yaml').replace('@', '-')}\n"
        "  source: chinook-sqlite\n"
        f"  pin: {pin}\n"
        f"  measurement: {measurement}\n"
        "  status: inferred\n"
        f"  read_on: '{day}'\n"
        f"  probe: {probe}\n"
        f"  probe_fingerprint: {made_by}\n"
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


def _read_no_row(root: Path, *, source: bool = True, target: bool = True) -> None:
    """The committed records of ``track.to-genre`` as probes give them where a table holds no
    row: every count over that table is 0 (D-032)."""
    probes = root / "evidence" / "probes"
    swaps = []
    if source:
        swaps += [("row-count-track", "row_count: 300", "row_count: 0")]
        swaps += [("join-match-track-to-genre", "source_rows: 296", "source_rows: 0")]
    if target:
        swaps += [("join-match-track-to-genre", "target_rows: 8", "target_rows: 0")]
    for name, old, new in swaps:
        path = probes / f"{name}@2026-10-23.yaml"
        text = path.read_text(encoding="utf-8")
        assert f"{old}\n" in text
        path.write_text(text.replace(f"{old}\n", f"{new}\n"), encoding="utf-8")


def test_a_probe_that_read_no_row_leaves_both_sides_not_measured(tmp_path: Path) -> None:
    # D-037: a count of 0 over no rows is not "an inner join drops no row"
    root = _copy(tmp_path)
    _read_no_row(root)
    pin = "sqlite:chinook@2026-10-23"
    cells = ["not measured", "not measured", pin]
    assert derived.unmatched(load_model(root), "track.to-genre").cells() == cells
    stage = next(s for s in run_gate(root).stages if s.name == "derived-not-authored")
    assert [i.code for i in stage.issues] == ["derived_file"]
    done = runner.invoke(app, ["project", "--root", str(root)])
    assert done.exit_code == 0 and f"wrote {TABLE.as_posix()}" in done.output
    row = _rows(root)["track.to-genre"]
    assert [row[c] for c in derived.UNMATCHED_COLUMNS] == cells
    line = (
        "    rows with no partner (an inner join drops them): "
        f"track not measured, genre not measured; on {pin}"
    )
    assert line in _lookup(root)
    # the other joins of the layer keep their counts
    assert _rows(root)["invoice_line.to-track"]["target_rows_without_source"] == "1"
    # a release without evidence/ reads the same from the shipped table
    out = tmp_path / "release"
    args = ["release", "--root", str(root), "--out", str(out)]
    made = runner.invoke(app, [*args, "--version", "0.1.0", "--date", "2026-12-22"])
    assert made.exit_code == 0, made.output
    shutil.rmtree(out / "evidence")
    assert line in _lookup(out)


def test_a_side_that_read_no_row_leaves_the_count_of_the_other(tmp_path: Path) -> None:
    pin = "sqlite:chinook@2026-10-23"
    root = _copy(tmp_path / "source")
    _read_no_row(root, target=False)
    assert derived.unmatched(load_model(root), "track.to-genre").cells() == [
        "not measured",
        "0",
        pin,
    ]
    root = _copy(tmp_path / "target")
    _read_no_row(root, source=False)
    assert derived.unmatched(load_model(root), "track.to-genre").cells() == [
        "4",
        "not measured",
        pin,
    ]


def test_a_record_without_target_rows_shows_no_zero_for_the_target(tmp_path: Path) -> None:
    # made before the probe returned target_rows: whether it read a target row is not known,
    # unless it counted one without a source
    root = _copy(tmp_path)
    path = root / "evidence" / "probes" / "join-match-track-to-genre@2026-10-23.yaml"
    text = path.read_text(encoding="utf-8")
    kept = [line for line in text.splitlines() if "target_rows" not in line]
    assert len(kept) == len(text.splitlines()) - 1
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    pin = "sqlite:chinook@2026-10-23"
    assert derived.unmatched(load_model(root), "track.to-genre").cells() == [
        "4",
        "not measured",
        pin,
    ]
    text = path.read_text(encoding="utf-8")
    assert "orphans_right: 0\n" in text
    path.write_text(text.replace("orphans_right: 0\n", "orphans_right: 3\n"), encoding="utf-8")
    assert derived.unmatched(load_model(root), "track.to-genre").cells() == ["4", "3", pin]


def _release_without_evidence(tmp_path: Path, example: str = "chinook") -> Path:
    # a release whose allowlist does not export evidence/ (issue #49)
    out = tmp_path / "release"
    source = _copy(tmp_path, ROOT / "examples" / example)
    args = ["release", "--root", str(source), "--out", str(out)]
    done = runner.invoke(app, [*args, "--version", "0.1.0", "--date", "2026-12-20"])
    assert done.exit_code == 0, done.output
    shutil.rmtree(out / "evidence")
    return out


def test_a_release_without_evidence_reads_the_shipped_joins_table(tmp_path: Path) -> None:
    out = _release_without_evidence(tmp_path)
    assert (
        "    rows with no partner (an inner join drops them): track 4, genre 0; "
        "on sqlite:chinook@2026-10-23"
    ) in _lookup(out)
    # the shipped file is what is read: a changed count there is the count shown
    path = out / TABLE
    text = path.read_text(encoding="utf-8")
    old = "track.GenreId = genre.GenreId\tmany_to_one\t-\t4\t0\t"
    assert old in text
    path.write_text(text.replace(old, old.replace("\t4\t0\t", "\t7\t0\t")), encoding="utf-8")
    assert "track 7, genre 0; on sqlite:chinook@2026-10-23" in _lookup(out)


def test_a_release_without_evidence_or_a_joins_row_says_not_measured(tmp_path: Path) -> None:
    out = _release_without_evidence(tmp_path)
    path = out / TABLE
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    path.write_text("".join(x for x in lines if not x.startswith("track.to-genre\t")), "utf-8")
    looked = _lookup(out)
    assert (
        "  track.to-genre: track.GenreId = genre.GenreId (many_to_one, declared_fk)\n"
        "    rows with no partner: not measured (no evidence/ and no count in "
        "generated/joins.tsv)\n"
    ) in looked
    path.unlink()
    assert "track 4, genre 0" not in _lookup(out)


def test_with_evidence_the_evidence_counts_and_the_shipped_table_agree() -> None:
    measured = 0
    for example in ("chinook", "qcew", "tpch"):
        root = ROOT / "examples" / example
        model = load_model(root)
        for f in model.files:
            if f.kind != "layer":
                continue
            for ref in getattr(f.obj, "joins", None) or []:
                shipped = derived.shipped_unmatched(root, f.path, ref)
                assert shipped == derived.unmatched(model, ref), (example, ref)
                measured += shipped.pin is not None
    assert measured >= 5


def test_lookup_on_a_release_reads_the_same_with_or_without_evidence(tmp_path: Path) -> None:
    out = _release_without_evidence(tmp_path / "a")
    full = tmp_path / "b" / "release"
    args = ["release", "--root", str(_copy(tmp_path / "b")), "--out", str(full)]
    done = runner.invoke(app, [*args, "--version", "0.1.0", "--date", "2026-12-20"])
    assert done.exit_code == 0, done.output
    for layer in load_model(full).layers:
        assert _lookup(out, layer) == _lookup(full, layer)
