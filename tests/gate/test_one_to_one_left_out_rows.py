"""A join declared ``one_to_one`` that may give a partner to a source row its counts leave out
(D-089).

Two seats meet one card, so the promise is broken and the fee of 10 is counted twice. The second
seat holds no ``until``. ``source_rows`` counts only source rows with a value in every compared
field, so the ``join_match`` record says 1 and 1, which D-074 took for no contradiction.
"""

import re
import shutil
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel import migrate
from factmodel.cli import app
from factmodel.core.one_to_one import source_side
from factmodel.gate.runner import run_gate
from factmodel.model.loader import inspect_model, load_model
from factmodel.probes import fingerprint
from tests.equivalence.test_rows_that_meet_more_than_one import CASE, _entity, _link, _measure
from tests.gate.test_contradicted_one_to_one import _edit, _not_checked, _status

JOIN = "seat.to-card"
SEAT = "physical/entities/seat.yaml"
LAYER = "semantic/seats/layer.yaml"
BLOCK = "relationships declared one_to_one that their counts contradict or do not tell"
RECORD = "ev-join-match-seat-to-card-2026-12-30"
WHY = (
    "the join is not one text built only from plain comparisons joined by AND, so its form was "
    "not read; such a join may give a partner to a source row without a value in a field "
    f"it compares, and the counts of {RECORD} can leave such a row out, D-089"
)
LINE = (
    f"not checked: {LAYER}: that no target row of the join '{JOIN}', declared one_to_one, meets "
    f"more than one source row (D-074) ({WHY})"
)
BY_HOLDER = "seat.holder_id = card.holder_id"
OPEN_END = f"{BY_HOLDER} AND (seat.until IS NULL OR seat.until > card.issued)"
AFTER = f"{BY_HOLDER} AND seat.until > card.issued"
TWO = (
    "INSERT INTO seat VALUES (1, 1, 50, 7), (2, 1, NULL, 7); INSERT INTO card VALUES (1, 1, 10, 10)"
)
THREE = TWO.replace("(2, 1, NULL, 7)", "(2, 1, NULL, 7), (3, 1, 40, 7)")
NO_HOLDER = (
    "INSERT INTO seat VALUES (1, {0}, 50, 7), (2, NULL, 60, 7); "
    "INSERT INTO card VALUES (1, {0}, 10, 10)"
)
# name -> the join, the rows, the seats that meet the card
CASES: dict[str, tuple[str, str, int]] = {
    "an open end": (OPEN_END, TWO, 2),
    "a default for no value": (
        "COALESCE(seat.holder_id, 0) = card.holder_id",
        NO_HOLDER.format(0),
        2,
    ),
    "a null-safe equality": (
        "seat.holder_id IS NOT DISTINCT FROM card.holder_id",
        NO_HOLDER.format("NULL"),
        2,
    ),
    "an equality inside OR": (f"{BY_HOLDER} OR seat.until = card.issued", TWO, 2),
    "a comparison of two comparisons": (
        f"{BY_HOLDER} AND (seat.until = 50 AND seat.kind = 8) = (card.fee = 0)",
        TWO,
        2,
    ),
    "a function of one end": (f"{BY_HOLDER} AND abs(seat.kind) = 7", NO_HOLDER.format(1), 1),
    "plain, one equality": (BY_HOLDER, NO_HOLDER.format(1), 1),
    "plain, a range": (AFTER, TWO, 1),
    "an open end, a third seat": (OPEN_END, THREE, 3),
    "plain, a third seat": (AFTER, THREE, 2),
}
OTHER = list(CASES)[:6]
PLAIN = list(CASES)[6:8]
CONTRADICTED = list(CASES)[8:]
runner = CliRunner()


def _cli(*args: str) -> str:
    done = runner.invoke(app, list(args))
    assert done.exit_code == 0, done.output
    return done.output


def _write(root: Path, name: str, doc: Any) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    text = doc if isinstance(doc, str) else yaml.safe_dump(doc, sort_keys=False)
    path.write_text(text, encoding="utf-8")


