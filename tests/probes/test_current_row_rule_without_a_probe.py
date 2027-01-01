"""D-086: an entity that gets no ``current_row_ties`` probe keeps no measurement of the rule it had.

The gate compared a cited record with the probe file of the model. Such an entity gets no probe, so
its old measurement stood while the old file was there, and for good once it was removed. Releases
up to 0.9.0 measured some rules that ``fact probe generate`` refuses now; a record of such a rule
stands when it names the fingerprint of the query that release wrote for it.
"""

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from factmodel import probes
from factmodel.io.yaml_strict import load
from factmodel.model.loader import inspect_model, load_model
from factmodel.model.types import Entity, Probe
from factmodel.probes import (
    GENERATED_HEADER,
    NESTED,
    NO_KEYS,
    NO_RULE,
    REFUSED,
    fingerprint,
    no_ties,
    probe_id,
)
from tests.gate.test_layers import _edit
from tests.model.helpers import dump
from tests.probes.test_join_that_compares_nothing import _cli
from tests.probes.test_join_without_an_equality import STATES, _issues, _named, _tree, each_state

FIXTURE = Path(__file__).parents[1] / "fixtures/hard-cases/probe-changed-current-row-rule"
ITEMS = "physical/entities/order_items.yaml"
PROBE = "probes/current-row-ties-order-items.yaml"
RECORDS = "evidence/probes/current-row-ties-order-items@2026-11-03.yaml"
RECORD = "ev-current-row-ties-order-items-2026-11-03"
PRIOR = "ev-prior-measurement"

MEASURED = "deleted_at IS NULL"  # the rule the record measured
CHANGED = "deleted_at IS NULL AND orders_id IS NOT NULL"  # another one that gets a probe
OTHER = "orders.id IS NOT NULL"  # it names another entity: refused now, measured up to 0.9.0
TWO_NAMES = "t.deleted_at IS NULL AND order_items.id > 0"
SUBQUERY = (
    "id = (SELECT MAX(Order_Items.id) FROM shop.orders Order_Items "
    'WHERE Order_Items.id = "Order_Items".orders_id)'
)
SEVERAL = "deleted_at IS NULL; id > 0"

# the fingerprints of the queries the two releases wrote for a rule
OTHER_090 = "sha256:98fdf518865b831bbb3d6b67a4b645edece0bedade60a976d90069ee5273f2e8"
OTHER_080 = "sha256:32cbc18b3bbba20ceb0678b131866e5949d0b3f707157e72144b98ed708261e2"
IS_NULL_090 = "sha256:6087a68f3b32c0409f51a1f6f798c478790d738855f345f96bf92f3ad2c32fbb"
SEVERAL_090 = "sha256:cb43dc94127d88d29ebcdbc9b12b72cca6c5f7454d663b2f9f38473b4b7f185c"
SEVERAL_080 = "sha256:786c2a2f695726aa45073e7569379066b341b1817c4496af4e31b7d3e864a549"

GONE = [("probe_gone", ITEMS, RECORD)]
Edit = Callable[[Path], object]


def _change(root: Path, name: str, change: Callable[[dict[str, Any]], object]) -> None:
    doc = load(root / name).data
    change(doc)
    (root / name).write_text(dump(doc), encoding="utf-8")


def _rule(rule: str | None) -> Edit:
    """Put the rule on the entity; None takes the key off."""

    def change(doc: dict[str, Any]) -> None:
        doc["keys"].pop("current_row_rule")
        if rule is not None:
            doc["keys"]["current_row_rule"] = rule

    return lambda root: _change(root, ITEMS, change)


def _null(root: Path) -> None:
    _change(root, ITEMS, lambda doc: doc["keys"].update(current_row_rule=None))


def _no_keys(root: Path) -> None:
    _change(root, ITEMS, lambda doc: doc["keys"].update(primary=[]))


