"""D-027: an accepted run proves the layer, the consumer and the corpus as they were when the
run was made. Each change that matters names its part; each change that does not leaves the
gate passing."""

import json
import re
import shutil
from pathlib import Path

import pytest

from factmodel.core.derived import layer_files, write_files
from factmodel.equivalence import harness
from factmodel.equivalence.fingerprint import PARTS, SCHEME, consumer_files, fingerprint
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model

CASES = Path(__file__).resolve().parents[1] / "fixtures" / "hard-cases"
LAYER = "semantic/employment/layer.yaml"
CONSUMER = "semantic/employment/consumer.yaml"
CORPUS = "semantic/employment/corpus"
COMPILE = "consumers/employment-sql/compile.py"
ENTITY = "physical/entities/employment.yaml"
ITEMS = {
    "total-2024": "kind: total\n  year: 2024",
    "total-2025": "kind: total\n  year: 2025",
}


def _item(item_id: str, request: str, extra: str = "") -> str:
    return (
        f"id: {item_id}\nrequest:\n  {request}\n"
        "reference: SELECT SUM(employment.employment) FROM employment\n"
        f"mode: same_rows\n{extra}"
    )


def _stamp(root: Path) -> None:
    """Accept a run whose fingerprint is that of the files now, keeping its other keys."""
    path = root / "equivalence" / "accepted.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    run = data["layers"]["employment"]
    run["items"] = {i: {"mode": "same_rows", "outcome": "pass"} for i in ITEMS}
    model = load_model(root)
    run["fingerprint"] = fingerprint(root, model, "employment")
    run["consumer_files"] = consumer_files(root, model, "employment")
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """layer-untested with a consumer interface and a corpus, accepted as it is."""
    out = tmp_path / "model"
    shutil.copytree(CASES / "layer-untested", out, ignore=shutil.ignore_patterns("expected"))
    (out / COMPILE).parent.mkdir(parents=True)
    (out / COMPILE).write_text("def compile(request, layer):\n    return None\n", "utf-8")
    (out / Path(COMPILE).parent / "helpers.py").write_text("LIMIT = 10\n", "utf-8")
    consumer = out / CONSUMER
    consumer.write_text(
        consumer.read_text(encoding="utf-8")
        + f"corpus:\n  location: corpus\nthreshold: 0.9\ninterface: {COMPILE}:compile\n",
        encoding="utf-8",
    )
    (out / CORPUS).mkdir()
    for item_id, request in ITEMS.items():
        (out / CORPUS / f"{item_id}.yaml").write_text(_item(item_id, request), "utf-8")
    _stamp(out)
    assert _codes(out) == []
    return out


def _codes(root: Path) -> list[str]:
    report = run_gate(root)
    assert report.failed in ([], ["layers"]), list(report.lines())
    stage = next(s for s in report.stages if s.name == "layers")
    return [i.code for i in stage.issues]


def _messages(root: Path) -> list[str]:
    stage = next(s for s in run_gate(root).stages if s.name == "layers")
    return [i.message for i in stage.issues]


def _edit(root: Path, rel: str, old: str, new: str) -> None:
    path = root / rel
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _add_hazard(root: Path) -> None:
    source = root / "registers" / "hazards" / "H-0001.yaml"
    text = source.read_text(encoding="utf-8").replace("H-0001", "H-0002")
    (root / "registers" / "hazards" / "H-0002.yaml").write_text(text, encoding="utf-8")
    _edit(root, LAYER, "hazards: [H-0001]\nuntested", "hazards: [H-0001, H-0002]\nuntested")


def _join(root: Path) -> None:
    old = "join: employment.area_code = areas.area_code"
    _edit(root, ENTITY, old, "join: areas.area_code = employment.area_code")
    write_files(root, layer_files(load_model(root)))  # what fact project writes