def _build(tmp: Path, join: str, rows: str) -> tuple[Path, int]:
    """The model with every probe run and taken in and a proven layer, and how many seats meet
    the card."""
    root = tmp / "model"
    shutil.copytree(CASE, root, ignore=shutil.ignore_patterns("expected", "generated"))
    for folder in ("physical/entities", "semantic/employment", "registers"):
        shutil.rmtree(root / folder)
    _edit(
        root,
        "sources/stats-db.yaml",
        lambda d: d.update(engine="sqlite", adapter="sql", dsn_env="FACT_TEST_SEATS_DSN"),
    )
    link = _link("to-card", "card", join, "one_to_one")
    _write(root, SEAT, _entity("seat", ["id", "holder_id", "until", "kind"], link))
    card = _entity("card", ["card_id", "holder_id", "issued", "fee"])
    _write(root, "physical/entities/card.yaml", card)
    query = f"SELECT seat.kind, SUM(card.fee) FROM seat JOIN card ON {join} GROUP BY seat.kind"
    layer = {
        "kind": "layer",
        "id": "seats",
        "purpose": "Fees by the kind of seat.",
        "consumer": "seats-sql",
        "status": "draft",
        "entities": [{"entity": e, "current_row_rule": None} for e in ("seat", "card")],
        "joins": [JOIN],
        "concepts": [{"id": "kind", "meaning": "The kind.", "field": "seat.kind"}],
        "measures": [_measure("fee", "card.fee", "sum", "card_id")],
    }
    _write(root, LAYER, layer)
    consumer = {
        "kind": "consumer",
        "id": "seats-sql",
        "meaning": "Turns a request into SQL.",
        "layers": ["seats"],
        "corpus": {"location": "corpus"},
        "interface": "consumers/seats/compile.py:compile",
    }
    _write(root, "semantic/seats/consumer.yaml", consumer)
    code = f"def compile(request, layer):\n    return {query!r}\n"
    _write(root, "consumers/seats/compile.py", code)
    item = {"id": "fee", "request": {"by": "kind"}, "reference": query, "mode": "same_rows"}
    _write(root, "semantic/seats/corpus/fee.yaml", item)

    db = tmp / "seats.db"
    with sqlite3.connect(db) as con:
        con.executescript(
            "CREATE TABLE seat (id INTEGER, holder_id INTEGER, until INTEGER, kind INTEGER);"
            "CREATE TABLE card (card_id INTEGER, holder_id INTEGER, issued INTEGER, fee INTEGER);"
            + rows
        )
        seats = con.execute(f"SELECT COUNT(*) FROM seat JOIN card ON {join}").fetchone()[0]
        fee = con.execute("SELECT SUM(fee) FROM card").fetchone()[0]
        assert con.execute(query).fetchall() == [(7, fee and fee * seats)]  # one fee was billed
    at = ["--root", str(root)]
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("FACT_TEST_SEATS_DSN", f"sqlite:///{db}")
        _cli("probe", "generate", *at)
        where = ["--source", "stats-db", "--environment", "local"]
        kind = ["--data-quality", "representative", "--date", "2026-12-30"]
        runner.invoke(app, ["probe", "run", *at, *where, *kind])
        (results,) = (root / "probes" / "results").iterdir()
        runner.invoke(app, ["probe", "intake", str(results), *at])
        _cli("equivalence", "run", *at, "--layer", "seats")
        _cli("equivalence", "accept", *at, "--layer", "seats")
    _edit(root, LAYER, lambda d: d.update(status="reviewed"))
    _cli("project", *at)
    return root, seats


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], Path]:
    made: dict[str, Path] = {}

    def get(case: str) -> Path:
        if case not in made:
            join, rows, seats = CASES[case]
            made[case], met = _build(tmp_path_factory.mktemp("seats"), join, rows)
            assert met == seats
        return made[case]

    return get


@pytest.fixture
def root(built: Callable[[str], Path], tmp_path: Path) -> Path:
    """A copy of the model of the open end."""
    return Path(shutil.copytree(built("an open end"), tmp_path / "copy"))


def _check(root: Path) -> tuple[int, list[str], str]:
    """The exit code of ``fact check``, its lines about the join, and its last line."""
    done = runner.invoke(app, ["check", "--root", str(root)])
    lines = done.output.splitlines()
    about = [i.strip() for i in lines if JOIN in i and "D-074" in i]
    return done.exit_code, about, lines[-1]


def _block(root: Path) -> list[str]:
    """The block of ``fact status`` on such relationships: its head and its lines."""
    lines = _status(root).splitlines()
    heads = [n for n, i in enumerate(lines) if i.startswith(BLOCK)]
    if not heads:
        return []
    out = [lines[heads[0]]]
    for line in lines[heads[0] + 1 :]:
        if not line.startswith("  "):
            break
        out.append(line)
    return out


