"""A probe run in which every probe failed writes no file and is not a success.

``fact probe run`` wrote ``probes/results/<source>@<day>.jsonl`` and returned 0 when no probe
of the run returned a result, for example when the database could not be opened. A results
file of the same source and day was replaced by error lines, so the counts of the earlier run
were lost. Now the command returns 1 and leaves the folder as it was. A run in which some
probes failed writes its file as before.
"""

import json
import shutil
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from tests.probes.helpers import build_model, create_sqlite

runner = CliRunner()
CHINOOK = Path(__file__).resolve().parents[2] / "examples" / "chinook"
DAY = "2026-10-23"


def _run(root: Path, source: str, day: str = DAY) -> tuple[int, list[str]]:
    result = runner.invoke(
        app, ["probe", "run", "--root", str(root), "--source", source, "--date", day]
    )
    return result.exit_code, result.output.splitlines()


def _results(root: Path) -> dict[str, bytes]:
    folder = root / "probes" / "results"
    return {p.name: p.read_bytes() for p in sorted(folder.glob("*"))} if folder.exists() else {}


def _lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def chinook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The Chinook example, which holds the counts of ``DAY``, and a database that cannot be
    opened."""
    root = tmp_path / "chinook"
    shutil.copytree(CHINOOK, root)
    monkeypatch.setenv("FACT_DSN_CHINOOK_SQLITE", f"sqlite:///{tmp_path}/no-such-folder/x.db")
    return root


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = build_model(tmp_path)
    monkeypatch.setenv("FACT_TEST_SHOP_DSN", create_sqlite(tmp_path / "shop.db"))
    assert runner.invoke(app, ["probe", "generate", "--root", str(root)]).exit_code == 0
    return root


def test_the_counts_of_the_day_are_kept_when_the_database_cannot_be_opened(chinook: Path) -> None:
    before = _results(chinook)
    kept = _lines(chinook / "probes" / "results" / f"chinook-sqlite@{DAY}.jsonl")
    counted = sum(1 for line in kept[1:] if "measurement" in line)
    assert counted > 0
    code, said = _run(chinook, "chinook-sqlite")
    assert code == 1
    assert said == [
        f"{counted} probes run, {counted} failed: no probe returned a result, check that the "
        "database FACT_DSN_CHINOOK_SQLITE names can be reached; no file written"
    ]
    assert _results(chinook) == before


def test_no_file_is_made_for_a_day_without_one(chinook: Path) -> None:
    before = _results(chinook)
    code, _ = _run(chinook, "chinook-sqlite", "2026-12-01")
    assert code == 1
    assert _results(chinook) == before


def test_a_database_without_the_tables_is_not_a_run(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _run(shop, "shop")[0] == 0
    before = _results(shop)
    empty = tmp_path / "empty.db"
    sqlite3.connect(empty).close()
    monkeypatch.setenv("FACT_TEST_SHOP_DSN", f"sqlite:///{empty}")
    code, said = _run(shop, "shop")
    assert code == 1
    assert said[-1].endswith("no file written")
    assert _results(shop) == before


def test_a_run_in_which_some_probes_failed_writes_its_file(shop: Path, tmp_path: Path) -> None:
    with sqlite3.connect(tmp_path / "shop.db") as conn:
        conn.execute('DROP TABLE "CustomerVersion"')
    code, said = _run(shop, "shop")
    assert code == 0
    lines = _lines(shop / "probes" / "results" / f"shop@{DAY}.jsonl")[1:]
    failed = [line for line in lines if "error" in line]
    assert failed and len(failed) < len(lines)
    assert all("customer-version" in str(line["probe"]) for line in failed)
    assert said == [
        f"{len(lines)} probes run, {len(failed)} failed: probes/results/shop@{DAY}.jsonl"
    ]


def test_a_run_of_one_probe_that_failed_writes_no_file(shop: Path, tmp_path: Path) -> None:
    for file in sorted((shop / "probes").glob("*.yaml"))[1:]:
        file.unlink()
    with sqlite3.connect(tmp_path / "shop.db") as conn:
        for table in ("Customer", "Order", "CustomerVersion"):
            conn.execute(f'DROP TABLE "{table}"')
    code, said = _run(shop, "shop")
    assert code == 1
    assert said[0].startswith("1 probe run, 1 failed: ")
    assert _results(shop) == {}