CHANGES = {
    "measure expression": (
        "layer",
        lambda r: _edit(
            r, LAYER, "expression: employment.employment", "expression: employment.prior_year"
        ),
    ),
    "concept": (
        "layer",
        lambda r: _edit(r, LAYER, "field: areas.area_code", "field: areas.area_title"),
    ),
    "default filter": (
        "layer",
        lambda r: _edit(
            r,
            LAYER,
            "- entity: areas\n  current_row_rule: null\n",
            "- entity: areas\n  current_row_rule: null\n  default_filters: [area]\n",
        ),
    ),
    "hazard reference": ("layer", _add_hazard),
    "join condition": ("physical", lambda r: _join(r)),
    "physical_name": (
        "physical",
        lambda r: _edit(r, ENTITY, "physical_name: stats.employment", "physical_name: stats.jobs"),
    ),
    "consumer file": ("consumer", lambda r: _edit(r, COMPILE, "return None", "return ''")),
    "another consumer file": (
        "consumer",
        lambda r: _edit(r, str(Path(COMPILE).parent / "helpers.py"), "10", "20"),
    ),
    "threshold": ("consumer", lambda r: _edit(r, CONSUMER, "threshold: 0.9", "threshold: 0.8")),
    "corpus reference": (
        "corpus",
        lambda r: _edit(r, f"{CORPUS}/total-2024.yaml", "SUM(", "MAX("),
    ),
    "corpus request": (
        "corpus",
        lambda r: _edit(r, f"{CORPUS}/total-2024.yaml", "year: 2024", "year: 2023"),
    ),
    "corpus known_gap": (
        "corpus",
        lambda r: _edit(
            r, f"{CORPUS}/total-2024.yaml", "mode: same_rows\n", "mode: same_rows\nknown_gap: x\n"
        ),
    ),
    "corpus mode": (
        "corpus",
        lambda r: _edit(r, f"{CORPUS}/total-2024.yaml", "mode: same_rows", "mode: same_count"),
    ),
    "corpus finding": ("corpus", lambda r: _name_a_finding(r)),
}


def _name_a_finding(root: Path) -> None:
    """The item names a finding the model holds: a finding that is no entry fails registers."""
    finding = root / "registers" / "findings" / "F-0001.yaml"
    finding.parent.mkdir(parents=True, exist_ok=True)
    finding.write_text(
        "kind: finding\nid: F-0001\ntitle: The total of 2024 is not yet right\nstatus: open\n"
        "opened_on: '2026-12-20'\ndescription: The consumer gives another total.\n",
        encoding="utf-8",
    )
    _edit(
        root, f"{CORPUS}/total-2024.yaml", "mode: same_rows\n", "mode: same_rows\nfinding: F-0001\n"
    )


@pytest.mark.parametrize("change", sorted(CHANGES))
def test_a_change_that_matters_names_its_part(root: Path, change: str) -> None:
    part, edit = CHANGES[change]
    edit(root)
    assert _codes(root) == ["stale_accepted"]
    message = _messages(root)[0]
    assert re.search(rf": {part}( \([^)]*\))? changed$", message), message


def test_an_added_and_a_removed_item_are_named(root: Path) -> None:
    (root / CORPUS / "total-2026.yaml").write_text(
        _item("total-2026", "kind: total\n  year: 2026"), "utf-8"
    )
    assert _codes(root) == ["stale_accepted"]
    assert _messages(root)[0].endswith(": corpus (added total-2026) changed")
    (root / CORPUS / "total-2025.yaml").unlink()
    assert _messages(root)[0].endswith(": corpus (added total-2026; removed total-2025) changed")
    (root / CORPUS / "total-2026.yaml").unlink()
    assert _messages(root)[0].endswith(": corpus (removed total-2025) changed")


def test_several_parts_are_named_together(root: Path) -> None:
    CHANGES["threshold"][1](root)
    CHANGES["concept"][1](root)
    assert _messages(root)[0].endswith(f": layer, consumer (changed {CONSUMER}) changed")


def _status_edit(r: Path) -> None:
    # the run was stamped as reviewed; a draft is exempt, so stamp as draft and review after
    _edit(r, LAYER, "status: reviewed", "status: draft")
    _stamp(r)
    _edit(r, LAYER, "status: draft", "status: reviewed")