@pytest.mark.parametrize("case", OTHER)
def test_a_join_of_another_form_is_not_checked(built: Callable[[str], Path], case: str) -> None:
    root = built(case)
    assert _check(root) == (0, [LINE], "gate: pass")
    assert _block(root) == [
        f"{BLOCK}: 1",
        f"  source side not compared: {JOIN} (read by seats (reviewed)): {WHY}",
    ]
    assert migrate.report(root).one_to_one == ()
    assert f"state the cardinality the rows of {JOIN}" not in _status(root)  # no action


@pytest.mark.parametrize("case", PLAIN)
def test_a_join_of_plain_comparisons_is_compared_and_gets_no_line(
    built: Callable[[str], Path], case: str
) -> None:
    root = built(case)
    assert _check(root) == (0, [], "gate: pass")
    assert _block(root) == []


@pytest.mark.parametrize("case", CONTRADICTED)
def test_a_contradiction_fails_whatever_the_form_of_the_join(
    built: Callable[[str], Path], case: str
) -> None:
    root = built(case)
    both = "2 matched source rows and 1 matched target rows"
    code, (line,), last = _check(root)
    assert (code, last) == (1, "gate: fail")
    assert "[contradicted_one_to_one]" in line and both in line and "not checked" not in line
    assert [i.code for s in run_gate(root).stages for i in s.issues] == ["contradicted_one_to_one"]
    assert _block(root) == [
        f"{BLOCK}: 1",
        f"  contradicted: {JOIN} (read by seats (reviewed)): {both}",
    ]


@pytest.mark.parametrize("case", CASES)
def test_the_gate_says_nothing_of_a_draft_and_fact_status_names_it(
    built: Callable[[str], Path], tmp_path: Path, case: str
) -> None:
    root = Path(shutil.copytree(built(case), tmp_path / "copy"))
    _edit(root, LAYER, lambda d: d.update(status="draft"))
    assert _check(root) == (0, [], "gate: pass")
    if case in OTHER:
        line = f"  source side not compared: {JOIN} (read by seats (draft)): {WHY}"
        assert _block(root) == [f"{BLOCK}: 1", line]


def test_a_range_with_an_open_end_keeps_its_line(tmp_path: Path) -> None:
    """The lower bound asks for ``until``, so the seat without one meets no card and the promise
    holds. The form is outside the list, and the gate says that it did not compare."""
    between = "seat.until >= card.issued AND (card.fee IS NULL OR seat.until < card.fee)"
    rows = TWO.replace("(1, 1, 10, 10)", "(1, 1, 10, NULL)")
    root, seats = _build(tmp_path, f"{BY_HOLDER} AND {between}", rows)
    assert seats == 1
    assert _check(root) == (0, [LINE], "gate: pass")


def test_a_join_from_two_roles_has_one_line(root: Path) -> None:
    def roles(doc: dict[str, Any]) -> None:
        seat, card = doc["entities"]
        every = [seat | {"role": role} for role in ("a_seat", "b_seat")]
        joins = [{"join": JOIN, "from": role} for role in ("a_seat", "b_seat")]
        doc.update(entities=[*every, card], joins=joins)
        doc["concepts"][0]["field"] = "a_seat.kind"

    _edit(root, LAYER, roles)
    assert _not_checked(root) == [LINE]


def test_a_join_that_no_layer_reads_is_not_named(root: Path) -> None:
    def alone(doc: dict[str, Any]) -> None:
        doc.update(status="draft", joins=[], concepts=[], entities=doc["entities"][1:])

    _edit(root, LAYER, alone)
    side = source_side(load_model(root), JOIN)
    assert side is not None and side.unknown == WHY
    assert _block(root) == []


def _second_layer(root: Path, status: str) -> str:
    doc = yaml.safe_load((root / LAYER).read_text(encoding="utf-8"))
    _write(root, "semantic/other/layer.yaml", doc | {"id": "other", "status": status})
    return LINE.replace("semantic/seats/", "semantic/other/")


@pytest.mark.parametrize("status", ["draft", "reviewed"])
def test_each_reviewed_layer_has_a_line_and_fact_status_one_for_both(
    root: Path, status: str
) -> None:
    other = _second_layer(root, status)
    assert sorted(_not_checked(root)) == ([other, LINE] if status == "reviewed" else [LINE])
    assert _block(root) == [
        f"{BLOCK}: 1",
        f"  source side not compared: {JOIN} (read by other ({status}), seats (reviewed)): {WHY}",
    ]


