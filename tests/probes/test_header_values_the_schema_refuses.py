"""A header value that the evidence schema refuses stops the command before it writes.

``fact probe run`` wrote ``--environment``, ``--data-quality`` and ``--date`` into the header of
its results file as they were typed, and ``fact probe intake`` copied the header into each
evidence record. A value the schema refuses gave one record per probe that does not load, with
exit 0 from both commands. Now each of them names the key and the value and writes nothing.
"""

import json
from collections.abc import Mapping
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from factmodel import cli, vocabulary
from factmodel.cli import app
from tests.probes.helpers import EXPECTED, build_model, create_sqlite

runner = CliRunner()
HEADER = {
    "source": "shop",
    "pin": "sqlite:shop@2026-10-23",
    "environment": "local",
    "data_quality": "synthetic",
    "ran_on": "2026-10-23",
}
REFUSED = [
    ("environment", "Prod EU"),
    ("data_quality", "prod"),
    ("ran_on", "23.10.2026"),
    ("pin", "nopin"),
    ("source", "Chinook SQLite"),
    # what `$` of a pattern lets through at the end of a text
    ("environment", "prod\n"),
    ("ran_on", "2026-10-23\n"),
    # half of a character pair: the form takes it, no reader does
    ("pin", "sqlite:\ud800@2026-10-23"),
]
# the schema asks for a text, so a JSON value that only looks like one is refused as written
NOT_TEXT = [
    ("environment", 123, "123"),
    ("source", 123, "123"),
    ("ran_on", 20261023, "20261023"),
    ("pin", ["a@b"], '["a@b"]'),
    ("environment", True, "true"),
    ("environment", float("nan"), "NaN"),
    ("environment", 0, "0"),
    ("data_quality", {}, "{}"),
]
OPTIONS = {"--environment": "local", "--data-quality": "synthetic", "--date": "2026-10-23"}
REFUSED_OPTIONS = [
    ("--environment", "Prod EU"),
    ("--environment", ""),
    ("--data-quality", "prod"),
    ("--data-quality", ""),
    ("--date", "23.10.2026"),
    # an empty shell variable is a value that was given, not a date that was left out
    ("--date", ""),
]


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = build_model(tmp_path)
    monkeypatch.setenv("FACT_TEST_SHOP_DSN", create_sqlite(tmp_path / "shop.db"))
    assert runner.invoke(app, ["probe", "generate", "--root", str(root)]).exit_code == 0
    return root


