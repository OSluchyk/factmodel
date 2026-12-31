"""Probe dialect knowledge is vocabulary: a dialect added to the maps changes behaviour without a
code change (D-011)."""

import copy
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from factmodel import vocabulary
from factmodel.model.loader import load_model
from factmodel.model.types import Probe
from factmodel.probes import build, generate, json_wrapped
from factmodel.probes.script import script

ROOT = Path(__file__).resolve().parents[2]
HARD = ROOT / "tests" / "fixtures" / "hard-cases"
PROBE = Probe.model_validate(
    {
        "kind": "probe",
        "id": "row-count-orders",
        "probe_kind": "row_count",
        "fact": "orders",
        "dialect": "trino",
        "sql": build.row_count("orders").sql(dialect="trino", identify=True),
    }
)


@pytest.fixture()
def trino_in_maps(monkeypatch: pytest.MonkeyPatch) -> None:
    maps: dict[str, Any] = copy.deepcopy(vocabulary.load_maps())
    maps["dialect_json_wrap"]["trino"] = "row_to_json"
    maps["dialect_runner"]["trino"] = 'trino "${TRINO_URL:?set TRINO_URL}" --output-format JSON'
    maps["dialect_nested_paths"]["trino"] = True
    monkeypatch.setattr(vocabulary, "load_maps", lambda: maps)


def _nested_ids() -> set[str]:
    model = load_model(HARD / "nested-field")
    docs, _ = generate(model.entities, model.sources, {}, default_dialect="trino")
    return {d["id"] for d in docs}


def test_without_maps_the_behaviour_is_neutral() -> None:
    assert json_wrapped(PROBE, "trino") == PROBE.sql
    text, _ = script("shop", "trino", [PROBE])
    assert 'RUN_SQL="${RUN_SQL:?' in text
    assert "join-match-web-events-by-user" not in _nested_ids()


@pytest.mark.usefixtures("trino_in_maps")
def test_a_dialect_added_to_the_maps_changes_rendering() -> None:
    assert json_wrapped(PROBE, "trino") == f"SELECT row_to_json(q) FROM ({PROBE.sql}) AS q"
    text, _ = script("shop", "trino", [PROBE])
    # the default without RUN_SQL, as code of the script and not text that a second shell reads
    assert '\n: "${RUN_SQL:-trino "${TRINO_URL:?set TRINO_URL}" --output-format JSON}"\n' in text
    default = 'trino "${TRINO_URL:?set TRINO_URL}" --output-format JSON'
    assert f'    bash -c "$RUN_SQL"\n  else\n    set +uo pipefail\n    {default}\n' in text
    assert "join-match-web-events-by-user" in _nested_ids()


def _run_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, command: str, **variables: str
) -> subprocess.CompletedProcess[str]:
    maps: dict[str, Any] = copy.deepcopy(vocabulary.load_maps())
    maps["dialect_runner"]["trino"] = command
    monkeypatch.setattr(vocabulary, "load_maps", lambda: maps)
    path = tmp_path / "script.sh"
    path.write_text(script("shop", "trino", [PROBE])[0], encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("RUN_SQL", "TRINO_URL")}
    env |= {"PIN": "x:shop@2026-10-27", **variables}
    return subprocess.run(["bash", str(path)], env=env, capture_output=True, text=True)


def _measurement(done: subprocess.CompletedProcess[str]) -> Any:
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.splitlines()[1])["measurement"]


def test_a_default_command_with_a_pipe_ends_as_its_last_part(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """As the same command does in RUN_SQL: the pipefail of the script does not reach it."""
    command = '(printf \'"%s"\' "${TRINO_URL:?set TRINO_URL}"; false) | cat'
    done = _run_default(monkeypatch, tmp_path, command, TRINO_URL="a ;b")
    assert _measurement(done) == "a ;b"
    done = _run_default(monkeypatch, tmp_path, command, TRINO_URL="a ;b", RUN_SQL=command)
    assert _measurement(done) == "a ;b"


@pytest.mark.parametrize("command", ["", " "])
def test_an_empty_default_command_is_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, command: str
) -> None:
    done = _run_default(monkeypatch, tmp_path, command)
    assert done.returncode == 1 and done.stdout == ""
    assert "set RUN_SQL to a command that prints one JSON object per query" in done.stderr
    done = _run_default(monkeypatch, tmp_path, command, RUN_SQL="echo 7")
    assert _measurement(done) == 7


def test_an_unknown_wrap_strategy_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    maps: dict[str, Any] = copy.deepcopy(vocabulary.load_maps())
    maps["dialect_json_wrap"]["trino"] = "to_json_magic"
    monkeypatch.setattr(vocabulary, "load_maps", lambda: maps)
    with pytest.raises(ValueError, match="unknown strategy"):
        json_wrapped(PROBE, "trino")


def test_dialect_knowledge_is_not_in_the_code() -> None:
    found = subprocess.run(
        [
            "grep",
            "-rnI",
            "--exclude-dir=__pycache__",
            "-e",
            "NESTED_DIALECTS",
            "-e",
            "DEFAULT_RUN_SQL",
            str(ROOT / "src"),
        ],
        capture_output=True,
        text=True,
    )
    assert found.stdout == ""
    for path in (ROOT / "src" / "factmodel" / "probes").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert '"sqlite"' not in text and '"postgres"' not in text, path.name