def test_stated_repeated_rows_are_no_exception(root: Path) -> None:
    """The key changes the bound of the ``fan_out`` probe, not the counts of ``join_match``."""
    stated = {"repeated_rows": 1, "reason": "Known."}
    _edit(root, SEAT, lambda d: d["relationships"][0].update(expected=stated))
    assert _not_checked(root) == [LINE]


@pytest.mark.parametrize("nullable", [True, False])
def test_only_the_text_is_read_and_not_what_the_fields_say(root: Path, nullable: bool) -> None:
    _edit(root, SEAT, lambda d: [f.update(nullable=nullable) for f in d["fields"]])
    assert _not_checked(root) == [LINE]


@pytest.mark.parametrize(
    ("counts", "why"),
    [
        (None, "no result of its join_match probe stands"),
        ({"target_rows": 0}, f"{RECORD} read no target row"),
        ({"orphans_left": None}, f"{RECORD} holds no usable orphans_left"),
        ({"orphans_left": 5}, f"the counts of {RECORD} contradict each other"),
    ],
)
def test_counts_that_cannot_be_compared_keep_their_own_reason(
    root: Path, counts: dict[str, int | None] | None, why: str
) -> None:
    (record,) = (root / "evidence" / "probes").glob("join-match-seat-to-card@*.yaml")

    def change(doc: dict[str, Any]) -> None:
        if counts is None:
            doc["records"][0]["probe_fingerprint"] = "sha256:" + "0" * 64
            return
        measured = doc["records"][0]["measurement"] | counts
        doc["records"][0]["measurement"] = {k: v for k, v in measured.items() if v is not None}

    _edit(root, record.relative_to(root).as_posix(), change)
    (line,) = _not_checked(root)
    (said,) = _block(root)[1:]
    assert f"({why}" in line and f": {why}" in said and "D-089" not in line + said


# --- forms the tables above do not fit --------------------------------------------------------

SELF = "seat.holder_id = seat.id"
BY_PERIOD = (
    "the join is a self-reference that states first_period; the rows that this can take out of "
    f"the counts of {RECORD}, those of the first period and those without a period, may have a "
    "partner, D-089"
)
# name -> the keys of the relationship, and the reason (None: the counts are compared)
FORMS: dict[str, tuple[dict[str, Any], str | None]] = {
    "a self-reference": ({"to": "seat", "join": f"{SELF} AND seat.until > seat.kind"}, None),
    "one by period": (
        {"to": "seat", "join": f"{SELF} AND seat.until > seat.kind", "first_period": "until"},
        BY_PERIOD,
    ),
    "one by period in the equality form": (
        {"to": "seat", "join": SELF, "first_period": "until"},
        BY_PERIOD,
    ),
    "one by period in another form": (
        {"to": "seat", "join": f"{SELF} AND abs(seat.kind) = 7", "first_period": "until"},
        WHY,
    ),
    "a period beside another entity": ({"join": BY_HOLDER, "first_period": "until"}, None),
    "a join for each target": (
        {"to": ["card", "seat"], "join": {"card": BY_HOLDER, "seat": SELF}},
        WHY,
    ),
    "an unresolved link": ({"join": BY_HOLDER, "status": "unresolved", "missing": "All."}, None),
    "an unresolved link without a join": (
        {"join": None, "status": "unresolved", "missing": "All."},
        WHY,
    ),
    "a side that is no field": ({"join": "COALESCE(seat.holder_id,0) = card.holder_id"}, WHY),
    "nothing compared": ({"join": "seat.kind = 7 AND card.fee = 10"}, None),
}
# texts that main reads as no condition, or does not read
ODD = [
    f"{BY_HOLDER};;",
    f"{BY_HOLDER}, seat.kind = 7",
    f"{BY_HOLDER} AND seat.kind = seat.*",
    f"{BY_HOLDER} x",
    f"{BY_HOLDER} AND (((",
    "(" * 400 + BY_HOLDER + ")" * 400,
]


@pytest.mark.parametrize("form", FORMS)
def test_the_relationship_decides_with_counts_that_stand(root: Path, form: str) -> None:
    """The record is that of the first join, whose probe file still stands. A model with a join
    that the gate refuses fails before this check; ``fact status`` reads it."""
    keys, why = FORMS[form]

    def change(doc: dict[str, Any]) -> None:
        link = doc["relationships"][0] | keys
        doc["relationships"][0] = {k: v for k, v in link.items() if v is not None}

    _edit(root, SEAT, change)
    side = source_side(inspect_model(root).model, JOIN)
    assert side is not None and side.unknown == why
    said = f"  source side not compared: {JOIN} (read by seats (reviewed)): {why}"
    assert _block(root)[1:] == ([said] if why else [])