@pytest.fixture
def no_query(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test when a query is run. A database that cannot be opened is not enough:
    ``measure`` turns that into error lines, so a check behind it would still pass."""

    def measure(*_: object) -> None:
        pytest.fail("a query was run")

    monkeypatch.setattr(cli.sql_adapter, "measure", measure)


def _files(root: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


def _intake(root: Path, header: Mapping[str, object]) -> tuple[Result, Path]:
    path = root.parent / "results.jsonl"
    lines = [header, *({"probe": p, "measurement": m} for p, m in EXPECTED.items())]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return runner.invoke(app, ["probe", "intake", "--root", str(root), str(path)]), path


def _run(root: Path, **changed: str) -> Result:
    options = {**OPTIONS, **changed}
    call = ["probe", "run", "--root", str(root), "--source", "shop"]
    return runner.invoke(app, [*call, *(part for pair in options.items() for part in pair)])


@pytest.mark.parametrize(("key", "value"), REFUSED)
def test_intake_stops_on_a_header_value_the_schema_refuses(
    shop: Path, key: str, value: str
) -> None:
    before = _files(shop)
    result, path = _intake(shop, {**HEADER, key: value})
    assert result.exit_code == 1
    assert result.stdout == ""
    (line,) = result.stderr.splitlines()
    assert line.startswith(f"{path}: ")
    assert f"{key} {value!r}" in line
    assert _files(shop) == before


@pytest.mark.parametrize(("key", "value", "written"), NOT_TEXT)
def test_intake_stops_on_a_header_value_that_is_no_text(
    shop: Path, key: str, value: object, written: str
) -> None:
    before = _files(shop)
    result, _ = _intake(shop, {**HEADER, key: value})
    assert result.exit_code == 1
    assert result.stdout == ""
    assert f"{key} {written} is not a text" in result.stderr
    assert _files(shop) == before


@pytest.mark.parametrize("key", ["environment", "source"])
def test_intake_takes_a_text_of_digits(shop: Path, key: str) -> None:
    result, _ = _intake(shop, {**HEADER, key: "123"})
    assert result.exit_code == 0, result.output
    record = (shop / "evidence" / "probes" / "row-count-order@2026-10-23.yaml").read_text("utf-8")
    assert f"{key}: '123'" in record


@pytest.mark.parametrize("value", [None, ""])
def test_intake_calls_a_null_or_empty_header_value_missing(shop: Path, value: object) -> None:
    result, path = _intake(shop, {**HEADER, "environment": value})
    assert result.exit_code == 1
    assert result.stderr == f"{path}: the header line lacks ['environment']\n"


def test_intake_names_every_refused_header_value_in_one_run(shop: Path) -> None:
    before = _files(shop)
    result, _ = _intake(shop, {**HEADER, "environment": "Prod EU", "data_quality": "prod"})
    assert result.exit_code == 1
    assert "environment 'Prod EU'" in result.stderr
    assert "data_quality 'prod'" in result.stderr
    assert "ran_on" not in result.stderr
    assert _files(shop) == before


def test_intake_still_names_a_missing_header_key_first(shop: Path) -> None:
    header = {k: v for k, v in HEADER.items() if k != "pin"} | {"environment": "Prod EU"}
    result, path = _intake(shop, header)
    assert result.exit_code == 1
    assert result.stderr == f"{path}: the header line lacks ['pin']\n"


@pytest.mark.parametrize("quality", vocabulary.load()["data_quality"])
def test_intake_takes_each_data_quality_of_the_vocabulary(shop: Path, quality: str) -> None:
    result, _ = _intake(shop, {**HEADER, "data_quality": quality})
    assert result.exit_code == 0, result.output
    assert (shop / "evidence" / "probes" / "row-count-order@2026-10-23.yaml").is_file()


@pytest.mark.usefixtures("no_query")
@pytest.mark.parametrize("database", ["there", "not there"])
@pytest.mark.parametrize(("option", "value"), REFUSED_OPTIONS)
def test_run_refuses_an_option_value_before_it_queries(
    shop: Path, monkeypatch: pytest.MonkeyPatch, option: str, value: str, database: str
) -> None:
    if database == "not there":
        missing = shop.parent / "no-such-folder" / "shop.db"
        monkeypatch.setenv("FACT_TEST_SHOP_DSN", f"sqlite:///{missing}")
    before = _files(shop)
    result = _run(shop, **{option: value})
    assert result.exit_code == 2
    assert result.stdout == ""
    (line,) = result.stderr.splitlines()
    assert line.startswith(f"{option} {value!r}")
    assert _files(shop) == before


def test_run_names_every_refused_option(shop: Path) -> None:
    result = _run(shop, **{"--environment": "Prod EU", "--date": "23.10.2026"})
    assert result.exit_code == 2
    assert [line.split(" ", 1)[0] for line in result.stderr.splitlines()] == [
        "--environment",
        "--date",
    ]


def test_run_takes_its_defaults(shop: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "today", lambda: "2026-10-24")
    result = runner.invoke(app, ["probe", "run", "--root", str(shop), "--source", "shop"])
    assert result.exit_code == 0, result.output
    path = shop / "probes" / "results" / "shop@2026-10-24.jsonl"
    header = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert (header["environment"], header["data_quality"]) == ("prod", "unknown")
    assert header["ran_on"] == "2026-10-24"


@pytest.mark.usefixtures("no_query")
def test_run_refuses_a_pin_the_source_gives_before_it_queries(shop: Path) -> None:
    source = shop / "sources" / "shop.yaml"
    source.write_text(source.read_text(encoding="utf-8") + "location: |\n  shop\n", "utf-8")
    before = _files(shop)
    result = _run(shop)
    assert result.exit_code == 1
    assert result.stdout == ""
    (line,) = result.stderr.splitlines()
    assert line.startswith("source shop: ")
    assert line.endswith("; no probe run, no file written")
    assert repr("sqlite:shop\n@2026-10-23") in line
    assert _files(shop) == before
