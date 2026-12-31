"""One shared set of SQL forms on which a change to factmodel failed before (``cases.yaml``),
taken through each path of factmodel below that can take the form.

Adding a form is one entry of the file. ``reader.py`` says what an entry is, ``tests/engines.py``
how a result is written. The paths:

1. ``render``: the statement bound and rendered as ``fact equivalence`` does it, then run on the
   engine: it gives the result the case holds.
2. ``script``: the statements as one corpus item. The local run and the output of the script,
   run by its shell, each give the outcome the case holds. An item that always passes stands
   beside it, so a shell that runs nothing is no ``error`` of the form.
4. ``model``: a reference read against a model of the set (``models.py``). Three places say what
   the trace of the reference finds: the trace itself, ``fact status``, and the gate on an
   accepted run that counts the reference as passed.

The paths 1 and 2 take such a reference too: on the tables, and as an item, of its model. What
runs reads these tables alone (``sources.py``); another source fails both paths and the gate. Path 2
then asks the comparison on the engine first, without the trace, and it has to pass. It adds no
item that always passes: where the trace gives an error, it does so before the output of the shell
is read, so that check does not show that the shell ran.

A ``condition`` takes other steps, on a copy of a model built here: it is put in its place, and
then ``fact check`` judges the evidence, ``fact probe generate`` runs, ``fact check`` judges the
evidence again, and ``fact export`` writes the layer that lists the join. Compared are the findings
on the evidence, the probes of the fact and the reasons for which it is skipped, and the note of the
export on the join, not what the exported files hold. No probe of the changed model runs.

A check that the code does not meet today carries a mark in its entry. It fails as soon as the
code gives anything but what the mark says: the right answer too, so that the change that repairs
the form takes the mark off.
"""

import os
import re
import shutil
from collections.abc import Callable
from functools import cache, partial
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML
from typer.testing import CliRunner, Result

from factmodel.cli import app
from factmodel.equivalence import compare, harness
from factmodel.io.yaml_strict import load
from factmodel.model.loader import load_model
from tests import engines
from tests.model.helpers import dump
from tests.probes import test_probe_fingerprint as shop
from tests.sql_forms import models, reader
from tests.sql_forms.models import Built
from tests.sql_forms.reader import (
    AFTER,
    BEFORE,
    EXPORTS,
    GENERATE,
    RENDER,
    SCRIPT,
    Case,
    Check,
    Condition,
    Findings,
    Generated,
    Outcomes,
)

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "fixtures" / "hard-cases" / "layer-minimal"
CASES, PROBLEMS = reader.read((Path(__file__).parent / "cases.yaml").read_text(encoding="utf-8"))


class AsMarked(Exception):
    """The check fails, and gives exactly what its mark says."""


def _needs(check: Check) -> list[pytest.MarkDecorator]:
    needs = []
    if check.engine == engines.POSTGRES:
        needs.append(pytest.mark.skipif(not engines.PG_DSN, reason="FACT_PG_DSN is not set"))
    if check.path == SCRIPT:
        shell = {
            engines.SQLITE: pytest.mark.skipif(
                shutil.which("sqlite3") is None, reason="sqlite3 CLI not installed"
            ),
            engines.POSTGRES: pytest.mark.skipif(
                shutil.which("psql") is None, reason="psql not installed"
            ),
            engines.DUCKDB: pytest.mark.skipif(
                shutil.which("duckdb") is None, reason="duckdb CLI not installed"
            ),
        }
        needs.append(shell[check.engine])
    if check.mark is not None:
        needs.append(pytest.mark.xfail(strict=True, raises=AsMarked, reason=check.mark.reason))
    return needs


def _checks(path: str, *, of_a_model: bool = False) -> list[Any]:
    return [
        pytest.param(case, check, marks=_needs(check), id=f"{case.name}-{check.engine}")
        for case in CASES
        if isinstance(case, Case) and (case.model is not None) == of_a_model
        for check in case.checks
        if check.path == path
    ]


def _judge(
    case: Case | Condition, check: Check, given: object, same: Callable[[Any], bool]
) -> None:
    """``same`` says whether what factmodel gives is what the case holds, or what a mark says."""
    where = f"path {check.path}, {check.engine}" if check.engine else f"step {check.path}"
    said = f"{case.name}, {where}: the case holds [{check.held}], factmodel gives [{given}]"
    holds = same(check.held)
    if not holds and check.mark is not None and same(check.mark.gives):
        raise AsMarked(said)
    assert holds, said