HARMLESS = {
    "status": _status_edit,
    "untested entry": lambda r: _edit(
        r, LAYER, "reason: Only the join", "reason: Nothing but the join"
    ),
    "yaml comment": lambda r: _edit(r, LAYER, "entities:\n", "# what the layer reads\nentities:\n"),
    "key order": lambda r: _edit(
        r,
        LAYER,
        "purpose: Employment by area and industry.\nconsumer: employment-sql\n",
        "consumer: employment-sql\npurpose: Employment by area and industry.\n",
    ),
    "consumer.yaml layout": lambda r: _edit(r, CONSUMER, "threshold: 0.9", "threshold:   0.90"),
    "corpus note": lambda r: _edit(
        r, f"{CORPUS}/total-2024.yaml", "mode: same_rows\n", "mode: same_rows\nnote: Why.\n"
    ),
    "corpus tags": lambda r: _edit(
        r, f"{CORPUS}/total-2024.yaml", "mode: same_rows\n", "mode: same_rows\ntags: [totals]\n"
    ),
    "a dot file and a cache": lambda r: [
        (r / Path(COMPILE).parent / ".notes").write_text("x", "utf-8"),
        (r / Path(COMPILE).parent / "__pycache__").mkdir(),
        (r / Path(COMPILE).parent / "__pycache__" / "compile.pyc").write_bytes(b"\0"),
    ],
}


@pytest.mark.parametrize("change", sorted(HARMLESS))
def test_a_change_that_does_not_matter_keeps_the_gate_passing(root: Path, change: str) -> None:
    HARMLESS[change](root)
    assert _codes(root) == []


def test_crlf_and_lf_give_one_hash(root: Path) -> None:
    before = fingerprint(root, load_model(root), "employment")
    path = root / COMPILE
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert fingerprint(root, load_model(root), "employment") == before


def test_a_scheme_and_four_sha256_hex_strings(root: Path) -> None:
    prints = fingerprint(root, load_model(root), "employment")
    assert prints.pop("scheme") == SCHEME == 1
    assert tuple(sorted(prints)) == tuple(sorted(PARTS))
    assert all(len(v) == 64 and set(v) <= set("0123456789abcdef") for v in prints.values())
    # only hashes: no request or reference text
    assert "2024" not in json.dumps(prints).replace(prints["corpus"], "")


def test_a_draft_layer_is_exempt(root: Path) -> None:
    _edit(root, LAYER, "status: reviewed", "status: draft")
    CHANGES["measure expression"][1](root)
    assert _codes(root) == []


def test_d023_checks_are_skipped_while_the_run_is_stale(root: Path) -> None:
    # a stale untested entry, but the run no longer describes the layer: one issue only
    _edit(
        root,
        LAYER,
        "untested:\n",
        "untested:\n- kind: measure\n  id: employment\n  reason: Stale.\n",
    )
    CHANGES["threshold"][1](root)
    assert _codes(root) == ["stale_accepted"]
    # an entry for an element that is not in the layer is still reported
    _edit(root, LAYER, "untested:\n", "untested:\n- kind: entity\n  id: nothing\n  reason: X.\n")
    assert sorted(_codes(root)) == ["stale_accepted", "unknown_untested"]


def test_accept_refuses_a_last_run_the_files_no_longer_match(root: Path) -> None:
    path = root / harness.LAST_RUN
    run = json.loads((root / harness.ACCEPTED).read_text(encoding="utf-8"))["layers"]
    path.write_text(json.dumps({"layers": run}), encoding="utf-8")
    assert not harness.accept(root, "employment")  # already accepted, files match
    CHANGES["corpus request"][1](root)
    with pytest.raises(harness.EquivalenceError, match=r"other files \(corpus\); run"):
        harness.accept(root, "employment")
    del run["employment"]["fingerprint"]
    path.write_text(json.dumps({"layers": run}), encoding="utf-8")
    with pytest.raises(harness.EquivalenceError, match="holds no fingerprint; run"):
        harness.accept(root, "employment")


def _set_accepted(root: Path, change: object) -> None:
    path = root / harness.ACCEPTED
    data = json.loads(path.read_text(encoding="utf-8"))
    run = data["layers"]["employment"]
    if callable(change):
        change(run)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


