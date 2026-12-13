"""A routine written BEGIN ... END with semicolons and no delimiter: its body ends at the END
that closes its first block, so nothing the body creates or alters reaches the snapshot.

The bodies are built from pieces whose effect is known: each piece is a statement that holds
the words the count looks at (BEGIN, CASE, END, END IF, a transaction, the words in a string,
in a quoted name, after a dot), wrapped in blocks two deep, in every order. Whatever the body,
the file holds two tables, ``a`` before the routine and ``b`` after it; the body creates
``made`` and adds a key to ``a``. The right answer is known by construction: ``a`` with no key
and ``b``, nothing named, nothing read in part."""

import itertools
from typing import Any

import pytest

import factmodel.adapters.git as git
from factmodel.adapters.git import read_ddl

# a routine's head, the place of its body, and how the dialect quotes a name
HEADS = {
    "mysql": (
        [
            "CREATE PROCEDURE p()\nBEGIN\n{}\nEND;",
            "CREATE DEFINER=`root`@`%` PROCEDURE `p`(IN x INT)\nBEGIN\n{}\nEND;",
            "CREATE TRIGGER trg BEFORE INSERT ON a FOR EACH ROW\nBEGIN\n{}\nEND;",
            "CREATE EVENT e ON SCHEDULE EVERY 1 DAY DO\nBEGIN\n{}\nEND;",
        ],
        "`",
    ),
    "snowflake": (
        [
            "CREATE OR REPLACE PROCEDURE p()\nRETURNS STRING\nLANGUAGE SQL\nAS\nBEGIN\n{}\nEND;",
            "CREATE PROCEDURE p()\nRETURNS INT\nLANGUAGE SQL\nAS\nDECLARE\n  v INT DEFAULT 0;\n"
            "  w STRING;\nBEGIN\n{}\nEND;",
            "CREATE OR REPLACE TASK t\n  WAREHOUSE = w\n  SCHEDULE = '60 MINUTE'\n"
            "AS\nBEGIN\n{}\nEND;",
        ],
        '"',
    ),
    "bigquery": (
        [
            "CREATE OR REPLACE PROCEDURE ds.p(x INT64)\nBEGIN\n{}\nEND;",
            "create procedure `ds.p`()\nOPTIONS(strict_mode=false)\nbegin\n{}\nend;",
        ],
        "`",
    ),
    "databricks": (
        ["CREATE PROCEDURE p()\nLANGUAGE SQL\nSQL SECURITY INVOKER\nAS BEGIN\n{}\nEND;"],
        "`",
    ),
}

CORE = "CREATE TABLE made (id INT);\nALTER TABLE a ADD CONSTRAINT pk_in PRIMARY KEY (id);"
PIECES = [
    "INSERT INTO a VALUES (1);",
    "SELECT 'END; BEGIN CASE END IF' AS s;",
    "SELECT {q}end{q}, {q}begin{q}, {q}case{q} FROM r;",
    "SELECT r.end, r.begin, r.case FROM r;",
    "SET x = CASE WHEN x > 1 THEN 1 ELSE CASE WHEN x > 0 THEN 2 END END;",
    "SELECT CASE WHEN x > 1 THEN 1 END, (CASE x WHEN 2 THEN 3 END) FROM r;",
    "BEGIN TRANSACTION;\nCOMMIT;",
]
WRAPS = {
    "block": "BEGIN\n{}\nEND;",
    "labelled block": "lbl: BEGIN\n{}\nEND lbl;",
    "if": "IF x > 0 THEN\n{}\nELSEIF x < 0 THEN\nSELECT 1;\nELSE\nSELECT 2;\nEND IF;",
    "while": "WHILE x < 3 DO\n{}\nEND WHILE;",
    "loop": "LOOP\n{}\nLEAVE;\nEND LOOP;",
    "repeat": "REPEAT\n{}\nUNTIL x > 3 END REPEAT;",
    "for": "FOR r IN (SELECT 1 AS n) DO\n{}\nEND FOR;",
    "case": "CASE WHEN x > 1 THEN\n{}\nELSE\nSELECT 1;\nEND CASE;",
}


def _read(ddl: str, dialect: str) -> tuple[list[str], list[int], list[str]]:
    not_read: list[int] = []
    in_part: list[str] = []
    objects, _ = read_ddl(ddl, dialect, True, not_read, [], {}, in_part)
    shown = [
        o["name"] + "".join(f" {k['name']}" for k in o.get("constraints") or []) for o in objects
    ]
    return shown, not_read, in_part


def _file(head: str, body: str) -> str:
    return f"CREATE TABLE a (id INT NOT NULL);\n{head.format(body)}\nCREATE TABLE b (id INT);\n"


