"""A join that ends with a semicolon and then only semicolons, white space or comments: the
commands give what they give for the join without that ending."""

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import sqlglot
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.export import dbt, ossie
from factmodel.io.yaml_strict import load, loads
from factmodel.model import joins
from factmodel.model.loader import load_model
from factmodel.model.types import Entity
from factmodel.probes import _expression_queries

ROOT = Path(__file__).resolve().parents[2]
LAYER = "customer-purchases"
GENRE = ("track", "track.GenreId = genre.GenreId", "track.to-genre")
INVOICE = ("invoice_line", "invoice_line.InvoiceId = invoice.InvoiceId", "invoice_line.to-invoice")
FILTERED = f"{GENRE[1]} AND genre.Name <> 'genre-1'"
ONE_END = f"{INVOICE[1]} AND invoice.Total >= 0"
runner = CliRunner()


def _model(root: Path, link: tuple[str, str, str], text: str) -> Path:
    shutil.copytree(ROOT / "examples" / "chinook", root)
    file = root / "physical" / "entities" / f"{link[0]}.yaml"
    old, new = f"  join: {link[1]}\n", f"  join: {json.dumps(text)}\n"
    written = file.read_text(encoding="utf-8")
    assert written.count(old) == 1
    file.write_text(written.replace(old, new), encoding="utf-8")
    return root


def _run(*args: str) -> str:
    out = runner.invoke(app, list(args))
    assert out.exit_code == 0, out.output
    return out.output


def _rows(path: Path, ref: str) -> list[list[str]]:
    lines = [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()]
    return [line for line in lines if ref in line]


def _database(path: Path) -> None:
    """The four tables that the probes of the two joins read, small: one track has no genre."""
    with sqlite3.connect(path) as db:
        db.executescript(
            """
            CREATE TABLE Track (TrackId INTEGER, GenreId INTEGER);
            CREATE TABLE Genre (GenreId INTEGER, Name TEXT);
            CREATE TABLE InvoiceLine (InvoiceLineId INTEGER, InvoiceId INTEGER);
            CREATE TABLE Invoice (InvoiceId INTEGER, Total NUMERIC);
            INSERT INTO Track VALUES (1, 1), (2, 2), (3, NULL);
            INSERT INTO Genre VALUES (1, 'genre-1'), (2, 'genre-2'), (3, 'genre-3');
            INSERT INTO InvoiceLine VALUES (1, 1), (2, 1), (3, 2);
            INSERT INTO Invoice VALUES (1, 5), (2, 0), (3, -1);
            """
        )


def _read(root: Path, ref: str, database: Path) -> dict[str, Any]:
    """What the commands make of the join; every probe of the join must run."""
    _run("project", "--root", str(root))
    table = root / "semantic" / LAYER / "generated" / "joins.tsv"
    found: dict[str, Any] = {
        "joins.tsv": [row[4:] for row in _rows(table, ref)],
        "scope.tsv": _rows(root / "generated" / "scope.tsv", ref),
        "status": [
            line
            for line in _run("status", "--root", str(root)).splitlines()
            if f"{LAYER} (" in line or "not read:" in line
        ],
    }
    _run("probe", "generate", "--root", str(root))
    for kind in ("join-match", "fan-out"):
        name = ref.replace(".", "-").replace("_", "-")
        sql = load(root / "probes" / f"{kind}-{name}.yaml").data["sql"]
        found[kind] = sqlglot.parse_one(sql, read="sqlite").sql("sqlite", comments=False)
        with sqlite3.connect(database) as db:
            cursor = db.execute(sql)
            columns = [column[0] for column in cursor.description]
            found[f"{kind} measured"] = dict(zip(columns, cursor.fetchone(), strict=True))
    return found


@pytest.mark.parametrize(
    ("link", "head", "endings"),
    [
        (
            GENRE,
            FILTERED,
            ["; -- c", "; /* c */", ";;", "; ;", "; /* c */;", ";; -- c", "; -- c; x"],
        ),
        (GENRE, GENRE[1], ["; -- c", "; ;"]),
        (INVOICE, ONE_END, ["; -- c", ";;"]),
    ],
    ids=["filtered", "plain", "one-end"],
)
def test_the_commands_read_the_join_without_its_ending(
    tmp_path: Path, link: tuple[str, str, str], head: str, endings: list[str]
) -> None:
    database = tmp_path / "shop.db"
    _database(database)
    want = _read(_model(tmp_path / "head", link, head), link[2], database)
    for i, ending in enumerate(endings):
        assert _read(_model(tmp_path / str(i), link, head + ending), link[2], database) == want
    ((*_, source, target, _pin),) = want["joins.tsv"]
    if head == FILTERED:
        assert (source, target) == ("4", "not measured")
        assert want["join-match measured"]["target_rows"] == 2  # the genres the filter keeps
    if head == ONE_END:
        assert target == "not measured"
        assert [row[-1] for row in want["scope.tsv"]] == ["true"]
        assert want["join-match measured"]["target_rows"] == 2
    if head == GENRE[1]:
        assert (source, target) == ("4", "0")
        assert want["join-match measured"]["target_rows"] == 3