@pytest.mark.parametrize("scheme", [None, 0, 2, "1"])
def test_a_fingerprint_of_another_scheme_is_no_fingerprint(root: Path, scheme: object) -> None:
    def edit(run: dict[str, dict[str, object]]) -> None:
        if scheme is None:
            del run["fingerprint"]["scheme"]
        else:
            run["fingerprint"]["scheme"] = scheme

    _set_accepted(root, edit)
    CHANGES["measure expression"][1](root)  # a changed file too: still no_fingerprint
    assert _codes(root) == ["no_fingerprint"]
    assert "holds a fingerprint made by" in _messages(root)[0]
    assert f"not scheme {SCHEME}" in _messages(root)[0]
    last = root / harness.LAST_RUN
    last.write_text((root / harness.ACCEPTED).read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(harness.EquivalenceError, match="holds a fingerprint made by"):
        harness.accept(root, "employment")


def test_the_consumer_files_that_changed_are_named(root: Path) -> None:
    folder = Path(COMPILE).parent
    (root / folder / "compile.py.orig").write_text("old\n", "utf-8")
    assert _messages(root)[0].endswith(f": consumer (added {folder}/compile.py.orig) changed")
    (root / folder / "compile.py.orig").unlink()
    (root / folder / "helpers.py").unlink()
    _edit(root, COMPILE, "return None", "return ''")
    assert _messages(root)[0].endswith(
        f": consumer (removed {folder}/helpers.py; changed {COMPILE}) changed"
    )


def test_an_untracked_scratch_file_accepted_then_removed_is_named(root: Path) -> None:
    """A file next to the interface counts whether git tracks it or not: accepted with it, a
    clean checkout without it is stale, and the message names it."""
    scratch = root / Path(COMPILE).parent / "compile.py.orig"
    scratch.write_text("old\n", "utf-8")
    _stamp(root)
    assert _codes(root) == []
    scratch.unlink()
    assert _codes(root) == ["stale_accepted"]
    message = _messages(root)[0]
    assert message.endswith(f"consumer (removed {Path(COMPILE).parent}/compile.py.orig) changed")


def _pin(root: Path, pin: str) -> None:
    _edit(root, CONSUMER, "  location: corpus\n", f"  location: corpus\n  pin: {pin}\n")


def test_a_corpus_kept_outside_is_named_by_its_pin(root: Path, tmp_path: Path) -> None:
    _pin(root, "questions@2026-11-30")
    outside = tmp_path / "outside"
    shutil.move(root / CORPUS, outside)
    # a run on the outside folder records its corpus hash; nothing compares it
    _stamp(root)
    _set_accepted(
        root,
        lambda run: run["fingerprint"].update(
            corpus=fingerprint(root, load_model(root), "employment", outside)["corpus"]
        ),
    )
    assert _codes(root) == []
    last = root / harness.LAST_RUN
    last.write_text((root / harness.ACCEPTED).read_text(encoding="utf-8"), encoding="utf-8")
    assert not harness.accept(root, "employment")
    # a new pin is a change of consumer.yaml
    _edit(root, CONSUMER, "pin: questions@2026-11-30", "pin: questions@2026-12-01")
    assert _codes(root) == ["stale_accepted"]
    assert _messages(root)[0].endswith(f": consumer (changed {CONSUMER}) changed")
    with pytest.raises(harness.EquivalenceError, match=r"other files \(consumer"):
        harness.accept(root, "employment")


def test_a_corpus_without_a_pin_is_compared_and_with_one_is_not(root: Path) -> None:
    CHANGES["corpus mode"][1](root)
    assert _codes(root) == ["stale_accepted"]
    _pin(root, "questions@2026-11-30")
    assert _messages(root)[0].endswith(f": consumer (changed {CONSUMER}) changed")


def test_accept_refuses_a_consumer_that_names_no_corpus(root: Path) -> None:
    last = root / harness.LAST_RUN
    last.write_text((root / harness.ACCEPTED).read_text(encoding="utf-8"), encoding="utf-8")
    _edit(root, CONSUMER, "corpus:\n  location: corpus\n", "")
    with pytest.raises(harness.EquivalenceError) as error:
        harness.accept(root, "employment")
    message = str(error.value)
    assert "names no corpus" in message
    assert "by location, or by location and pin" in message
    assert "run fact equivalence run again" not in message