@pytest.mark.parametrize("join", ODD)
def test_a_text_that_is_no_condition_ends_in_no_traceback(root: Path, join: str) -> None:
    _edit(root, SEAT, lambda d: d["relationships"][0].update(join=join))
    side = source_side(inspect_model(root).model, JOIN)
    assert side is not None and side.unknown == WHY
    assert _block(root)[1:] == [
        f"  source side not compared: {JOIN} (read by seats (reviewed)): {WHY}"
    ]
    done = runner.invoke(app, ["check", "--root", str(root)])
    assert done.exit_code == 1 and isinstance(done.exception, SystemExit)  # no traceback


def _by_the_probe_as_it_is(root: Path) -> None:
    """Tie the record to the probe file, whose text was changed with the names of the model."""
    (path,) = (root / "evidence" / "probes").glob("join-match-*.yaml")
    probe = load_model(root).probes["join-match-seat-to-card"]
    _edit(
        root,
        path.relative_to(root).as_posix(),
        lambda d: d["records"][0].update(probe_fingerprint=fingerprint(probe)),
    )


def _keeps_its_line(root: Path, ref: str) -> None:
    said = f"  source side not compared: {ref} (read by seats (reviewed)): {WHY}"
    assert _block(root)[1:] == [said]
    assert [i for i in _not_checked(root) if ref in i] == [LINE.replace(JOIN, ref)]


@pytest.mark.parametrize("target", ["2026--cards", "card-set"])
def test_a_target_whose_id_is_no_plain_word_keeps_its_line(root: Path, target: str) -> None:
    card = "physical/entities/card.yaml"
    _edit(root, card, lambda d: d.update(id=target))
    (root / card).rename(root / f"physical/entities/{target}.yaml")
    _edit(
        root,
        SEAT,
        lambda d: d["relationships"][0].update(
            to=target, join=f"seat.holder_id = {target}.holder_id"
        ),
    )

    def layer(doc: dict[str, Any]) -> None:
        doc["entities"][1].update(entity=target, role="pay_card")
        doc["joins"] = [{"join": JOIN, "to": "pay_card"}]
        doc["measures"][0]["expression"] = "pay_card.fee"
        doc["measures"][0]["grain"]["entity"] = "pay_card"

    _edit(root, LAYER, layer)
    _keeps_its_line(root, JOIN)
    # a join that is not finished: the gate refuses it before this rule
    _edit(root, SEAT, lambda d: d["relationships"][0].update(join="seat.kind = 7"))
    assert _block(root)[1:] == [
        f"  source side not compared: {JOIN} (read by seats (reviewed)): {WHY}"
    ]


def test_a_field_that_sql_reads_in_part_keeps_its_line(root: Path) -> None:
    def rename(doc: dict[str, Any]) -> None:
        next(f for f in doc["fields"] if f["name"] == "holder_id").update(name="holder_id--old")

    _edit(root, "physical/entities/card.yaml", rename)
    _edit(root, SEAT, lambda d: d["relationships"][0].update(join=f"{BY_HOLDER}--old"))
    _keeps_its_line(root, JOIN)


@pytest.mark.parametrize("source", ["describe", "comment", "seat-x"])
def test_a_source_that_begins_no_plain_comparison_keeps_its_line(root: Path, source: str) -> None:
    """Its join is one plain equality, and the line stays all the same."""
    _edit(root, SEAT, lambda d: d["relationships"][0].update(join=BY_HOLDER))
    for path in [p for p in root.rglob("*") if p.suffix in (".yaml", ".py", ".json", ".tsv")]:
        text = path.read_text(encoding="utf-8")
        path.write_text(re.sub(r"\bseat\b(?!-to)", source, text), encoding="utf-8")
    (root / SEAT).rename(root / SEAT.replace("seat", source))
    _by_the_probe_as_it_is(root)
    ref = f"{source}.to-card"
    side = source_side(load_model(root), ref)
    assert side is not None and side.unknown == WHY
    assert _block(root)[1:] == [
        f"  source side not compared: {ref} (read by seats (reviewed)): {WHY}"
    ]
    if source != "describe":  # the gate ends in the parser's own error before this rule
        assert [i for i in _not_checked(root) if ref in i] == [LINE.replace(JOIN, ref)]
