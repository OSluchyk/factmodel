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
from factmodel.model.loader import load_model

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
    # Ossie quotes the text of a join that is not one equality, with its ending
    one, other = (
        json.dumps(loads(ossie.export(model, LAYER).files[f"{LAYER}.ossie.yaml"], "x").data)
        for model in (plain, ended)
    )
    assert other.replace(text, head) == one
    assert (text in other) == (head != GENRE[1])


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