def _cases() -> list[Any]:
    cases = []
    for dialect, (heads, q) in HEADS.items():
        pieces = [piece.format(q=q) for piece in PIECES]
        for (outer, first), (inner, second) in itertools.product(WRAPS.items(), repeat=2):
            # two deep: the table and the key at the bottom, the pieces around the inner block
            body = first.format(second.format(f"{pieces[0]}\n{CORE}") + "\n" + "\n".join(pieces))
            for number, head in enumerate(heads):
                cases.append(
                    pytest.param(dialect, head, body, id=f"{dialect}-{number}-{outer}-{inner}")
                )
        orders = itertools.permutations([WRAPS["block"].format(CORE), *pieces[1:4]])
        for number, order in enumerate(orders):
            body = "\n".join(order)
            cases.append(pytest.param(dialect, heads[0], body, id=f"{dialect}-order-{number}"))
    return cases


@pytest.mark.parametrize(("dialect", "head", "body"), _cases())
def test_a_body_built_from_pieces_gives_the_two_tables_of_the_file(
    dialect: str, head: str, body: str
) -> None:
    assert _read(_file(head, body), dialect) == (["a", "b"], [], [])


@pytest.mark.parametrize("dialect", list(HEADS))
def test_a_routine_after_a_routine_and_a_table_between(dialect: str) -> None:
    heads, q = HEADS[dialect]
    first = heads[0].format(WRAPS["if"].format(CORE))
    second = heads[-1].format(
        WRAPS["case"].format(f"SELECT {q}end{q};\nCREATE TABLE made2 (id INT);")
    )
    a, c, b = (f"CREATE TABLE {name} (id INT);" for name in "acb")
    ddl = "\n".join([a, first, c, second, b]) + "\n"
    assert _read(ddl, dialect) == (["a", "c", "b"], [], [])


def test_the_head_of_a_routine_may_hold_words_the_count_looks_at() -> None:
    # DECLARE before BEGIN: the semicolons of the declarations end nothing
    head = HEADS["snowflake"][0][1]
    assert _read(_file(head, CORE), "snowflake") == (["a", "b"], [], [])


def test_a_statement_that_ends_before_a_block_begins_changes_nothing() -> None:
    ddl = (
        "CREATE TABLE a (id INT);\n"
        "CREATE TRIGGER t BEFORE INSERT ON a FOR EACH ROW SET NEW.id = 1;\n"
        "CREATE FUNCTION f() RETURNS INT DETERMINISTIC RETURN 1;\n"
        "CREATE TABLE b (id INT);\n"
    )
    assert _read(ddl, "mysql") == (["a", "b"], [], [])


