"""A probe run in which a probe failed is not a success, and keeps the counts of the day (D-044).

``fact probe run`` wrote ``probes/results/<source>@<day>.jsonl`` and returned 0 when some
probes of the run failed. A results file of the same source and day was replaced, and for each
probe that failed now the count of the earlier run became an ``error`` line. Now any failed
probe makes the command return 1, and the file of the day is not replaced when that would turn
a count it holds into an ``error`` line.
"""

import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from factmodel.cli import app
from tests.probes.helpers import EXPECTED, build_model, create_sqlite

runner = CliRunner()
DAY = "2026-10-23"
VERSION = sorted(p for p in EXPECTED if "customer-version" in p)


def _run(root: Path, day: str = DAY) -> Result:
    return runner.invoke(
        app, ["probe", "run", "--root", str(root), "--source", "shop", "--date", day]
    )


def _file(root: Path, day: str = DAY) -> Path:
    return root / "probes" / "results" / f"shop@{day}.jsonl"


def _lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _failed(path: Path) -> list[str]:
    return sorted(str(line["probe"]) for line in _lines(path)[1:] if "error" in line)


def _drop(tmp_path: Path, *tables: str) -> None:
    with sqlite3.connect(tmp_path / "shop.db") as conn:
        for table in tables:
            conn.execute(f'DROP TABLE "{table}"')


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = build_model(tmp_path)
    monkeypatch.setenv("FACT_TEST_SHOP_DSN", create_sqlite(tmp_path / "shop.db"))
    assert runner.invoke(app, ["probe", "generate", "--root", str(root)]).exit_code == 0
    return root


def test_a_run_without_a_failed_probe_replaces_the_file_of_the_day(shop: Path) -> None:
    assert _run(shop).exit_code == 0
    _file(shop).write_text(_file(shop).read_text(encoding="utf-8") + "\n", encoding="utf-8")
    result = _run(shop)
    assert result.exit_code == 0
    assert result.stderr == ""
    assert not _file(shop).read_text(encoding="utf-8").endswith("\n\n")


def test_a_failed_probe_on_a_day_without_a_file_writes_the_file_and_is_not_a_success(
    shop: Path, tmp_path: Path
) -> None:
    _drop(tmp_path, "CustomerVersion")
    result = _run(shop)
    assert result.exit_code == 1
    lines = _lines(_file(shop))[1:]
    assert _failed(_file(shop)) == VERSION
    assert result.stdout.splitlines() == [
        f"{len(lines)} probes run, {len(VERSION)} failed: probes/results/shop@{DAY}.jsonl"
    ]
    assert result.stderr.splitlines() == [f"  failed {probe}" for probe in VERSION]
    counted = {str(line["probe"]): line["measurement"] for line in lines if "measurement" in line}
    assert counted == {p: m for p, m in EXPECTED.items() if p not in VERSION}


def test_the_file_of_the_day_is_kept_when_a_probe_it_counted_fails(
    shop: Path, tmp_path: Path
) -> None:
    assert _run(shop).exit_code == 0
    before = _file(shop).read_bytes()
    _drop(tmp_path, "CustomerVersion")
    result = _run(shop)
    assert result.exit_code == 1
    assert _file(shop).read_bytes() == before
    assert result.stdout == ""
    assert result.stderr.splitlines() == [
        f"{len(EXPECTED)} probes run, {len(VERSION)} failed: probes/results/shop@{DAY}.jsonl "
        f"holds a count of an earlier run for {len(VERSION)} of the failed; no file written",
        *[f"  failed {probe}: its count is kept" for probe in VERSION],
    ]


def test_a_run_for_another_day_does_not_read_the_file_of_this_one(
    shop: Path, tmp_path: Path
) -> None:
    assert _run(shop).exit_code == 0
    before = _file(shop).read_bytes()
    _drop(tmp_path, "CustomerVersion")
    result = _run(shop, "2026-10-24")
    assert result.exit_code == 1
    assert _failed(_file(shop, "2026-10-24")) == VERSION
    assert _file(shop).read_bytes() == before


def test_only_the_failed_probes_that_held_a_count_are_said_to_be_kept(
    shop: Path, tmp_path: Path
) -> None:
    _drop(tmp_path, "CustomerVersion")
    assert _run(shop).exit_code == 1
    first = _file(shop).read_bytes()
    _drop(tmp_path, "Order")
    result = _run(shop)
    assert result.exit_code == 1
    assert _file(shop).read_bytes() == first
    said = result.stderr.splitlines()
    kept = [line for line in said[1:] if line.endswith(": its count is kept")]
    assert kept and all("order" in line for line in kept)
    assert said[0].endswith(f"for {len(kept)} of the failed; no file written")
    assert [line for line in said[1:] if line not in kept] == [
        f"  failed {probe}" for probe in VERSION
    ]


def test_a_failure_that_loses_no_count_replaces_the_file(shop: Path, tmp_path: Path) -> None:
    _drop(tmp_path, "CustomerVersion")
    assert _run(shop).exit_code == 1
    result = runner.invoke(
        app,
        [
            "probe",
            "run",
            "--root",
            str(shop),
            "--source",
            "shop",
            "--date",
            DAY,
            "--environment",
            "test",
        ],
    )
    assert result.exit_code == 1
    assert _lines(_file(shop))[0]["environment"] == "test"
    assert _failed(_file(shop)) == VERSION
    assert result.stderr.splitlines() == [f"  failed {probe}" for probe in VERSION]


@pytest.mark.parametrize(
    "text",
    ["", "not json\n", "[1, 2]\n", '{"probe": 7, "measurement": {}}\n'],
    ids=["empty", "no-json", "a-list", "probe-is-no-text"],
)
def test_a_file_that_does_not_read_holds_no_count(shop: Path, tmp_path: Path, text: str) -> None:
    _file(shop).parent.mkdir(parents=True, exist_ok=True)
    _file(shop).write_text(text, encoding="utf-8")
    _drop(tmp_path, "CustomerVersion")
    assert _run(shop).exit_code == 1
    assert _failed(_file(shop)) == VERSION


def test_an_error_line_of_the_earlier_run_is_no_count(shop: Path, tmp_path: Path) -> None:
    assert _run(shop).exit_code == 0
    kept = [
        line if str(line.get("probe")) not in VERSION else {"probe": line["probe"], "error": "x"}
        for line in _lines(_file(shop))
    ]
    _file(shop).write_text("".join(json.dumps(k) + "\n" for k in kept), encoding="utf-8")
    _drop(tmp_path, "CustomerVersion")
    result = _run(shop)
    assert result.exit_code == 1
    assert result.stdout != ""
    assert {str(line.get("error")) for line in _lines(_file(shop))[1:] if "error" in line} == {
        "QUERY FAILED"
    }
