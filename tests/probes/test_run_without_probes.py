"""A probe run that has nothing to run writes no file and is not a success.

``fact probe run`` wrote ``probes/results/<source>@<day>.jsonl`` with the header line only
when the source had no probe, and returned 0. A results file of the same source and day was
replaced, so the results of the earlier run were lost. Now the command says why it has no
probe to run, returns 1 and leaves the folder as it was.
"""

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.io.yaml_strict import load
from tests.model.helpers import dump
from tests.probes.helpers import build_model, create_sqlite

runner = CliRunner()
QCEW = Path(__file__).resolve().parents[2] / "examples" / "qcew"
DAY = "2026-10-27"


def _run(root: Path, source: str, day: str = DAY) -> tuple[int, list[str]]:
    result = runner.invoke(
        app, ["probe", "run", "--root", str(root), "--source", source, "--date", day]
    )
    return result.exit_code, result.output.splitlines()


def _results(root: Path) -> dict[str, bytes]:
    folder = root / "probes" / "results"
    return {p.name: p.read_bytes() for p in sorted(folder.glob("*"))} if folder.exists() else {}


@pytest.fixture
def qcew(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The QCEW example: its entities follow ``qcew-duckdb-real``, so ``qcew-sqlite`` has no
    probe, and it holds a results file of ``qcew-sqlite`` for ``DAY``."""
    root = tmp_path / "qcew"
    shutil.copytree(QCEW, root)
    monkeypatch.setenv("FACT_DSN_QCEW_SQLITE", "sqlite://")
    return root


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = build_model(tmp_path)
    monkeypatch.setenv("FACT_TEST_SHOP_DSN", create_sqlite(tmp_path / "shop.db"))
    return root


def test_a_results_file_of_the_same_day_is_kept_when_the_source_has_no_probe(qcew: Path) -> None:
    before = _results(qcew)
    kept = before[f"qcew-sqlite@{DAY}.jsonl"]
    assert len(kept.splitlines()) > 1
    code, said = _run(qcew, "qcew-sqlite")
    assert code == 1
    assert said == [
        "no probe to run for source 'qcew-sqlite': no entity of the model is bound to it; "
        "no file written"
    ]
    assert _results(qcew) == before


def test_no_file_is_made_for_a_day_without_one(qcew: Path) -> None:
    before = _results(qcew)
    code, _ = _run(qcew, "qcew-sqlite", "2026-12-01")
    assert code == 1
    assert _results(qcew) == before


def test_a_source_with_entities_and_no_probe_is_told_to_generate_them(shop: Path) -> None:
    code, said = _run(shop, "shop")
    assert code == 1
    assert said == [
        "no probe to run for source 'shop': no probe of the model tests an entity bound to it; "
        "run fact probe generate; no file written"
    ]
    assert _results(shop) == {}


def test_probes_that_the_dialect_cannot_run_are_not_a_run(shop: Path) -> None:
    assert runner.invoke(app, ["probe", "generate", "--root", str(shop)]).exit_code == 0
    code, _ = _run(shop, "shop")
    assert code == 0
    path = shop / "probes" / "results" / f"shop@{DAY}.jsonl"
    kept = path.read_bytes()
    probes = sorted((shop / "probes").glob("*.yaml"))
    for file in probes:
        doc = load(file).data
        doc["unsupported_on_dialect"] = ["sqlite"]
        file.write_text(dump(doc), encoding="utf-8")
    code, said = _run(shop, "shop")
    assert code == 1
    assert said == [
        f"no probe to run for source 'shop': none of its {len(probes)} probes is supported on "
        "dialect 'sqlite'; no file written"
    ]
    assert path.read_bytes() == kept


def test_a_run_with_probes_still_writes_its_file(shop: Path) -> None:
    assert runner.invoke(app, ["probe", "generate", "--root", str(shop)]).exit_code == 0
    code, said = _run(shop, "shop")
    assert code == 0
    assert said[-1].endswith(f"probes/results/shop@{DAY}.jsonl")
    assert len((shop / "probes" / "results" / f"shop@{DAY}.jsonl").read_text().splitlines()) > 1