def _names(fingerprint: str | None) -> Edit:
    """The record names this fingerprint, or none."""

    def change(doc: dict[str, Any]) -> None:
        doc["records"][0].pop("probe_fingerprint")
        if fingerprint is not None:
            doc["records"][0]["probe_fingerprint"] = fingerprint

    return lambda root: _change(root, RECORDS, change)


def _beside(fingerprint: str, status: str = "confirmed", cited: bool = True) -> Edit:
    """A second record of the probe that names the fingerprint, and whether the entity cites it."""

    def change(doc: dict[str, Any]) -> None:
        more = {"id": PRIOR, "status": status, "probe_fingerprint": fingerprint}
        if status == "retracted":
            more |= {"named_error": "Read on incomplete data.", "superseded_by": RECORD}
        doc["records"].append(doc["records"][0] | more)

    def edit(root: Path) -> None:
        _change(root, RECORDS, change)
        if cited:
            _change(root, ITEMS, lambda doc: doc["evidence"].append(PRIOR))

    return edit


def _uncited(root: Path) -> None:
    _change(root, ITEMS, lambda doc: doc["evidence"].remove(RECORD))


def _by_hand(root: Path) -> None:
    _edit(root, f"{GENERATED_HEADER}\n", "", PROBE)


def _written(release: str, rule: str) -> Edit:
    """The probe file as the release left it for the rule."""
    where = f'FROM "shop"."order_items" AS "t" WHERE {rule}'
    read = f', (SELECT COUNT(*) {where}) AS "rows_read"' if release == "0.9.0" else ""
    sql = (
        f'SELECT COUNT(*) AS "tied_keys"{read} FROM (SELECT "t"."id" {where} '
        'GROUP BY "t"."id" HAVING COUNT(*) > 1) AS "d"'
    )

    def edit(root: Path) -> None:
        doc = load(root / PROBE).data | {"sql": sql}
        doc.pop("generator", None)
        (root / PROBE).write_text(f"{GENERATED_HEADER}\n{dump(doc)}", encoding="utf-8")

    return edit


def _shop(tmp_path: Path, *edits: Edit) -> Path:
    """The fixture with the rule its record measured and the probe of it, then the edits."""
    root = tmp_path / "shop"
    shutil.copytree(FIXTURE, root)
    _rule(MEASURED)(root)
    STATES["full"](root)
    assert _issues(root) == ()
    for edit in edits:
        edit(root)
    assert inspect_model(root).left_out() == []
    return root


def _line(root: Path) -> int:
    return (root / ITEMS).read_text(encoding="utf-8").split("\nevidence:")[0].count("\n") + 2


@each_state
@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        (_rule(OTHER), "it reads orders, which is not order_items"),
        (_rule(TWO_NAMES), "it gives its table two names, order_items and t"),
        (_rule(SUBQUERY), "a subquery reads another table as Order_Items"),
        (_rule(None), NO_RULE),
        (_null, NO_RULE),
        (_no_keys, NO_KEYS),
        (_rule("deleted_at IS"), "cannot parse current-row rule: "),
        (_rule("deleted_at = 'x"), "cannot parse current-row rule: "),
        (_rule(";"), "cannot parse current-row rule: "),
        (_rule(SEVERAL), "the current-row rule holds several statements"),
        (_rule("orders.id IS NULL; id > 0"), "the current-row rule holds several statements"),
        (_rule("deleted_at IS NULL;; id > 0; id < 9"), "holds several statements"),
    ],
    ids=[
        "another entity",
        "two names",
        "a subquery",
        "no rule",
        "null",
        "no keys",
        "no parse",
        "no tokens",
        "a semicolon",
        "several",
        "several of another entity",
        "three",
    ],
)
def test_such_an_entity_does_not_keep_the_measurement(
    tmp_path: Path, state: str, edit: Edit, reason: str
) -> None:
    root = _shop(tmp_path, edit)
    STATES[state](root)
    assert (root / PROBE).is_file() is (state != "full")
    before = _tree(root)
    (issue,) = _issues(root)
    assert _named(root) == GONE
    assert _tree(root) == before
    assert (issue.line, issue.column) == (_line(root), 1)
    assert reason in issue.message
    assert issue.hint == "remove the citation; the record itself stays"
    # the reason is the one the command prints, where it prints a line
    lines = _cli("probe", "generate", "--root", str(root)).splitlines()
    start = "  skipped order_items current_row_rule: "
    skipped = [line.removeprefix(start) for line in lines if line.startswith(start)]
    assert len(skipped) == (reason not in (NO_RULE, NO_KEYS))
    assert all(issue.message.endswith(f"gets no such probe now: {why}") for why in skipped)


