"""The bench prototype on the Chinook example, with no model: recorded stub answers, the
layer's consumer and a command that prints a fixed query."""

import importlib.util
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from factmodel import bench
from factmodel.bench.agents import command_source
from factmodel.cli import app
from factmodel.equivalence import compare, harness
from factmodel.model.loader import load_model
from tests.bench import stub

ROOT = stub.ROOT
LAYER = stub.LAYER
DAY = "2026-12-23"
runner = CliRunner()


@pytest.fixture(scope="module")
def db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("bench") / "chinook.db"
    spec = importlib.util.spec_from_file_location("chinook_seed_bench", ROOT / "seed" / "seed.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.load_sqlite(path)
    return path


def _run(
    db: Path, sources: dict[str, bench.Source], root: Path = ROOT, runs: int = 5
) -> bench.Result:
    return bench.run(
        root,
        load_model(root),
        LAYER,
        sources=sources,
        url=f"sqlite:///{db}",
        source="chinook-sqlite",
        dialect="sqlite",
        ran_on=DAY,
        runs=runs,
    )


def _stubs() -> dict[str, bench.Source]:
    return dict.fromkeys(stub.MODELS, bench.recorded_source(stub.KEPT))


def test_the_kept_stub_answers_are_what_the_script_writes() -> None:
    assert stub.KEPT.read_text(encoding="utf-8") == stub.text()


def test_the_consumer_passes_every_item_on_both_arms(db: Path) -> None:
    root = ROOT
    setup = harness.setup(root, load_model(root), LAYER)
    result = _run(db, {"consumer": bench.consumer_source(root, setup, "sqlite")}, runs=2)
    assert len(result.scored) == 31 and not result.not_scored
    for cell in result.cells:
        assert cell.count("stable_pass") == 31


def test_every_verdict_appears_and_the_first_question_is_answered_first(db: Path) -> None:
    result = _run(db, _stubs())
    cheap = result.cell("stub-cheap", "layer")
    assert cheap.count("flaky") == 5 and cheap.count("stable_pass") == 26
    assert result.cell("stub-cheap", "schema").count("error") == 1
    assert result.cell("stub-frontier", "layer").count("stable_pass") == 31
    naive = result.cell("stub-cheap", "schema")
    assert 0 < naive.count("stable_pass") < naive.count("stable_fail")
    text = bench.report(result, cheap="stub-cheap", frontier="stub-frontier")
    lines = text.splitlines()
    assert lines[2].startswith("Can the cheap model with the layer replace the frontier model?")
    assert lines[3].endswith("26 of 31") and lines[5].endswith("31 of 31")
    assert "(estimated)" in text  # the stub answers carry no token count
    record = result.record()
    assert record["cells"][0]["counts"].keys() == set(bench.VERDICTS)
    assert sum(record["cells"][0]["counts"].values()) == 31


def test_a_naive_answer_that_passes_is_named(db: Path) -> None:
    # every seeded Quantity is 1, so a row count is the sum of the quantities: the item
    # cannot tell the two readings apart, and the report says which items are such
    result = _run(db, _stubs())
    assert "tracks-by-genre-2024" in bench.same_everywhere(result)
    assert "tell no source apart" in bench.report(result)


def test_a_broken_scorer_changes_the_result(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    right = _run(db, _stubs()).cell("stub-cheap", "schema")
    for broken in (
        lambda left, right: True,
        lambda left, right: len(list(left)) == len(list(right)),
        lambda left, right: set(map(tuple, left)) == set(map(tuple, right)),
    ):
        monkeypatch.setattr(compare, "same_rows", broken)
        wrong = _run(db, _stubs()).cell("stub-cheap", "schema")
        assert wrong.verdicts() != right.verdicts()


def test_text_that_is_not_one_query_is_never_run(db: Path) -> None:
    for text in (
        "DELETE FROM Invoice",
        "SELECT 1; DROP TABLE Invoice",
        "DROP TABLE Invoice",
        "UPDATE Invoice SET Total = 0",
        "not sql at all (",
        "",
    ):
        assert not bench.reads_only(text, "sqlite")
        assert bench.judge(text, [(1,)], f"sqlite:///{db}", "sqlite") == "error"
    assert bench.reads_only("WITH x AS (SELECT 1 AS n) SELECT n FROM x", "sqlite")
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM Invoice").fetchone()[0] > 0


def test_a_reference_that_read_no_row_is_not_scored(db: Path, tmp_path: Path) -> None:
    root = tmp_path / "chinook"
    shutil.copytree(ROOT, root)
    item = root / "semantic" / LAYER / "corpus" / "21-revenue-genre-5-2024.yaml"
    item.write_text(item.read_text().replace("2024-01-01", "1990-01-01").replace("2025", "1991"))
    setup = harness.setup(root, load_model(root), LAYER)
    result = _run(db, {"consumer": bench.consumer_source(root, setup, "sqlite")}, root=root, runs=1)
    assert result.not_scored == {"revenue-genre-5-2024": "the reference read no row"}
    assert len(result.scored) == 30
    assert "not scored: revenue-genre-5-2024" in bench.report(result)


def test_a_question_is_needed_for_every_item(db: Path, tmp_path: Path) -> None:
    root = tmp_path / "chinook"
    shutil.copytree(ROOT, root)
    path = root / "semantic" / LAYER / bench.QUESTIONS
    kept = json.loads(path.read_text())
    del kept["revenue-by-genre-2024"]
    path.write_text(json.dumps(kept))
    with pytest.raises(bench.BenchError, match="no question for corpus item revenue-by-genre-2024"):
        _run(db, _stubs(), root=root)


def test_the_arms_differ_in_the_layer_alone() -> None:
    given = bench.contexts(ROOT, load_model(ROOT), LAYER, "chinook-sqlite")
    assert given["layer"].startswith(given["schema"])
    assert "measures:" in given["layer"] and "measures:" not in given["schema"]
    assert "table InvoiceLine(" in given["schema"]


def test_a_command_answers_and_its_answers_are_kept(db: Path, tmp_path: Path) -> None:
    script = Path(__file__).with_name("agent_stub.py")
    kept = tmp_path / "answers.jsonl"
    source = bench.recording(command_source(f"{sys.executable} {script}"), kept)
    first = _run(db, {"m": source}, runs=1)
    cell = first.cell("m", "schema")
    assert cell.reported and cell.input_tokens == 7 * 31 and cell.output_tokens == 3 * 31
    again = _run(db, {"m": bench.recorded_source(kept)}, runs=1)
    assert again.record()["cells"] == first.record()["cells"]
    assert (
        _run(db, {"m": command_source("no-such-command-here")}, runs=1)
        .cell("m", "layer")
        .count("error")
        == 31
    )


def _fact(db: Path, monkeypatch: pytest.MonkeyPatch, out: Path, *more: str) -> Result:
    monkeypatch.setenv("FACT_DSN_CHINOOK_SQLITE", f"sqlite:///{db}")
    args = ["bench", "--root", str(ROOT), "--layer", LAYER, "--date", DAY, "--out", str(out)]
    return runner.invoke(app, [*args, *more])


def test_the_command_prints_and_writes(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = _fact(
        db, monkeypatch, tmp_path, "--model", "stub-frontier", "--replay", str(stub.KEPT),
        "--consumer", "--runs", "2",
    )  # fmt: skip
    assert done.exit_code == 0, done.output
    assert "31 items scored, 2 runs each" in done.output
    kept = json.loads((tmp_path / "bench" / "results" / f"chinook-sqlite@{DAY}.json").read_text())
    assert [(c["model"], c["arm"]) for c in kept["cells"]] == [
        ("stub-frontier", "schema"),
        ("stub-frontier", "layer"),
        ("consumer", "schema"),
        ("consumer", "layer"),
    ]
    assert kept["cells"][3]["counts"] == {
        "stable_pass": 31, "flaky": 0, "stable_fail": 0, "error": 0
    }  # fmt: skip
    assert set(kept["contexts"]) == {"schema", "layer"} and len(kept["questions"]) == 31
    assert kept["fingerprint"]
    # nothing was written into the model
    assert not (ROOT / "semantic" / LAYER / "bench" / "results").exists()


def test_an_answer_that_could_not_be_judged_fails_the_command(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = _fact(
        db, monkeypatch, tmp_path, "--model", "stub-frontier", "--model", "stub-cheap",
        "--replay", str(stub.KEPT), "--cheap", "stub-cheap", "--frontier", "stub-frontier",
    )  # fmt: skip
    assert done.exit_code == 1, done.output
    assert "Can the cheap model with the layer replace the frontier model?" in done.output
    assert "not every answer could be judged (error) for stub-cheap/schema" in done.stderr
    assert (tmp_path / "bench" / "results" / f"chinook-sqlite@{DAY}.json").is_file()


def test_the_command_asks_a_command_and_keeps_its_answers(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = Path(__file__).with_name("agent_stub.py")
    first = _fact(
        db, monkeypatch, tmp_path, "--model", "m", "--agent", f"{sys.executable} {script}",
        "--runs", "1",
    )  # fmt: skip
    assert first.exit_code == 0, first.output
    answers = tmp_path / "bench" / "answers" / f"chinook-sqlite@{DAY}.jsonl"
    assert len(answers.read_text().splitlines()) == 62
    result = tmp_path / "bench" / "results" / f"chinook-sqlite@{DAY}.json"
    before = result.read_text()
    again = _fact(
        db, monkeypatch, tmp_path, "--model", "m", "--replay", str(answers), "--runs", "1"
    )
    assert again.exit_code == 0 and result.read_text() == before


@pytest.mark.parametrize(
    ("more", "said"),
    [
        (["--model", "m"], "--model needs --agent"),
        ([], "nothing to ask"),
        (["--model", "m", "--agent", "x", "--replay", "y"], "not both"),
        (["--model", "consumer", "--replay", "y"], "names the consumer"),
        (["--model", "m", "--replay", "y", "--cheap", "n"], "n is not one of the models asked"),
        (["--consumer", "--source", "chinook-pg"], "--any-source"),
        (["--consumer", "--runs", "0"], "at least one answer source and one run"),
        (["--model", "m", "--replay", "no-such-file.jsonl"], "no-such-file.jsonl"),
    ],
)
def test_a_bench_that_cannot_run_says_why(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, more: list[str], said: str
) -> None:
    done = _fact(db, monkeypatch, tmp_path, *more)
    assert done.exit_code == 2, done.output
    assert said in done.stderr
    assert not (tmp_path / "bench" / "results").exists()


def test_a_kept_answers_file_that_does_not_read_is_named(tmp_path: Path) -> None:
    kept = tmp_path / "answers.jsonl"
    kept.write_text('{"model": "m", "arm": "schema", "item": "i", "run": 1, "sql": null}\n[1]\n')
    with pytest.raises(bench.BenchError, match="line 2: not an answer"):
        bench.recorded_source(kept)