@pytest.mark.parametrize("head", [GENRE[1], FILTERED, "(track.GenreId=genre.GenreId)"])
def test_the_exports_read_the_join_without_its_ending(tmp_path: Path, head: str) -> None:
    text = f"{head}; -- c"
    plain = load_model(_model(tmp_path / "head", GENRE, head))
    ended = load_model(_model(tmp_path / "ended", GENRE, text))
    assert dbt.export(ended, LAYER) == dbt.export(plain, LAYER)
    if head == GENRE[1]:
        return  # with an ending it is not in the equality form, the one Ossie takes
    # Ossie quotes the text of the join, with its ending
    one, other = (
        json.dumps(loads(ossie.export(model, LAYER).files[f"{LAYER}.ossie.yaml"], "x").data)
        for model in (plain, ended)
    )
    assert other.replace(text, head) == one
    assert text in other


@pytest.mark.parametrize(
    ("head", "exported"),
    [
        ('track."GenreId"=genre."GenreId"', True),
        ('"track"."GenreId"="genre"."GenreId"', False),
        ("track.GenreId = genre.GenreId /* k */", False),
    ],
)
def test_the_dbt_export_reads_the_two_fields_as_without_the_ending(
    tmp_path: Path, head: str, exported: bool
) -> None:
    models = [_model(tmp_path / str(i), GENRE, head + e) for i, e in enumerate(["", ";", "; -- c"])]
    want, *found = (dbt.export(load_model(root), LAYER) for root in models)
    assert exported is not any("track.to-genre" in w for w in want.warnings)
    assert found == [want, want]


def test_the_dbt_export_does_not_name_a_function_as_an_entity(tmp_path: Path) -> None:
    text = "LOWER(track.GenreId) = LOWER(genre.GenreId); -- c"
    result = dbt.export(load_model(_model(tmp_path / "model", GENRE, text)), LAYER)
    assert "join track.to-genre: not a single-field equality; not exported" in result.warnings


ENDED = [" ;", "; ;", "; -- c"]


@pytest.mark.parametrize("ending", ENDED)
def test_a_filter_that_compares_two_fields_of_one_end_stays(tmp_path: Path, ending: str) -> None:
    text = f"{INVOICE[1]} AND invoice.BillingCity = invoice.BillingState{ending}"
    root = _model(tmp_path / "target", INVOICE, text)
    _run("project", "--root", str(root))
    ((*_, target, _pin),) = _rows(root / "semantic" / LAYER / "generated" / "joins.tsv", INVOICE[2])
    assert target == "not measured"
    _run("probe", "generate", "--root", str(root))
    for kind in ("join-match", "fan-out"):
        sql = load(root / "probes" / f"{kind}-invoice-line-to-invoice.yaml").data["sql"]
        assert '"BillingCity" = ' in sql
    text = f"{GENRE[1]} AND track.GenreId = track.MediaTypeId{ending}"
    root = _model(tmp_path / "source", GENRE, text)
    _run("probe", "generate", "--root", str(root))
    sql = load(root / "probes" / "join-match-track-to-genre.yaml").data["sql"]
    assert '"MediaTypeId"' in sql


@pytest.mark.parametrize("ending", ENDED)
def test_a_target_field_that_is_no_key_admits_no_scope(tmp_path: Path, ending: str) -> None:
    text = f"invoice_line.InvoiceId = invoice.CustomerId{ending}"
    root = _model(tmp_path / "model", INVOICE, text)
    out = runner.invoke(app, ["check", "--root", str(root)])
    assert out.exit_code == 1
    assert "non_unique_target" in out.output
    runner.invoke(app, ["project", "--root", str(root)])
    assert _rows(root / "generated" / "scope.tsv", INVOICE[2]) == []


@pytest.mark.parametrize("ending", ENDED)
def test_the_first_period_is_no_orphan(ending: str) -> None:
    """The row of the first year has no earlier row to meet (D-026)."""
    target = Entity.model_construct(id="period", physical_name="Period")
    match, _ = _expression_queries(
        f"period.prior = period.id{ending}", "period", target, "Period", "year"
    )
    with sqlite3.connect(":memory:") as db:
        db.executescript(
            """
            CREATE TABLE Period (id INTEGER, prior INTEGER, year INTEGER);
            INSERT INTO Period VALUES (10, 9, 2024), (11, 10, 2025);
            """
        )
        cursor = db.execute(match.sql("sqlite", identify=True))
        names = [column[0] for column in cursor.description]
        found = dict(zip(names, cursor.fetchone(), strict=True))
    assert joins.parse(f"period.prior = period.id{ending}").expression  # so generate asks here
    want = {"source_rows": 1, "orphans_left": 0, "orphans_right": 1, "target_rows": 2}
    assert found == want