def _as_before(ddl: str, dialect: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The text read with no block rule: no statement is taken as a routine."""
    with monkeypatch.context() as patch:
        patch.setattr(git, "_routine", lambda tokens: False)
        return _read(ddl, dialect)


def test_a_block_that_never_closes_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    # the text is cut at its semicolons as if there were no block
    ddl = (
        "CREATE TABLE a (id INT);\n"
        "CREATE PROCEDURE p() RETURNS STRING LANGUAGE SQL AS BEGIN\n"
        "  SELECT 1;\n  ALTER TABLE a ADD CONSTRAINT pk_in PRIMARY KEY (id);\n"
        "CREATE TABLE b (id INT);\n"
    )
    before = _as_before(ddl, "snowflake", monkeypatch)
    assert before[0] == ["a pk_in", "b"]
    assert _read(ddl, "snowflake") == before


def test_a_script_block_that_is_no_routine_is_read_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ddl = "BEGIN;\nCREATE TABLE a (id INT);\nCOMMIT;\nBEGIN\n  CREATE TABLE x (id INT);\nEND;\n"
    for dialect in ("postgres", "snowflake", "mysql", "databricks"):
        assert _read(ddl, dialect) == _as_before(ddl, dialect, monkeypatch)
        assert _read(ddl, dialect)[0][0] == "a"


def test_a_sql_body_in_postgres_and_a_trigger_in_sqlite() -> None:
    function = (
        "CREATE FUNCTION f() RETURNS int LANGUAGE sql\nBEGIN ATOMIC\n"
        "  SELECT 1;\n  CREATE TABLE made (id int);\nEND;"
    )
    assert _read(_file("{}", function), "postgres")[0] == ["a", "b"]
    trigger = (
        "CREATE TRIGGER trg AFTER INSERT ON a BEGIN\n  INSERT INTO log VALUES (NEW.id);\n"
        "  SELECT CASE WHEN NEW.id > 0 THEN 1 END;\n  CREATE TABLE made (id INTEGER);\nEND;"
    )
    assert _read(_file("{}", trigger), "sqlite")[0] == ["a", "b"]


def test_a_column_named_begin_or_end_is_a_value_not_a_block_word() -> None:
    # MySQL lets a column be named begin or end without quotes
    body = (
        "SELECT end, begin FROM r;\n"
        "UPDATE r SET end = 1 WHERE begin > 0 AND end < 2;\n"
        "INSERT INTO r (begin, end) VALUES (1, 2);\n"
        "SELECT x FROM r ORDER BY end;\n"
        f"{CORE}"
    )
    assert _read(_file(HEADS["mysql"][0][0], body), "mysql") == (["a", "b"], [], [])


def test_a_miscount_never_takes_the_statements_after_the_routine() -> None:
    # the last statement of p has no semicolon, so its END begins no statement and p's block
    # never closes; the count stops at the next routine, and does not run on to the stray END
    ddl = (
        "CREATE TABLE a (id INT);\n"
        "CREATE PROCEDURE p() BEGIN SELECT x AS begin INTO v FROM r END;\n"
        "CREATE TABLE c (id INT);\n"
        "CREATE PROCEDURE q() BEGIN SELECT 1; END;\n"
        "CREATE TABLE b (id INT);\n"
        "CREATE PROCEDURE s() BEGIN SELECT 2; END; END;\n"
        "CREATE TABLE d (id INT);\n"
    )
    assert _read(ddl, "mysql")[0] == ["a", "c", "b", "d"]


@pytest.mark.parametrize("wrap", ["if", "while", "loop", "repeat", "for"])
def test_an_end_that_closes_no_block_keeps_the_body_open(wrap: str) -> None:
    # in the routine's own block: what the body creates after END IF (and the like) is still
    # inside the body
    body = WRAPS[wrap].format("SELECT 1;") + "\n" + CORE
    assert _read(_file(HEADS["mysql"][0][0], body), "mysql") == (["a", "b"], [], [])


def test_a_count_stops_at_a_delimiter_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    # a block still open at a DELIMITER mark: the client ends the statement there, so the text
    # reads as if there were no block, and the END after the mark closes nothing
    ddl = (
        "CREATE TABLE a (id INT);\n"
        "CREATE PROCEDURE p() BEGIN\n  SELECT 1;\n"
        "  ALTER TABLE a ADD CONSTRAINT pk_in PRIMARY KEY (id);\n"
        "DELIMITER //\nSELECT 'x' //\nDELIMITER ;\nEND;\n"
        "CREATE TABLE b (id INT);\n"
    )
    before = _as_before(ddl, "mysql", monkeypatch)
    assert before[0] == ["a pk_in", "b"]
    assert _read(ddl, "mysql") == before


def test_bigquery_a_nested_block_after_a_statement_is_counted() -> None:
    # sqlglot's BigQuery tokenizer keeps BEGIN at the start of a statement, and the rest up to
    # the semicolon, as one string; its words are counted as words
    body = "SELECT 1;\nBEGIN BEGIN CREATE TABLE made (id INT64);\nEND;\nEND;\nBEGIN END;\n" + CORE
    assert _read(_file(HEADS["bigquery"][0][0], body), "bigquery") == (["a", "b"], [], [])


def test_bigquery_a_script_block_that_begins_the_file_is_read_from_its_first_statement() -> None:
    # sqlglot keeps BEGIN and what follows it as one string; no routine here
    ddl = "BEGIN\n  CREATE TABLE ds.x (id INT64);\nEND;\nCREATE TABLE ds.b (id INT64);\n"
    assert _read(ddl, "bigquery")[0] == ["x", "b"]


def _counted(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    real = git._body_end

    def counted(tokens: Any, start: int, *args: Any) -> int | None:
        calls.append(start)
        return real(tokens, start, *args)

    monkeypatch.setattr(git, "_body_end", counted)
    return calls


def test_t_sql_keeps_its_batch_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _counted(monkeypatch)
    ddl = (
        "CREATE PROCEDURE p AS\nBEGIN\n  CREATE TABLE made (id INT);\nEND;\nGO\n"
        "CREATE TABLE b (id INT)\nGO\n"
    )
    assert _read(ddl, "tsql")[0] == ["b"]
    assert calls == []


def test_a_routine_inside_a_delimiter_block_is_counted_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _counted(monkeypatch)
    ddl = (
        "CREATE TABLE a (id INT);\n"
        "DELIMITER //\nCREATE PROCEDURE p()\nBEGIN\n  CREATE TABLE made (id INT);\nEND //\n"
        "DELIMITER ;\n"
        "CREATE PROCEDURE q()\nBEGIN\n  CREATE TABLE made2 (id INT);\nEND;\n"
        "CREATE TABLE b (id INT);\n"
    )
    assert _read(ddl, "mysql")[0] == ["a", "b"]
    # only q, the routine outside the block, is counted
    assert len(calls) == 1