@each_state
@pytest.mark.parametrize(
    ("edits", "named"),
    [
        ([_names(IS_NULL_090), _rule(OTHER)], [RECORD]),
        ([_names(OTHER_090), _rule(None)], [RECORD]),
        ([_names(SEVERAL_090), _rule(SEVERAL)], [RECORD]),
        ([_names(SEVERAL_080), _rule(SEVERAL)], [RECORD]),
        (
            [
                _rule(SEVERAL),
                _written("0.9.0", '"deleted_at" IS NULL; "id" > 0'),
                _names(SEVERAL_090),
            ],
            [RECORD],
        ),
        ([_beside(SEVERAL_090), _rule(SEVERAL)], [RECORD, PRIOR]),
        ([_names(None), _rule(None)], [RECORD]),
        ([_names(None), _rule(SEVERAL)], [RECORD]),
        ([_beside(OTHER_090, "retracted", cited=False), _rule(OTHER)], [RECORD]),
        ([_beside(OTHER_090, cited=False), _rule(OTHER)], [RECORD]),
        ([_beside(OTHER_090, "retracted"), _rule(OTHER)], [RECORD]),
        ([_beside(OTHER_090, "retracted"), _rule(None)], [RECORD]),
        ([_beside(SEVERAL_090, "retracted"), _rule(SEVERAL)], [RECORD]),
        ([_beside(IS_NULL_090), _rule(OTHER)], [RECORD, PRIOR]),
    ],
    ids=[
        "another refused rule of 0.9.0",
        "no rule, a refused one of 0.9.0",
        "several, their fingerprint of 0.9.0",
        "several, their fingerprint of 0.8.0",
        "several from the start",
        "several, their record beside it",
        "no rule, no fingerprint",
        "several, no fingerprint",
        "a retracted record nobody cites",
        "a record nobody cites",
        "a retracted record cited",
        "no rule, a retracted record cited",
        "several, a retracted record cited",
        "two records of other rules",
    ],
)
def test_a_record_of_another_rule_does_not_stand(
    tmp_path: Path, state: str, edits: list[Edit], named: list[str]
) -> None:
    root = _shop(tmp_path, *edits)
    STATES[state](root)
    assert _named(root) == [("probe_gone", ITEMS, record) for record in named]


@each_state
def test_a_rule_that_changed_before_has_no_other_issue(tmp_path: Path, state: str) -> None:
    """The file on disk is then the one of the rule between the two."""
    root = _shop(tmp_path, _rule(CHANGED), STATES["full"])
    assert _named(root) == [("probe_changed", ITEMS, RECORD)]
    _rule(OTHER)(root)
    STATES[state](root)
    assert _named(root) == GONE


@each_state
@pytest.mark.parametrize(
    "edits",
    [
        [_rule(OTHER), _written("0.9.0", '"orders"."id" IS NOT NULL'), _names(OTHER_090)],
        [_rule(OTHER), _written("0.8.0", '"orders"."id" IS NOT NULL'), _names(OTHER_080)],
        [_rule(OTHER), _written("0.8.0", '"orders"."id" IS NOT NULL'), _names(None)],
        [_names(OTHER_090), _rule(OTHER)],
        [_names(None), _rule(OTHER)],
        [_names(None), _beside(OTHER_090, "retracted", cited=False), _rule(OTHER)],
        [_beside(OTHER_090), _rule(OTHER)],
        [_beside(OTHER_080), _rule(OTHER)],
    ],
    ids=[
        "measured by 0.9.0",
        "measured by 0.8.0 and stamped",
        "measured by 0.8.0",
        "the file of another rule",
        "no fingerprint",
        "no fingerprint, a retracted record nobody cites",
        "a record of 0.9.0 cited beside it",
        "a record of 0.8.0 cited beside it",
    ],
)
def test_what_an_older_release_measured_stands(
    tmp_path: Path, state: str, edits: list[Edit]
) -> None:
    root = _shop(tmp_path, *edits)
    STATES[state](root)
    assert _issues(root) == ()


