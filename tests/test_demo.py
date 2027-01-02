"""``fact demo``: the whole output against a kept text, each number against a query written
here on the physical tables, the refusal of a folder that holds a demo, the width, and a run
with SQLAlchemy out of reach. The run from the wheel with no extra is in
``tests/install/test_clean_room.py``."""

import importlib.util
import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel import demo
from factmodel.cli import app
from factmodel.equivalence import compare
from factmodel.model.loader import load_model

ROOT = Path(__file__).resolve().parents[1]
KEPT = ROOT / "tests" / "fixtures" / "demo" / "output.txt"
SEED = ROOT / "examples" / "chinook" / "seed" / "seed.py"
DEFAULT = "factmodel-demo"
YEAR = "i.InvoiceDate >= '2024-01-01' AND i.InvoiceDate < '2025-01-01'"
LINES = "InvoiceLine l JOIN Invoice i ON l.InvoiceId = i.InvoiceId"
# each question written once more, by hand, on the physical tables: (allowed, layered)
QUERIES = [
    (
        f"SELECT SUM(i.Total) FROM {LINES} WHERE {YEAR}",
        f"SELECT SUM(l.UnitPrice * l.Quantity) FROM {LINES} WHERE {YEAR}",
    ),
    (
        f"SELECT COUNT(i.CustomerId) FROM Invoice i WHERE {YEAR}",
        f"SELECT COUNT(DISTINCT i.CustomerId) FROM Invoice i WHERE {YEAR}",
    ),
    (
        f"SELECT SUM(l.UnitPrice * l.Quantity) FROM {LINES} "
        "JOIN Track t ON l.TrackId = t.TrackId JOIN Genre g ON t.GenreId = g.GenreId "
        f"WHERE {YEAR}",
        f"SELECT SUM(l.UnitPrice * l.Quantity) FROM {LINES} WHERE {YEAR}",
    ),
]
NO_GENRE = (
    "SELECT COUNT(*) FROM Track WHERE GenreId IS NULL",
    f"SELECT COUNT(*) FROM {LINES} JOIN Track t ON l.TrackId = t.TrackId "
    f"WHERE {YEAR} AND t.GenreId IS NULL",
)
FACT = "from factmodel.cli import app; app()"
NUMBER = r"([\d,]+(?:\.\d+)?)"
BILLED = (
    "SELECT SUM(Total) FROM Invoice "
    "WHERE InvoiceDate >= '2024-01-01' AND InvoiceDate < '2025-01-01'"
)


