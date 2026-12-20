"""The fingerprint of an accepted run (D-027) is the same on every system. A run accepted on
Linux records it; a checkout on Windows, where git writes text files with CRLF line ends, must
give it byte for byte, or every accepted run would be stale there. The ``installed`` job makes
the same comparison on Windows and macOS with the published package (#22)."""

import fnmatch
import json
import shutil
from pathlib import Path

import pytest

from factmodel.equivalence.fingerprint import fingerprint
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ("chinook", "qcew", "tpch")
# what .gitattributes keeps byte for byte (D-016); git converts every other text file
KEPT = "examples/*/sources/codelists/*.csv"


def _accepted(root: Path) -> dict[str, dict[str, object]]:
    path = root / "equivalence" / "accepted.json"
    if not path.is_file():
        return {}
    layers: dict[str, dict[str, object]] = json.loads(path.read_text(encoding="utf-8"))["layers"]
    return layers


RUNS = [(e, layer) for e in EXAMPLES for layer in sorted(_accepted(ROOT / "examples" / e))]


def _windows_checkout(example: str, out: Path) -> Path:
    """The example as git writes it on Windows (``core.autocrlf true``, the runner's default):
    each text file with CRLF line ends, a file .gitattributes marks ``-text`` as it is."""
    root = out / example
    shutil.copytree(ROOT / "examples" / example, root)
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = f"examples/{path.relative_to(out).as_posix()}"
        data = path.read_bytes()
        if fnmatch.fnmatch(rel, KEPT) or b"\0" in data:
            continue
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        path.write_bytes(data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    return root


def test_the_examples_hold_accepted_runs() -> None:
    assert ("chinook", "customer-purchases") in RUNS
    assert ("qcew", "employment-wages") in RUNS


@pytest.mark.parametrize(("example", "layer"), RUNS)
def test_the_files_give_the_fingerprint_the_accepted_run_records(example: str, layer: str) -> None:
    root = ROOT / "examples" / example
    recorded = _accepted(root)[layer]["fingerprint"]
    assert fingerprint(root, load_model(root), layer) == recorded


@pytest.mark.parametrize(("example", "layer"), RUNS)
def test_crlf_line_ends_give_the_same_fingerprint(example: str, layer: str, tmp_path: Path) -> None:
    root = _windows_checkout(example, tmp_path)
    consumer = root / "consumers"
    assert any(b"\r\n" in p.read_bytes() for p in consumer.rglob("*.py")), "nothing converted"
    recorded = _accepted(ROOT / "examples" / example)[layer]["fingerprint"]
    assert fingerprint(root, load_model(root), layer) == recorded


@pytest.mark.parametrize("example", EXAMPLES)
def test_the_gate_passes_on_a_checkout_with_crlf_line_ends(example: str, tmp_path: Path) -> None:
    report = run_gate(_windows_checkout(example, tmp_path))
    assert report.passed, list(report.lines())