@each_state
@pytest.mark.parametrize("rule", [OTHER, None, SEVERAL])
@pytest.mark.parametrize("edit", [_uncited, _by_hand], ids=["not cited", "by hand"])
def test_no_citation_or_a_probe_by_hand_ends_the_failure(
    tmp_path: Path, state: str, edit: Edit, rule: str | None
) -> None:
    root = _shop(tmp_path, edit, _rule(rule))
    STATES[state](root)
    assert _issues(root) == ()


@each_state
def test_a_probe_by_hand_is_known_by_its_id(tmp_path: Path, state: str) -> None:
    """Its file may have another name and stand outside ``probes/``."""
    root = _shop(tmp_path, _by_hand, _rule(None))
    (root / "mine").mkdir()
    (root / PROBE).rename(root / "mine/ties.yaml")
    STATES[state](root)
    assert _issues(root) == ()


@pytest.mark.parametrize(
    "rule",
    [
        "deleted_at IS NULL;;",
        "deleted_at IS NULL /* a; b */",
        "deleted_at IS NULL AND 'a;b' <> ';'",
        "order_items.deleted_at IS NULL",
        CHANGED,
    ],
)
def test_a_rule_that_gets_a_probe_is_judged_as_before(tmp_path: Path, rule: str) -> None:
    root = _shop(tmp_path, _rule(rule))
    for state in STATES.values():
        state(root)
        assert "probe_gone" not in {issue.code for issue in _issues(root)}
    assert (root / PROBE).is_file()


@each_state
@pytest.mark.parametrize("rule", [OTHER, None, SEVERAL])
def test_an_entity_without_a_known_dialect_is_not_judged(
    tmp_path: Path, state: str, rule: str | None
) -> None:
    root = _shop(tmp_path, lambda root: _edit(root, "source: shop-db\n", "", ITEMS), _rule(rule))
    STATES[state](root)
    assert _issues(root) == ()


def test_a_dialect_nobody_knows(tmp_path: Path) -> None:
    """It ends the command. The rule asks for the dialect of the source of the entity alone."""
    root = _shop(tmp_path, _rule(None))
    (source,) = (root / "sources").glob("*.yaml")
    doc = load(source).data
    unknown = doc | {"id": "other-db", "dialect": "nosuch"}
    (root / "sources/other-db.yaml").write_text(dump(unknown), encoding="utf-8")
    assert inspect_model(root).left_out() == []
    assert _named(root) == GONE
    source.write_text(dump(doc | {"dialect": "nosuch"}), encoding="utf-8")
    assert _issues(root) == ()


def test_a_rule_on_which_the_command_ends_is_not_judged(tmp_path: Path) -> None:
    root = _shop(tmp_path, _rule("(" * 600 + "orders.id" + ")" * 600 + " = 1"))
    assert _issues(root) == ()


def test_a_rule_whose_older_query_nests_too_deep_is_judged(tmp_path: Path) -> None:
    """The command reads such a rule and refuses it, and 0.9.0 could give it no fingerprint."""
    root = _shop(tmp_path, _rule("orders.id" + "::int" * 60 + " = 1"))
    assert "current_row_rule: " + REFUSED in _cli("probe", "generate", "--root", str(root))
    assert _named(root) == GONE


UNFINISHED = [
    ("mysql", "orders.id = YEAR()"),
    ("mysql", "order_items.id = t.id AND YEAR()"),
    ("duckdb", "orders.id LIKE ANY ()"),
    ("duckdb", "orders.id NOT LIKE ANY ()"),
]