def test_every_entry_of_the_file_is_a_case() -> None:
    assert not PROBLEMS, "\n".join(PROBLEMS)


def test_a_mark_excuses_only_what_it_names() -> None:
    held, gives = Outcomes("fail", "fail"), Outcomes("fail", "pass")
    check = Check(SCRIPT, engines.SQLITE, held, reader.Mark(gives, "why"))
    case = Case("a-case", "", "", "same_rows", None, (check,))
    (expected,) = [mark.mark for mark in _needs(check) if mark.name == "xfail"]
    # strict: the right answer fails the run; and only AsMarked is the expected failure
    assert expected.kwargs == {"strict": True, "raises": AsMarked, "reason": "why"}
    with pytest.raises(AsMarked):
        _judge(case, check, gives, gives.__eq__)
    other = Outcomes("pass", "error")
    with pytest.raises(AssertionError, match=r"holds \[local fail.*gives \[local pass"):
        _judge(case, check, other, other.__eq__)
    _judge(case, check, held, held.__eq__)
    # numbers that a double cannot tell apart: the right answer is no expected failure
    _judge(case, check, held, lambda _: True)


def test_an_error_names_a_reason() -> None:
    result = harness.RunResult("a", "b", "c", "sqlite", "2026-10-27")
    result.items = [harness.ItemResult("a-case", "same_rows", "error")]
    with pytest.raises(AssertionError, match="names no reason"):
        _outcome(result, "a-case")


# --- path 1: bind and render -------------------------------------------------------------------


@pytest.mark.parametrize(("case", "check"), _checks(RENDER))
def test_path_1_render(case: Case, check: Check) -> None:
    sql = compare.render(compare.bind(case.consumer, {}), check.engine)
    result = engines.run(check.engine, sql)
    _judge(
        case, check, engines.write(result), lambda text: engines.same(check.engine, text, result)
    )


# --- path 2: the script against the local run --------------------------------------------------

LAYER = "employment"
# an item beside the case, whose name no case can have
CONTROL = "control_item"


def _model(root: Path, case: Case, engine: str) -> None:
    """A model whose corpus is the case and the control: the consumer gives a statement as it is."""
    shutil.copytree(MODEL, root, ignore=shutil.ignore_patterns("expected"))
    source = root / "sources" / "stats-db.yaml"
    text = source.read_text(encoding="utf-8").replace("engine: postgres", f"engine: {engine}")
    source.write_text(text, encoding="utf-8")
    (root / "consumers").mkdir()
    (root / "consumers" / "echo.py").write_text(models.CONSUMER, encoding="utf-8")
    consumer = root / "semantic" / LAYER / "consumer.yaml"
    dropped = ("interface", "corpus", "  location", "threshold")
    lines = consumer.read_text(encoding="utf-8").splitlines()
    lines = [line for line in lines if not line.startswith(dropped)]
    lines += ["interface: consumers/echo.py:compile", "corpus:", "  location: corpus"]
    consumer.write_text("\n".join(lines) + "\n", encoding="utf-8")
    item: dict[str, Any] = {
        "id": case.name,
        "request": {"sql": case.consumer},
        "reference": case.reference,
        "mode": case.mode,
    }
    if case.expect is not None:
        item["expect"] = case.expect
    corpus = root / "semantic" / LAYER / "corpus"
    corpus.mkdir()
    control = {**item, "id": CONTROL, "request": {"sql": "SELECT 1"}, "reference": "SELECT 1"}
    control.pop("expect", None)
    for one in (item, control):
        models.write_item(corpus, one)


def _outcome(result: harness.RunResult, name: str) -> str:
    (item,) = [item for item in result.items if item.id == name]
    assert item.outcome != "error" or item.detail, f"{item.id}: an error that names no reason"
    return item.outcome