def _demo(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """``fact demo`` in its own process, as a reader runs it."""
    return subprocess.run(
        [sys.executable, "-c", FACT, "demo", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if not k.startswith("FACT_")},
    )


def _value(text: str) -> float:
    return float(text.replace(",", ""))


def _answers(db: Path) -> list[tuple[float, float]]:
    conn = sqlite3.connect(db)
    try:
        return [(conn.execute(a).fetchone()[0], conn.execute(b).fetchone()[0]) for a, b in QUERIES]
    finally:
        conn.close()


def _numbers(text: str) -> list[tuple[float, float]]:
    """The two numbers of each question, as the text prints them."""
    allowed = [_value(n) for n in re.findall(rf"^   SQL the schema allows +{NUMBER}$", text, re.M)]
    layered = [_value(n) for n in re.findall(rf"^   SQL from the layer +{NUMBER}$", text, re.M)]
    assert len(allowed) == len(layered) == 3
    return list(zip(allowed, layered, strict=True))


@pytest.fixture(scope="module")
def output(tmp_path_factory: pytest.TempPathFactory) -> str:
    """One run in a fresh folder, with the default ``--out``."""
    cwd = tmp_path_factory.mktemp("demo")
    done = _demo(cwd)
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_the_output_is_the_kept_text(output: str) -> None:
    assert output == KEPT.read_text(encoding="utf-8")


def test_an_out_folder_given_is_named_and_the_rest_is_the_kept_text(tmp_path: Path) -> None:
    out = tmp_path / "somewhere" / "demo"
    done = _demo(tmp_path, "--out", str(out))
    assert done.returncode == 0, done.stderr
    assert done.stdout.replace(out.as_posix(), DEFAULT) == KEPT.read_text(encoding="utf-8")


def test_each_number_is_the_query_run_here(tmp_path: Path) -> None:
    """A number changed in the kept text alone fails here: each is run again on rows seeded
    here, by SQL written on the physical tables."""
    db = tmp_path / "chinook.db"
    subprocess.run([sys.executable, str(SEED), "sqlite", str(db)], check=True, capture_output=True)
    kept = KEPT.read_text(encoding="utf-8")
    assert _numbers(kept) == [(round(a, 2), round(b, 2)) for a, b in _answers(db)]
    conn = sqlite3.connect(db)
    tracks, lines = (conn.execute(q).fetchone()[0] for q in NO_GENRE)
    (billed,) = conn.execute(BILLED).fetchone()
    conn.close()
    # what the README says of the second number: the invoice totals, summed without a join
    assert round(billed, 2) == _numbers(kept)[0][1]
    assert f"On these rows {tracks} tracks have no genre; {lines} lines of 2024" in " ".join(
        kept.split()
    )


# the request the layer's consumer gets for each question, and for the first one by country
REQUESTS = [
    {"ask": "measure", "measure": "revenue"},
    {"ask": "measure", "measure": "customers_active"},
    {"ask": "measure", "measure": "revenue"},
]


def test_the_layer_consumer_gives_the_number_from_the_layer(tmp_path: Path) -> None:
    """The layer's own consumer, asked each question, gives what the demo prints as "SQL from
    the layer"; revenue by country adds up to it, and by genre to the other number (D-031)."""
    root, db = demo.build(tmp_path / "out")
    model = load_model(root)
    layer = model.layers[demo.LAYER]
    tables = {e.entity: model.entities[e.entity].physical_name for e in layer.entities}
    path = root / "consumers" / "filter-sql" / "compile.py"
    spec = importlib.util.spec_from_file_location("demo_filter_sql", path)
    assert spec and spec.loader
    consumer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(consumer)
    conn = sqlite3.connect(db)

    def ask(**request: str) -> list[tuple[object, ...]]:
        period = {"from": "2024-01-01", "to": "2025-01-01"}
        sql = consumer.compile({**request, **period}, layer)
        return conn.execute(compare.render(compare.bind(sql, tables), "sqlite")).fetchall()

    try:
        kept = _numbers(KEPT.read_text(encoding="utf-8"))
        for (_, layered), request in zip(kept, REQUESTS, strict=True):
            assert round(ask(**request)[0][0], 2) == layered
        revenue = REQUESTS[0]
        by_country = sum(float(v) for _, v in ask(**revenue, by="country"))
        by_genre = sum(float(v) for _, v in ask(**revenue, by="genre"))
    finally:
        conn.close()
    assert round(by_country, 2) == kept[0][1]
    assert round(by_genre, 2) == kept[2][0]  # a line of a track with no genre is in no genre


KEY = "track.GenreId = genre.GenreId"


def _with_join(root: Path, join: str) -> None:
    """The example under ``root`` with another join between the track and the genre."""
    path = root / "physical" / "entities" / "track.yaml"
    body, plain = path.read_text(encoding="utf-8"), f"  join: {KEY}\n"
    assert plain in body
    path.write_text(body.replace(plain, f"  join: {json.dumps(join)}\n"), encoding="utf-8")


@pytest.mark.parametrize(
    "join",
    [
        f"{KEY} AND track.GenreId ->> LOWER('$') = 2",
        f"{KEY} AND track.TrackId ->> LOWER('$') IS NOT NULL",
        f"{KEY} AND CAST(track.TrackId AS TEXT) ->> LOWER('$') IS NOT NULL",
        f"{KEY} AND JSON_OBJECT('a': track.TrackId) ->> LOWER('$.a') IS NOT NULL",
        f"{KEY} AND track.TrackId ->> LOWER('$') = genre.Name ->> LOWER('$')",
        f"track.TrackId ->> LOWER('$') IS NOT NULL AND {KEY}",
        f"{KEY} AND genre.Name ->> LOWER('$') IS NOT NULL",
        # the key itself stands left of the arrow, alone and beside a filter on another column
        "track.GenreId ->> LOWER('$') = genre.GenreId",
        "track.GenreId ->> LOWER('$') = genre.GenreId AND track.TrackId > 0",
    ],
)
def test_the_key_of_the_genre_is_found_beside_an_arrow(join: str, tmp_path: Path) -> None:
    """The third question counts the tracks without a genre by the column that the join holds
    against the genre, not by the column of a filter."""
    root, _ = demo.build(tmp_path / "out")
    _with_join(root, join)
    asked = [query for _, query in demo.questions(load_model(root))[2].rows]
    assert asked[0] == "SELECT COUNT(*) FROM track WHERE track.GenreId IS NULL"
    assert asked[1].endswith("AND track.GenreId IS NULL")


@pytest.mark.parametrize(
    ("join", "said"),
    [
        (f"{KEY} AND Milliseconds ->> LOWER('$') > 0", "column 'Milliseconds' must be"),
        ("track.GenreId + track.TrackId = genre.GenreId", "does not compare one column of track"),
    ],
)
def test_an_example_it_cannot_use_ends_in_a_message(
    join: str, said: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    build = demo.build

    def changed(out: Path) -> tuple[Path, Path]:
        root, db = build(out)
        _with_join(root, join)
        return root, db

    monkeypatch.setattr(demo, "build", changed)
    done = CliRunner().invoke(app, ["demo", "--out", str(tmp_path / "out")])
    assert done.exit_code == 2
    assert said in done.output


def test_the_numbers_tell_the_two_apart(output: str) -> None:
    """Each question gives two different numbers: the demo shows a difference."""
    assert all(a != b for a, b in _numbers(output))


def test_the_first_line_says_the_rows_are_synthetic(output: str) -> None:
    assert output.splitlines()[0] == f"The Chinook example on seeded rows (synthetic), in {DEFAULT}"


def test_every_line_fits_100_columns(output: str) -> None:
    assert max(len(line) for line in output.splitlines()) <= 100


def test_it_never_says_what_an_agent_writes(output: str) -> None:
    assert "agent" not in output.lower()


def test_a_folder_that_holds_a_demo_is_refused(tmp_path: Path) -> None:
    assert _demo(tmp_path).returncode == 0
    again = _demo(tmp_path)
    assert again.returncode == 2
    assert again.stdout == ""
    assert again.stderr.strip().splitlines() == [
        f"{DEFAULT} already holds a demo; name another folder with --out"
    ]


def test_the_next_commands_work_as_printed(tmp_path: Path) -> None:
    done = _demo(tmp_path)
    nexts = done.stdout.split("Next:\n", 1)[1].split("\n")
    commands = [line.strip().split() for line in nexts if line.strip()]
    assert [c[:2] for c in commands] == [["fact", "check"], ["fact", "lookup"]]
    runner = CliRunner()
    cwd = Path.cwd()
    os.chdir(tmp_path)
    try:
        check = runner.invoke(app, commands[0][1:])
        lookup = runner.invoke(app, commands[1][1:])
    finally:
        os.chdir(cwd)
    assert check.exit_code == 0 and "gate: pass" in check.output
    assert lookup.exit_code == 0 and "layer customer-purchases" in lookup.output


def test_it_runs_with_sqlalchemy_out_of_reach(tmp_path: Path) -> None:
    """A ``sqlalchemy`` that cannot be imported, first on the path of every process."""
    blocked = tmp_path / "blocked" / "sqlalchemy"
    blocked.mkdir(parents=True)
    (blocked / "__init__.py").write_text("raise ImportError('sqlalchemy is out of reach')\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("FACT_")}
    env["PYTHONPATH"] = os.pathsep.join(
        [str(blocked.parent), *filter(None, [os.environ.get("PYTHONPATH")])]
    )
    work = tmp_path / "work"
    work.mkdir()
    done = subprocess.run(
        [sys.executable, "-c", FACT, "demo"],
        cwd=work,
        capture_output=True,
        text=True,
        env=env,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == KEPT.read_text(encoding="utf-8")