@each_state
@pytest.mark.parametrize(("dialect", "rule"), UNFINISHED)
@pytest.mark.parametrize("changed", [False, True], ids=["the measured rule", "another file"])
def test_a_refused_rule_without_an_older_fingerprint(
    tmp_path: Path, state: str, dialect: str, rule: str, changed: bool
) -> None:
    """sqlglot reads the rule, and cannot write its query or read it again: it stays refused."""

    def source(root: Path) -> None:
        _change(root, "sources/shop-db.yaml", lambda doc: doc.update(dialect=dialect))

    between = [_rule(CHANGED), STATES["full"]] if changed else []
    root = _shop(tmp_path, source, *between, _beside(OTHER_090), _rule(rule))
    STATES[state](root)
    assert _named(root) == [("probe_gone", ITEMS, RECORD), ("probe_gone", ITEMS, PRIOR)]
    assert all(REFUSED in issue.message for issue in _issues(root))
    _change(root, ITEMS, lambda doc: doc["evidence"].remove(PRIOR))
    _names(None)(root)
    assert _issues(root) == ()


@each_state
@pytest.mark.parametrize("rule", [MEASURED, OTHER])
@pytest.mark.parametrize("fingerprint", [OTHER_090, None], ids=["a fingerprint", "none"])
def test_a_nested_key_the_dialect_cannot_read(
    tmp_path: Path, state: str, rule: str, fingerprint: str | None
) -> None:
    """It gets no probe whatever its rule says, and no release wrote one."""

    def nested(doc: dict[str, Any]) -> None:
        doc["keys"]["unique"] = [["meta.code"]]
        doc["fields"].append(doc["fields"][0] | {"name": "code", "path": "meta.code"})

    root = _shop(
        tmp_path, _names(fingerprint), lambda root: _change(root, ITEMS, nested), _rule(rule)
    )
    STATES[state](root)
    assert _named(root) == GONE
    (issue,) = _issues(root)
    assert (NESTED if rule == MEASURED else REFUSED) in issue.message


def test_a_deep_rule_that_an_older_release_measured_stands(tmp_path: Path) -> None:
    """Its query is read on a stack of its own: 0.9.0 read it, with fewer calls around it."""
    measured = "sha256:ae286eb8b8178a729878fb1b9e6fb923ea0954bf69ac101336b5e33ca1c34543"
    rule = "abs(" * 38 + "(orders.id)" + ")" * 38 + " = 1"
    root = _shop(tmp_path, _names(measured), _rule(rule))
    assert _issues(root) == ()
    _names(IS_NULL_090)(root)
    assert _named(root) == GONE


def test_the_reason_stays_on_one_line(tmp_path: Path) -> None:
    root = _shop(tmp_path, _rule("a = 'x\ny"))
    (issue,) = _issues(root)
    assert issue.code == "probe_gone"
    assert "\n" not in issue.message


@each_state
def test_a_citation_elsewhere_is_not_judged(tmp_path: Path, state: str) -> None:
    """On another entity, and on a relationship and its admission of the entity itself."""

    def cite(doc: dict[str, Any]) -> None:
        (rel,) = doc["relationships"]
        rel["evidence"].append(RECORD)
        rel["scope_admission"]["evidence"].append(RECORD)

    root = _shop(tmp_path, _uncited, _rule(OTHER), lambda root: _change(root, ITEMS, cite))
    other = "physical/entities/orders.yaml"
    _change(root, other, lambda doc: doc["evidence"].append(RECORD))
    STATES[state](root)
    assert _issues(root) == ()


@each_state
def test_two_entities_with_one_probe_id(tmp_path: Path, state: str) -> None:
    """Each citation is judged by the entity it is written on."""
    root = _shop(tmp_path)
    twin = "physical/entities/order_items_2.yaml"
    doc = load(root / ITEMS).data | {"id": "order-items", "relationships": []}
    doc["keys"].pop("current_row_rule")
    (root / twin).write_text(dump(doc), encoding="utf-8")
    assert inspect_model(root).left_out() == []
    STATES[state](root)
    assert (root / PROBE).is_file()
    assert _named(root) == [("probe_gone", twin, RECORD)]