def _both_ways(
    case: Case, engine: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Outcomes:
    # the database is named without its folder, so nothing depends on the path of that folder
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "model"
    _model(root, case, engine)
    model = load_model(root)
    how = {"source": "stats-db", "dialect": engine, "ran_on": models.DAY}
    database = engines.empty_database(engine, tmp_path)
    local, owner = models.both_ways(root, model, LAYER, how, database)
    assert _outcome(local, CONTROL) == "pass", f"{engine} does not run SELECT 1"
    assert _outcome(owner, CONTROL) == "pass", f"the shell of {engine} does not run SELECT 1"
    return Outcomes(_outcome(local, case.name), _outcome(owner, case.name))


@pytest.mark.parametrize(("case", "check"), _checks(SCRIPT))
def test_path_2_script(
    case: Case, check: Check, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given = _both_ways(case, check.engine, tmp_path, monkeypatch)
    _judge(case, check, given, given.__eq__)


def test_a_statement_reaches_the_consumer_as_it_is(tmp_path: Path) -> None:
    sql = "SELECT 'é😀\x7f\ufffe\t\\' AS x"
    _model(tmp_path / "model", Case("a-case", sql, sql, "same_rows", None, ()), engines.SQLITE)
    corpus = tmp_path / "model" / "semantic" / LAYER / "corpus"
    item = YAML(typ="safe", pure=True).load(corpus / "a-case.yaml")
    assert (item["request"]["sql"], item["reference"]) == (sql, sql)


def test_a_shell_that_runs_nothing_is_no_error_of_a_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = tmp_path / "bin" / "sqlite3"
    shell.parent.mkdir()
    shell.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    shell.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shell.parent}{os.pathsep}{os.environ['PATH']}")
    # two widths: from a shell that works the script gives an error too
    case = Case("a-case", "SELECT 1 AS x", "VALUES (NULL, NULL)", "same_count", None, ())
    with pytest.raises(AssertionError, match="the shell of sqlite does not run SELECT 1"):
        _both_ways(case, engines.SQLITE, tmp_path, monkeypatch)


def test_the_path_of_a_check_needs_no_quotes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shell gets one name with no folder in it, and it and the local run stay in the folder
    of the check: a space, a ``?`` or a ``%`` in its path would split or cut an address."""
    shell = tmp_path / "bin" / "sqlite3"
    shell.parent.mkdir()
    log = '{ pwd; printf "%s\\n" "$#" "$@"; } > "$SHELL_LOG"'
    shell.write_text(f"#!/bin/sh\n{log}\nexit 1\n", encoding="utf-8")
    shell.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shell.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("SHELL_LOG", str(tmp_path / "log"))
    folder = tmp_path / "two words?a=1 %20 #1"
    folder.mkdir()
    case = Case("a-case", "SELECT 1 AS x", "SELECT 1 AS x", "same_rows", None, ())
    with pytest.raises(AssertionError, match="the shell of sqlite does not run SELECT 1"):
        _both_ways(case, engines.SQLITE, folder, monkeypatch)
    said = (tmp_path / "log").read_text(encoding="utf-8").splitlines()
    assert said == [str(folder), "1", "empty.sqlite"]
    assert {path.name for path in tmp_path.iterdir()} == {"bin", "log", folder.name}


# --- a reference: the paths 1 and 2 on its model, and path 4 ------------------------------------

Build = Callable[[Case, str], Built]


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Build:
    """The model of a case on an engine, with every case of that model. Each is built once."""

    @cache
    def build(name: str, engine: str) -> Built:
        references = {
            case.name: case.reference
            for case in CASES
            if isinstance(case, Case) and case.model == name
        }
        return Built(name, engine, tmp_path_factory.mktemp(f"{name}-{engine}"), references)

    return lambda case, engine: build(str(case.model), engine)


@pytest.mark.parametrize(("case", "check"), _checks(RENDER, of_a_model=True))
def test_path_1_render_of_a_reference(case: Case, check: Check, built: Build) -> None:
    result = built(case, check.engine).rows(case.name)
    _judge(
        case, check, engines.write(result), lambda text: engines.same(check.engine, text, result)
    )


@pytest.mark.parametrize(("case", "check"), _checks(SCRIPT, of_a_model=True))
def test_path_2_script_of_a_reference(case: Case, check: Check, built: Build) -> None:
    given = Outcomes(*built(case, check.engine).outcomes(case.name))
    _judge(case, check, given, given.__eq__)


@pytest.mark.parametrize(("case", "check"), _checks(reader.MODEL, of_a_model=True))
def test_path_4_model(case: Case, check: Check, built: Build) -> None:
    engine = models.MODELS[str(case.model)].engines[0]
    given = built(case, engine).says(check.engine, case.name)
    _judge(case, check, given, given.__eq__)


# --- a condition: the probes, the citations and the exports ------------------------------------

CHINOOK = ROOT.parent / "examples" / "chinook"
JOIN_KINDS, RULE_KINDS = ("join_match", "fan_out", "rollup"), ("current_row_ties",)
IN_STATE = {
    "key": "in-state",
    "to": "areas",
    "join": "substr(areas.area_code, 1, 2) = areas.area_code",
    "meaning": "The state an area belongs to.",
    "mechanism": "inferred_join",
    "cardinality": "many_to_one",
    "evidence": ["ev-confirmed"],
}

Step = Callable[[], object]


def _fact(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


def _said(result: Result) -> str:
    return f"exit {result.exit_code}, {result.exception!r}\n{result.output}"


def _edit(path: Path, change: Callable[[dict[str, Any]], None]) -> None:
    doc = load(path).data
    change(doc)
    path.write_text(dump(doc), encoding="utf-8")


def _built(case: Condition, folder: Path) -> Path:
    """The model of the case, before the condition is in its place."""
    if case.model == "measured-shop":
        return shop._measured(folder)
    root = folder / "model"
    if case.model == "chinook":
        shutil.copytree(CHINOOK, root)
        return root
    shutil.copytree(MODEL, root, ignore=shutil.ignore_patterns("expected"))
    _edit(root / "physical/entities/areas.yaml", lambda doc: doc.update(relationships=[IN_STATE]))
    if case.key:  # a current-row rule is no hierarchy
        rollups = [{"hierarchy": case.place, "field": "area_code"}]
        _edit(
            root / "semantic" / LAYER / "layer.yaml",
            lambda doc: doc["measures"][0].update(rollups=rollups),
        )
    return root


def _layer_and_steps(case: Condition, root: Path) -> tuple[str | None, set[str]]:
    """The layer that lists the join, and the steps the case has to take on this model."""
    model = load_model(root)
    entity = model.entities.get(case.entity)
    assert entity is not None, f"the model {case.model} has no entity {case.entity}"
    cited, kinds = entity.evidence, RULE_KINDS
    if case.key:
        joins = {join.key: join for join in entity.relationships or []}
        assert case.key in joins, f"the model {case.model} has no relationship {case.place}"
        cited, kinds = joins[case.key].evidence, JOIN_KINDS
    steps = {GENERATE}
    probes = [model.probes.get(model.evidence[ref].probe or "") for ref in cited or []]
    if any(p and p.fact == case.place and p.probe_kind in kinds for p in probes):
        steps |= {BEFORE, AFTER}
    layers = [name for name, layer in model.layers.items() if case.place in (layer.joins or [])]
    if case.key and layers:
        assert len(layers) == 1, f"{case.place} is a join of more than one layer"
        return layers[0], steps | set(EXPORTS)
    return None, steps


def _put(case: Condition, root: Path) -> None:
    path = root / "physical" / "entities" / f"{case.entity}.yaml"

    def held(doc: dict[str, Any]) -> tuple[dict[str, Any], str]:
        if not case.key:
            return doc["keys"], "current_row_rule"
        return next(one for one in doc["relationships"] if one["key"] == case.key), "join"

    def change(doc: dict[str, Any]) -> None:
        fact, name = held(doc)
        fact[name] = case.text

    _edit(path, change)
    fact, name = held(load(path).data)
    assert fact[name] == case.text, "the file of the entity holds another text than the case"


_ISSUE = re.compile(r"\S.*?:\d+:\d+: (?P<message>.*) \[(?P<code>[a-z0-9_]+)\] \(fix: ")
_RECORD = re.compile(r"(?<![\w-])ev-[a-z0-9_-]+")


def _findings(output: str) -> Findings:
    """What the stage ``evidence`` says in the output of ``fact check``."""
    lines = output.split("\n")
    if "PASS  evidence" in lines:
        return Findings(frozenset())
    heads = [line for line in lines if re.fullmatch(r"FAIL  evidence \(\d+\)", line)]
    assert len(heads) == 1, "fact check gives no result of the stage evidence"
    start, count = lines.index(heads[0]) + 1, int(re.sub(r"\D", "", heads[0]))
    read = set()
    for line in lines[start : start + count]:
        issue = _ISSUE.match(line.strip())
        record = _RECORD.search(issue["message"]) if issue else None
        assert issue and record, f"no code or no record can be read from: {line}"
        read.add((record[0], issue["code"]))
    return Findings(frozenset(read))


def _citations(root: Path) -> Findings:
    done = _fact("check", "--root", str(root))
    try:
        return _findings(done.output)
    except AssertionError as error:
        raise AssertionError(f"{error}\n{_said(done)}") from error


def _generate(case: Condition, root: Path) -> Generated:
    done = _fact("probe", "generate", "--root", str(root))
    assert done.exit_code == 0, f"fact probe generate fails: {_said(done)}"
    start = f"skipped {case.place if case.key else f'{case.entity} current_row_rule'}: "
    lines = [line.strip() for line in done.output.split("\n")]
    skips = tuple(line.removeprefix(start) for line in lines if line.startswith(start))
    kinds = JOIN_KINDS if case.key else RULE_KINDS
    docs = [load(path).data for path in (root / "probes").glob("*.yaml")]
    probes = [d["id"] for d in docs if d["fact"] == case.place and d["probe_kind"] in kinds]
    return Generated(tuple(sorted(probes)), skips)


def _export(case: Condition, root: Path, layer: str | None, target: str) -> str:
    assert layer is not None
    out = root.parent / f"export-{target}"
    where = ("--root", str(root), "--layer", layer, "--out", str(out))
    if _fact("export", "--target", target, *where).exit_code != 0:
        return reader.ERROR
    start = f"- join {case.place}:"
    notes = (out / "EXPORT_NOTES.md").read_text(encoding="utf-8").split("\n")
    left_out = [note.removeprefix(start).strip() for note in notes if note.startswith(start)]
    assert len(left_out) < 2, f"more than one note on the join: {left_out}"
    return left_out[0] if left_out else reader.EXPORTED


def _take(case: Condition, folder: Path) -> dict[str, object]:
    """What each step gives, in the order of the steps on one copy; an exception where one
    fails, so that the other checks of the case still have their result."""
    root = _built(case, folder)
    layer, needed = _layer_and_steps(case, root)
    has = {check.path for check in case.checks}
    assert has == needed, (
        f"on {case.model} the place {case.place} takes the steps {', '.join(sorted(needed))}; "
        f"the entry has {', '.join(sorted(has))}"
    )
    _put(case, root)
    steps: list[tuple[str, Step]] = [
        (BEFORE, partial(_citations, root)),
        (GENERATE, partial(_generate, case, root)),
        (AFTER, partial(_citations, root)),
        *((step, partial(_export, case, root, layer, to)) for step, to in EXPORTS.items()),
    ]
    given: dict[str, object] = {}
    for step, run in steps:
        if step in (BEFORE, AFTER):
            # fails for a join that does not read, which is no result of the case
            _fact("project", "--root", str(root))
        if step in needed:
            try:
                given[step] = run()
            except Exception as error:
                given[step] = error
    return given


Given = Callable[[Condition], dict[str, object]]


@pytest.fixture(scope="module")
def taken(tmp_path_factory: pytest.TempPathFactory) -> Given:
    """The steps of a case, taken once for all its checks."""
    kept: dict[Condition, dict[str, object]] = {}

    def take(case: Condition) -> dict[str, object]:
        if case not in kept:
            try:
                kept[case] = _take(case, tmp_path_factory.mktemp("condition"))
            except Exception as error:
                kept[case] = {check.path: error for check in case.checks}
        return kept[case]

    return take


def _judge_step(case: Condition, check: Check, given: object) -> None:
    if isinstance(given, Exception):
        raise AssertionError(f"{case.name}, step {check.path}: {given}") from given
    _judge(case, check, given, lambda held: reader.meets(held, given))


@pytest.mark.parametrize(
    ("case", "check"),
    [
        pytest.param(case, check, marks=_needs(check), id=f"{case.name}-{check.path}")
        for case in CASES
        if isinstance(case, Condition)
        for check in case.checks
    ],
)
def test_condition(case: Condition, check: Check, taken: Given) -> None:
    _judge_step(case, check, taken(case)[check.path])


ENTRY = """
- name: a-case
  kind: condition
  about: "A join."
  model: hierarchy
  place: areas.in-state
  condition: "areas.area_code = areas.area_code"
  generate:
    probes: [one, two]
    skips: [{reason: "why"}]
  citations:
    before: pass
    after: [{record: ev-one, code: gone}, {record: ev-two}]
  export: {dbt: exported, ossie: "a note"}
  marks:
    - {step: citations-after, gives: pass, reason: "It reads no record."}
"""
LEAN = """
- name: a-case
  kind: condition
  about: "A join."
  model: hierarchy
  place: areas.in-state
  condition: "areas.area_code = areas.area_code"
  generate: {probes: [], skips: []}
"""


def _read_one(text: str) -> Condition:
    (case,), problems = reader.read(text)
    assert not problems and isinstance(case, Condition)
    return case


def test_a_condition_becomes_its_checks() -> None:
    case = _read_one(ENTRY)
    assert (case.entity, case.key) == ("areas", "in-state")
    assert case.checks == (
        Check(GENERATE, "", Generated(("one", "two"), ("why",))),
        Check(BEFORE, "", Findings(frozenset())),
        Check(
            AFTER,
            "",
            Findings(frozenset({("ev-one", "gone"), ("ev-two", None)})),
            reader.Mark(Findings(frozenset()), "It reads no record."),
        ),
        Check("export-dbt", "", "exported"),
        Check("export-ossie", "", "a note"),
    )
    rule = _read_one(LEAN.replace("areas.in-state", "areas"))
    assert (rule.entity, rule.key, [check.path for check in rule.checks]) == (
        "areas",
        "",
        [GENERATE],
    )


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        ("model: hierarchy", "model: another", "model is 'another'"),
        ("areas.in-state", '"areas."', "place is 'areas.'"),
        ('"areas.area_code = areas.area_code"', '""', "condition is empty"),
        ('"areas.area_code = areas.area_code"', '"  "', "condition is empty"),
        ('"areas.area_code = areas.area_code"', '"a = b\\nOR c = d"', "more than one line"),
        ('"areas.area_code = areas.area_code"', '"a = b\\u2028OR c = d"', "more than one line"),
        ('"areas.area_code = areas.area_code"', '"a = b\\n\\n"', "more than one line"),
        ('"areas.area_code = areas.area_code"', '"a = b\\r"', "more than one line"),
        ('"areas.area_code = areas.area_code"', '"a = b; DROP TABLE x"', "a semicolon"),
        ('"areas.area_code = areas.area_code"', "a = b", "write it in quotes"),
        ('"areas.area_code = areas.area_code"', "1", "write it in quotes"),
        ('{reason: "why"}', "{reason: why}", "the reason of a skip is 'why'"),
        ('{reason: "why"}', "{}", "generate lacks a code or a reason"),
        ('{reason: "why"}', '{why: "why"}', "a skip has the unknown key why"),
        ('    skips: [{reason: "why"}]\n', "", "generate lacks skips"),
        ("[one, two]", "[one, one]", "names a probe twice"),
        ("    before: pass\n", "", "citations lacks before"),
        ("before: pass", "before: [{code: gone}]", "a finding lacks record"),
        ("before: pass", "before: [{record: ev-one}]", "citations-before lacks a code"),
        ("before: pass", "before: []", "names no finding"),
        ("before: pass", "before: fail", "citations-before is 'fail'"),
        ("dbt: exported, ", "", "export lacks dbt"),
        ('"a note"', "a note", "export-ossie is 'a note'"),
        ("  about", "  engine: sqlite\n  about", "the unknown key engine"),
        ("step: citations-after", "step: script", "the step of a mark is 'script'"),
        ("step: citations-after", "step: citations-before", "gives what the case holds"),
        ("gives: pass", "gives: [{record: ev-one}]", "a mark gives a finding without a code"),
        (
            "gives: pass",
            "gives: [{record: ev-one, code: gone}, {record: ev-two, code: gone}]",
            "gives what the case holds",
        ),
        ('reason: "It reads no record."', 'reason: ""', "a reason is empty"),
    ],
)
def test_a_condition_that_is_refused(old: str, new: str, said: str) -> None:
    assert ENTRY.count(old) == 1, old
    cases, (problem,) = reader.read(ENTRY.replace(old, new))
    assert not cases
    assert "a-case" in problem and said in problem


def test_a_mark_names_a_step_of_its_case_once() -> None:
    mark = '    - {step: export-dbt, gives: error, reason: "why"}\n'
    _, (problem,) = reader.read(LEAN + "  marks:\n" + mark)
    assert "a mark names export-dbt, which this case has not" in problem
    _, (problem,) = reader.read(ENTRY + mark + mark)
    assert "two marks name export-dbt" in problem


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        ("areas.in-state", "nobody", "has no entity nobody"),
        ("areas.in-state", "areas.nothing", "has no relationship areas.nothing"),
        ("areas.in-state", "employment.in-area", "takes the steps export-dbt, export-ossie, gen"),
        ("[], skips: []}", "[], skips: []}\n  export: {dbt: error, ossie: error}", "the entry has"),
        ("[], skips: []}", "[], skips: []}\n  citations: {before: pass, after: pass}", "the entry"),
    ],
)
def test_the_model_says_which_parts_an_entry_has(
    old: str, new: str, said: str, taken: Given
) -> None:
    case = _read_one(LEAN.replace(old, new))
    given = taken(case)
    assert set(given) == {check.path for check in case.checks}
    for check in case.checks:
        with pytest.raises(AssertionError, match=f"^{case.name}, step {check.path}: .*{said}"):
            _judge_step(case, check, given[check.path])


def test_a_rule_can_stand_on_an_entity_that_has_none(tmp_path: Path) -> None:
    text = LEAN.replace("areas.in-state", "areas").replace("areas.area_code =", "area_title =")
    given = _take(_read_one(text.replace("= areas.area_code", "= 'x'")), tmp_path)
    assert given == {GENERATE: Generated(("current-row-ties-areas",), ())}


UNREAD = LEAN.replace("areas.in-state", "employment.in-area").replace(
    "areas.area_code = areas", "employment.area_code = = areas"
)


def test_a_join_that_does_not_read_has_a_result(tmp_path: Path) -> None:
    given = _take(_read_one(UNREAD + "  export: {dbt: error, ossie: error}\n"), tmp_path)
    generated = given.pop(GENERATE)
    assert isinstance(generated, Generated) and not generated.probes
    one, two = generated.skips
    assert one and one.startswith("cannot parse join: ")
    assert two and two.startswith("measure employment: a text does not read: cannot parse join: ")
    assert given == dict.fromkeys(EXPORTS, "error")


def test_a_step_that_fails_leaves_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _read_one(UNREAD.replace("= =", "=") + "  export: {dbt: error, ossie: error}\n")
    real = _fact

    def fails(*args: str) -> Result:
        # a source that is not named: the command ends with 2
        return real(*args, "--source") if args[:2] == ("probe", "generate") else real(*args)

    monkeypatch.setattr(f"{__name__}._fact", fails)
    given = _take(case, tmp_path)
    failed = given.pop(GENERATE)
    assert isinstance(failed, AssertionError) and "fact probe generate fails: exit 2" in str(failed)
    assert given == dict.fromkeys(EXPORTS, "exported")


def test_a_finding_without_a_code_stands_for_any_code() -> None:
    def found(*pairs: tuple[str, str | None]) -> Findings:
        return Findings(frozenset(pairs))

    held = found(("ev-one", "gone"), ("ev-two", None))
    assert reader.meets(held, found(("ev-one", "gone"), ("ev-two", "changed")))
    assert not reader.meets(held, found(("ev-one", "changed"), ("ev-two", "changed")))
    assert not reader.meets(held, found(("ev-one", "gone"), ("ev-three", "gone")))
    assert not reader.meets(held, found(("ev-one", "gone")))
    assert not reader.meets(held, found())
    assert not reader.meets(found(), found(("ev-one", "gone")))
    assert reader.meets(Generated((), (None, "b")), Generated((), ("a", "b")))
    assert not reader.meets(Generated((), (None, "b")), Generated((), ("b", "a")))
    assert not reader.meets(Generated((), (None,)), Generated((), ()))


def test_what_the_gate_says_of_the_records_is_read() -> None:
    line = "      evidence/ev-x.yaml:7:3: evidence 'ev-a' was, see ev-b [old] [gone] (fix: do [it])"
    text = f"PASS  yaml\nFAIL  evidence (1)\n{line}\n      not checked: a (b)\nFAIL  scope (1)"
    assert _findings(text) == Findings(frozenset({("ev-a", "gone")}))
    assert _findings("PASS  yaml\nPASS  evidence\nFAIL  scope (1)") == Findings(frozenset())
    for wrong, said in [
        ("SKIP  evidence (blocked by an earlier stage)", "gives no result of the stage"),
        ("Traceback", "gives no result of the stage"),
        (text.replace("(1)", "(2)", 1), "can be read from"),
        (text.replace("[old] [gone] ", ""), "can be read from"),
        (text.replace("ev-a", "a").replace("ev-b", "prev-b"), "can be read from"),
    ]:
        with pytest.raises(AssertionError, match=said):
            _findings(wrong)