@pytest.mark.parametrize("change", ["a file that does not load", "an ID twice"])
def test_nothing_is_judged_while_the_model_lacks_a_file(tmp_path: Path, change: str) -> None:
    root = _shop(tmp_path, _rule(None))
    new = "id: order_items\n" if change == "an ID twice" else "id: orders\nnosuch: 1\n"
    _edit(root, "id: orders\n", new, "physical/entities/orders.yaml")
    assert inspect_model(root).left_out()
    assert "probe_gone" not in {issue.code for issue in _issues(root)}


# what releases wrote for a refused rule: the fingerprints of the SQL in the files that 0.8.0 and
# 0.9.0 made of these entities


def _entity(keys: dict[str, Any], rule: str, eid: str = "items") -> Entity:
    fields = [
        {"name": name, "type": "INT64", "nullable": False, "meaning": "A field."}
        for name in ("id", "a", "deleted_at")
    ]
    fields.append(fields[0] | {"name": "key", "path": "s.key"})
    return Entity.model_validate(
        {
            "kind": "entity",
            "id": eid,
            "physical_name": f"shop.{eid}",
            "source": "db",
            "grain": "one row per item",
            "class": "data",
            "status": "draft",
            "evidence": ["ev-x"],
            "keys": keys | {"current_row_rule": rule},
            "fields": fields,
        }
    )


ORDERS = _entity({"primary": ["id"]}, "id > 0", "orders")
IN_A_SUBQUERY = 'id = (SELECT MAX(Items.id) FROM shop.orders Items WHERE Items.id = "Items".a)'
# the command gives G the spelling of g before it reads orders
REWRITTEN = "id = (SELECT MAX(G.id) FROM shop.items g) AND a = 1 + ABS(ABS(ABS(ABS(orders.id))))"
NEGATED = "orders.id NOT IN (1) < a AND 1 = 2 NOT BETWEEN 1 AND 3"
UNIQUE_080 = "sha256:c73791121c8d73c04c0b1a6d1c0a75051aa0da2ffac8e69964545a20929c4e82"
UNIQUE_090 = "sha256:594a458ca130bda9c77a5cd3c28144ce77bde3462a20c288629a353adc9c0203"


@pytest.mark.parametrize(
    ("dialect", "keys", "rule", "older"),
    [
        (
            "postgres",
            {"primary": ["id"], "unique": [["a"], ["id"]]},
            OTHER,
            {UNIQUE_080, UNIQUE_090},
        ),
        ("postgres", {"primary": ["id"], "version_of": ["a"]}, OTHER, {UNIQUE_090}),
        (
            "postgres",
            {"primary": ["id", "a"]},
            IN_A_SUBQUERY,
            {
                "sha256:1c42656db431a41f6728f29ef3f8947a1e5690f14979c72908e55aba968e0ae0",
                "sha256:cb4daa576726f9d8d7604639097489662e8a14d799ef8a5bd8d39812753e7185",
            },
        ),
        (
            "mysql",
            {"primary": ["id"]},
            NEGATED,
            {
                "sha256:d6defea35de6c375611a1f86ed9f54fdef285c378d9bf374488459c25cf3f818",
                "sha256:1528ef510451bf5c09c0a40082484451c5b4258c3f1fec3e2231c39330e1a659",
            },
        ),
        (
            "postgres",
            {"primary": ["id"]},
            REWRITTEN,
            {
                "sha256:03d14246882a5e507d07cdb050f50bcb89dc99d3eae5d61cb0512e614541c0db",
                "sha256:fada89885a24d279b30ab95ac076847e69d6f2ca6ffe610c08599fba6ed37a0e",
            },
        ),
    ],
    ids=["unique", "version_of", "a subquery", "a negated part", "a name the refusal rewrites"],
)
def test_the_fingerprints_are_the_ones_of_the_releases(
    dialect: str, keys: dict[str, Any], rule: str, older: set[str]
) -> None:
    entity = _entity(keys, rule)
    none = no_ties(entity, dialect, {"items": entity, "orders": ORDERS})
    assert none is not None
    assert none.reason.startswith(REFUSED)
    assert none.older == older


def test_a_query_no_release_could_write_has_no_fingerprint() -> None:
    """sqlglot reads this path and cannot write it."""
    entity = _entity({"primary": ["id"]}, "orders.id ->> '$[?(@.a>1)]' = 1")
    none = no_ties(entity, "duckdb", {"items": entity, "orders": ORDERS})
    assert none is not None
    assert none.reason.startswith(REFUSED)
    assert none.older == frozenset()


@pytest.mark.parametrize(
    ("failing", "left"), [("rows_read", OTHER_080), ("", None)], ids=["of 0.9.0", "both"]
)
def test_each_older_query_is_tried_for_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str, left: str | None
) -> None:
    def fails(probe: Probe) -> str:
        if failing in probe.sql:
            raise IndexError
        return fingerprint(probe)

    root = _shop(tmp_path, _rule(OTHER))
    entity = load_model(root).entities["order_items"]
    monkeypatch.setattr(probes, "fingerprint", fails)
    none = no_ties(entity, "postgres", load_model(root).entities)
    assert none is not None
    assert none.reason.startswith(REFUSED)
    assert none.older == ({left} if left else set())


def test_a_rule_that_ends_the_command_is_not_judged(tmp_path: Path) -> None:
    """sqlglot fails on it in another way than that it does not parse."""
    root = _shop(
        tmp_path,
        lambda root: _change(root, "sources/shop-db.yaml", lambda doc: doc.update(dialect="mysql")),
        _rule("deleted_at > DATE_ADD("),
    )
    assert "probe_gone" not in {issue.code for issue in _issues(root)}


def test_a_nested_key_was_measured_only_where_the_dialect_reads_it() -> None:
    entity = _entity({"primary": ["s.key"]}, OTHER)
    known = {"items": entity, "orders": ORDERS}
    refused = no_ties(entity, "bigquery", known)
    assert refused is not None
    fingerprint = "sha256:edcf804809b11ecd5ef4da78ca44fc0ccd9365ac34141f76d64d690530b57533"
    assert refused.older is not None
    assert fingerprint in refused.older
    refused = no_ties(entity, "sqlite", known)
    assert refused is not None
    assert (refused.reason.startswith(REFUSED), refused.older) == (True, None)
    own = _entity({"primary": ["s.key"]}, "a = 1")
    nested = no_ties(own, "sqlite", {"items": own})
    assert nested is not None
    assert (nested.reason, nested.older) == (NESTED, None)
    assert no_ties(own, "bigquery", {"items": own}) is None


def test_the_id_of_a_long_name_is_the_one_the_command_gives(tmp_path: Path) -> None:
    name = "order_items_of_the_shop_that_closed_and_opened_again_later"
    pid = probe_id("current_row_ties", name)
    assert len(pid) <= 64
    assert not pid.endswith("later")
    root = _shop(tmp_path)
    doc = load(root / ITEMS).data | {"id": name, "relationships": []}
    doc["evidence"] = ["ev-confirmed", PRIOR]
    path = f"physical/entities/{name}.yaml"
    (root / path).write_text(dump(doc), encoding="utf-8")
    more = {"id": PRIOR, "probe": pid}
    _change(root, RECORDS, lambda doc: doc["records"].append(doc["records"][0] | more))
    _change(root, RECORDS, lambda doc: doc["records"][1].pop("probe_fingerprint"))
    STATES["full"](root)
    assert (root / f"probes/{pid}.yaml").is_file()
    assert _issues(root) == ()
    _change(root, path, lambda doc: doc["keys"].pop("current_row_rule"))
    assert _named(root) == [("probe_gone", path, PRIOR)]
