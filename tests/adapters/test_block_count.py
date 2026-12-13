"""The block count of a routine body follows its statements: BEGIN opens a block and END closes
one only where a statement begins, so ``begin`` and ``end`` used as values (MySQL lets a column
be so named) count nowhere inside a statement, whatever stands next to them.

Every file here is built from pieces whose effect is known. The body of each routine creates
tables named ``in_<n>``; the statements outside every routine create the tables, views and keys
a snapshot must hold, and some of them hold ``end`` (a column list, ``ADD COLUMN end``,
``RENAME COLUMN id TO end``). Each file is checked for two things apart: nothing of a body is
an object, and nothing outside a routine is lost (the ALTER TABLE lines it cannot hold are
named)."""

import itertools
import random
from dataclasses import dataclass, field
from typing import Any

import pytest

import factmodel.adapters.git as git
from factmodel.adapters.git import read_ddl

INT = {
    "mysql": "INT",
    "bigquery": "INT64",
    "snowflake": "INT",
    "databricks": "INT",
    "sqlite": "INTEGER",
    "postgres": "int",
}
HEADS = {
    "mysql": [
        "CREATE PROCEDURE p{n}()\nBEGIN\n{b}\nEND;",
        "CREATE DEFINER=`root`@`%` PROCEDURE `p{n}`(IN x INT, OUT y INT)\nBEGIN\n{b}\nEND;",
        "CREATE TRIGGER trg{n} BEFORE INSERT ON t0 FOR EACH ROW\nBEGIN\n{b}\nEND;",
        "CREATE EVENT e{n} ON SCHEDULE EVERY 1 DAY DO\nBEGIN\n{b}\nEND;",
        "CREATE FUNCTION f{n}(x INT) RETURNS INT DETERMINISTIC\nBEGIN\n{b}\nRETURN 1;\nEND;",
        "CREATE PROCEDURE p{n}()\nmain: BEGIN\n{b}\nEND main;",
        "CREATE PROCEDURE p{n}()\nBEGIN NOT ATOMIC\n{b}\nEND;",
    ],
    "bigquery": [
        "CREATE OR REPLACE PROCEDURE ds.p{n}(x INT64)\nBEGIN\n{b}\nEND;",
        "CREATE PROCEDURE ds.p{n}()\nOPTIONS(strict_mode=false)\nBEGIN\n{b}\nEND;",
    ],
    "snowflake": [
        "CREATE OR REPLACE PROCEDURE p{n}()\nRETURNS STRING\nLANGUAGE SQL\nAS\nBEGIN\n{b}\nEND;",
        "CREATE PROCEDURE p{n}(x INT)\nRETURNS STRING\nLANGUAGE SQL\nAS\nDECLARE\n"
        "  v INT DEFAULT 0;\n  w STRING;\nBEGIN\n{b}\nEND;",
        "CREATE OR REPLACE TASK tk{n}\n  WAREHOUSE = w\n  SCHEDULE = '60 MINUTE'\n"
        "AS\nBEGIN\n{b}\nEND;",
    ],
    "databricks": [
        "CREATE PROCEDURE p{n}()\nLANGUAGE SQL\nSQL SECURITY INVOKER\nAS BEGIN\n{b}\nEND;"
    ],
    "sqlite": [
        "CREATE TRIGGER trg{n} AFTER INSERT ON t0\nBEGIN\n{b}\nEND;",
        "CREATE TRIGGER trg{n} AFTER UPDATE OF id ON t0 FOR EACH ROW WHEN new.id > 0\n"
        "BEGIN\n{b}\nEND;",
    ],
    "postgres": [
        "CREATE FUNCTION f{n}() RETURNS int LANGUAGE sql\nBEGIN ATOMIC\n{b}\nSELECT 1;\nEND;"
    ],
}

# begin and end as values, in every place a statement holds them
VALUES = [
    "SELECT end, begin FROM r;",
    "SET end = 1;",
    "SELECT 1 FROM r WHERE begin > 0 AND end < 5;",
    "SELECT 1 FROM r ORDER BY end;",
    "INSERT INTO r (begin, end) VALUES (1, 2);",
    "UPDATE r SET begin = 1, end = 2;",
    "SELECT x AS begin, y AS end FROM r;",
    "SELECT max(end) FROM r GROUP BY begin;",
    "SELECT 1 FROM r WHERE d BETWEEN begin AND end;",
    "SELECT x AS begin INTO v FROM r;",
    "IF begin IS NULL THEN\n  SET x = 1;\nEND IF;",
    "SET x = CASE WHEN begin IS NULL THEN 1 ELSE 2 END;",
    "SET v = CASE WHEN x THEN end ELSE y END;",
    "SELECT x AS end;",
    "IF end THEN\n  SET x = 1;\nEND IF;",
    "WHILE end > 0 DO\n  SET x = 1;\nEND WHILE;",
    "SELECT a begin, b end FROM r;",
    "SET x = begin + end;",
    "CALL other(begin, end);",
    "SELECT 1 FROM r GROUP BY a HAVING end > 1;",
    "SELECT COALESCE(begin, end) FROM r ORDER BY begin, end;",
    "SET v = CASE WHEN x THEN begin ELSE end END;",
    "SELECT 1 FROM r WHERE NOT begin AND end LIKE begin;",
    "SELECT CASE WHEN a THEN begin END, CASE end WHEN 1 THEN end END FROM r;",
    # the END of this CASE expression is taken for END FOR: the semicolon closes it
    "SELECT id FROM r ORDER BY CASE WHEN a THEN 1 ELSE 0 END FOR UPDATE;",
]
# the places of a body a statement stands in; {} is a statement and a table the body creates
WRAPS = {
    "flat": "{}",
    "block": "BEGIN\n{}\nEND;",
    "labelled block": "lbl: BEGIN\n{}\nEND lbl;",
    "case statement": "CASE WHEN x > 1 THEN\n{}\nELSE\nSELECT 1;\nEND CASE;",
    "case statement ended END;": "CASE x WHEN 1 THEN\n{}\nEND;",
    "after a case expression": "SET z = CASE WHEN q THEN 1 ELSE 2 END;\n{}",
    "handler": "DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN\n{}\nEND;",
    "handler with a list": "DECLARE CONTINUE HANDLER FOR SQLSTATE VALUE '23000', NOT FOUND, 1062"
    " BEGIN\n{}\nEND;",
    "exception section": "BEGIN\nSELECT 1;\nEXCEPTION WHEN OTHER THEN\n{}\nEND;",
    "then block": "IF x > 0 THEN BEGIN\n{}\nEND; END IF;",
    "else block": "IF x > 0 THEN SELECT 1; ELSE BEGIN\n{}\nEND; END IF;",
    "elseif block": "IF x > 0 THEN SELECT 1; ELSEIF x < 0 THEN BEGIN\n{}\nEND; END IF;",
    "do block": "WHILE x < 3 DO BEGIN\n{}\nEND; END WHILE;",
    "loop block": "LOOP BEGIN\n{}\nEND; END LOOP;",
    "repeat block": "REPEAT BEGIN\n{}\nEND; UNTIL x > 3 END REPEAT;",
    "case then block": "CASE WHEN x THEN BEGIN\n{}\nEND; END CASE;",
    "labelled loop": "lp: LOOP\n{}\nLEAVE lp;\nEND LOOP;",
}
# the wraps each dialect's bodies are built with
DIALECT_WRAPS = {
    "mysql": list(WRAPS),
    "bigquery": [
        "flat", "block", "case statement", "exception section", "then block",
        "else block", "elseif block", "do block", "loop block", "repeat block",
    ],
    "snowflake": [
        "flat", "block", "case statement ended END;", "exception section", "then block",
        "do block", "loop block", "repeat block",
    ],
    "databricks": [
        "flat", "block", "labelled block", "case statement", "handler", "then block", "do block",
    ],
}  # fmt: skip


@dataclass
class Built:
    """A file and what it must give."""

    text: str = ""
    names: list[str] = field(default_factory=list)  # objects outside every routine
    keys: list[str] = field(default_factory=list)  # keys they name
    alters: list[int] = field(default_factory=list)  # lines of ALTER TABLE ... end
    inner: list[str] = field(default_factory=list)  # tables the bodies create


class Builder:
    def __init__(self, dialect: str) -> None:
        self.dialect = dialect
        self.int = INT[dialect]
        self.out = Built(names=["t0"])
        self.lines = [f"CREATE TABLE t0 (id {self.int} NOT NULL);"]

    def bait(self) -> str:
        name = f"in_{len(self.out.inner)}"
        self.out.inner.append(name)
        return f"CREATE TABLE {name} (id {self.int}, PRIMARY KEY (id));"

    def add(self, text: str) -> None:
        self.lines.extend(text.split("\n"))

    def outside(self, kinds: list[str]) -> None:
        """Statements outside every routine, among them those that hold ``end``."""
        t = self.int
        for kind in kinds:
            name = f"o{len(self.out.names)}"
            self.out.names.append(name)
            if kind == "table":
                self.add(f"CREATE TABLE {name} (id {t} NOT NULL, v {t});")
            elif kind == "key":
                self.add(f"CREATE TABLE {name} (id {t}, CONSTRAINT {name}_pk PRIMARY KEY (id));")
                self.out.keys.append(f"{name}_pk")
            elif kind == "view":
                self.add(
                    f"CREATE VIEW {name} AS SELECT CASE WHEN id > 1 THEN 1 ELSE 0 END AS f FROM t0;"
                )
            elif kind == "alter key":
                self.add(f"CREATE TABLE {name} (id {t} NOT NULL);")
                self.add(f"ALTER TABLE {name} ADD CONSTRAINT {name}_uq UNIQUE (id);")
                self.out.keys.append(f"{name}_uq")
            elif kind == "columns":
                self.add(f"CREATE TABLE {name} (id {t}, begin {t}, end {t});")
            else:  # "add end" or "rename to end": named as a statement not read
                self.add(f"CREATE TABLE {name} (id {t});")
                change = f"ADD COLUMN end {t}" if kind == "add end" else "RENAME COLUMN id TO end"
                self.add(f"ALTER TABLE {name} {change};")
                self.out.alters.append(len(self.lines))

    def done(self) -> Built:
        self.out.text = "\n".join(self.lines) + "\n"
        self.out.names.sort()
        self.out.keys.sort()
        return self.out


OUTSIDE = ["key", "add end", "table", "columns", "view", "rename to end", "alter key"]


def _read(text: str, dialect: str) -> tuple[list[str], list[str], list[int]]:
    not_read: list[int] = []
    objects, _ = read_ddl(text, dialect, True, not_read, [], {}, [])
    names = sorted(o["name"] for o in objects)
    keys = sorted(
        k["name"]
        for o in objects
        for k in o.get("constraints") or []
        if not k["name"].startswith(("primary_key_", "unique_"))
    )
    return names, keys, not_read


def _check(built: Built, dialect: str, label: str) -> None:
    names, keys, not_read = _read(built.text, dialect)
    made = sorted(set(names) & set(built.inner))
    assert made == [], f"{label}: tables of a body read as objects\n{built.text}"
    lost = sorted(set(built.names) - set(names))
    assert lost == [] and keys == built.keys, f"{label}: lost {lost}, keys {keys}\n{built.text}"
    unnamed = sorted(set(built.alters) - set(not_read))
    assert unnamed == [], f"{label}: ALTER TABLE lines not named {unnamed}\n{built.text}"


def _grid(dialect: str, wrap: str, value: str, number: int) -> Built:
    b = Builder(dialect)
    heads = HEADS[dialect]
    body = WRAPS[wrap].format(f"{value}\n{b.bait()}") + "\n" + b.bait()
    b.add(heads[number % len(heads)].format(n=0, b=body))
    b.outside(OUTSIDE)
    return b.done()


@pytest.mark.parametrize(
    ("dialect", "wrap"), [(d, w) for d, wraps in DIALECT_WRAPS.items() for w in wraps]
)
def test_begin_and_end_as_values_in_every_place_of_a_body(dialect: str, wrap: str) -> None:
    for number, value in enumerate(VALUES):
        _check(_grid(dialect, wrap, value, number), dialect, f"{dialect} {wrap} {value!r}")


# built at random, up to three deep: the sets of pieces grow from plain to wide
PLAIN = [
    "INSERT INTO log VALUES ('END; BEGIN; CASE; CREATE TABLE s (id INT); END IF');",
    "SET x = CASE WHEN x > 1 THEN 1 ELSE 2 END;",
    "SELECT CASE x WHEN 1 THEN 'a' ELSE 'b' END AS c FROM r;",
    "SET x = CASE WHEN y THEN CASE WHEN z THEN 1 ELSE 2 END ELSE 3 END;",
    "SELECT r.end, r.begin FROM r;",
    "SELECT {q}begin{q}, {q}end{q} FROM r;",
    "-- END; BEGIN a comment; CASE\n/* END; BEGIN */ SELECT 1;",
    "BEGIN TRANSACTION;\nSELECT 1;\nCOMMIT;",
    "CALL other(1, 'END');",
    "IF x THEN EXECUTE 'SELECT 1; END'; END IF;",
]
NESTS = [
    "IF x > 0 THEN\n{}\nEND IF;",
    "IF x > 0 THEN\n{}\nELSE\n{}\nEND IF;",
    "WHILE x < 3 DO\n{}\nEND WHILE;",
    "LOOP\n{}\nEND LOOP;",
    "REPEAT\n{}\nUNTIL x > 3 END REPEAT;",
    "BEGIN\n{}\nEND;",
    "lb: BEGIN\n{}\nEND;",
    "CASE WHEN x > 1 THEN\n{}\nELSE\n{}\nEND CASE;",
]
WIDE_NESTS = [
    "DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN\n{}\nEND;",
    "CASE WHEN x > 1 THEN\n{}\nELSE\n{}\nEND;",
    "BEGIN\n{}\nEXCEPTION WHEN OTHER THEN\n{}\nEND;",
    "IF x > 0 THEN\n{}\nELSEIF x < 0 THEN\n{}\nEND IF;",
    "WHILE x < 3 DO\nBEGIN\n{}\nEND;\nEND WHILE;",
    "LOOP\nCASE WHEN x > 1 THEN\n{}\nEND CASE;\nEND LOOP;",
]
SETS = {
    "plain": (PLAIN, NESTS),
    "covered": (PLAIN + VALUES[:8], NESTS),
    "limits": (PLAIN + VALUES[8:16], NESTS),
    "wide": (PLAIN + VALUES, NESTS + WIDE_NESTS),
}
QUOTE = {"snowflake": '"', "sqlite": '"', "postgres": '"'}


def _random(name: str, dialect: str, seed: int) -> Built:
    rng = random.Random(f"{name} {dialect} {seed}")
    flat, nests = SETS[name]
    b = Builder(dialect)
    q = QUOTE.get(dialect, "`")

    def statements(depth: int) -> str:
        return "\n".join(piece(depth) for _ in range(rng.randint(1, 3)))

    def piece(depth: int) -> str:
        if depth > 0 and rng.random() < 0.45:
            nest = rng.choice(nests)
            return nest.format(*(statements(depth - 1) for _ in range(nest.count("{}"))))
        if rng.random() < 0.25:
            return b.bait()
        return rng.choice(flat).replace("{q}", q)

    for number in range(rng.randint(1, 2)):
        # sqlite and postgres bodies hold no blocks
        body = statements(rng.randint(0, 3) if dialect not in ("sqlite", "postgres") else 0)
        b.add(rng.choice(HEADS[dialect]).format(n=number, b=f"{body}\n{b.bait()}"))
        b.outside(rng.sample(OUTSIDE, rng.randint(1, 3)))
    return b.done()


RANDOM = [
    (name, dialect)
    for name in SETS
    for dialect in INT
    if (name == "plain" or dialect != "postgres")
]


@pytest.mark.parametrize(("name", "dialect"), RANDOM)
def test_bodies_built_at_random_from_four_sets_of_pieces(name: str, dialect: str) -> None:
    for seed in range(12):
        _check(_random(name, dialect, seed), dialect, f"{name} {dialect} seed {seed}")


def test_bigquery_a_loop_whose_first_statement_is_a_block() -> None:
    # the tokenizer keeps WHILE, LOOP, REPEAT, ELSEIF and EXCEPTION, and what follows up to the
    # semicolon, as one string: its words are counted, so the BEGIN inside it opens a block
    for wrap in ("do block", "loop block", "repeat block", "elseif block", "exception section"):
        b = Builder("bigquery")
        inner = WRAPS[wrap].format("BEGIN\n" + b.bait() + "\nEND;")
        b.add(HEADS["bigquery"][0].format(n=0, b=f"{inner}\n{b.bait()}"))
        b.outside(["table", "add end", "key"])
        _check(b.done(), "bigquery", wrap)


def test_between_begin_and_end_then_a_column_end_added() -> None:
    # BETWEEN begin AND end, then ADD COLUMN end: four tables held, the ALTER TABLE line named
    text = (
        "CREATE TABLE a (id INT);\n"
        "CREATE PROCEDURE p()\nBEGIN\n  SELECT 1 FROM r WHERE d BETWEEN begin AND end;\nEND;\n"
        "CREATE TABLE b (id INT, PRIMARY KEY (id));\n"
        "CREATE TABLE c (id INT);\n"
        "ALTER TABLE c ADD COLUMN end DATE;\n"
        "CREATE TABLE d (id INT);\n"
    )
    names, _, not_read = _read(text, "mysql")
    assert (names, not_read) == (["a", "b", "c", "d"], [8])


def test_a_parameter_named_begin_or_declare_is_no_block_word() -> None:
    body = "BEGIN\n  SELECT 1;\nEND;\nCREATE TABLE in_0 (id INT);"
    for params in ("(begin INT)", "(IN begin INT, OUT end INT)", "(x INT, begin INT)"):
        text = f"CREATE TABLE a (id INT);\nCREATE PROCEDURE p{params}\nBEGIN\n{body}\nEND;\n"
        assert _read(text + "CREATE TABLE b (id INT);\n", "mysql")[0] == ["a", "b"], params
    # a parameter named declare holds no semicolon: the block after the table ends at its END
    text = (
        "CREATE TABLE a (id INT);\n"
        "CREATE FUNCTION f(declare INT) RETURNS INT AS 'declare + 1';\n"
        "CREATE TABLE b (id INT);\n"
        "BEGIN\n  SELECT 1;\nEND;\n"
        "CREATE TABLE c (id INT);\n"
    )
    assert _read(text, "snowflake")[0] == ["a", "b", "c"]


def test_an_oracle_label_begins_a_statement() -> None:
    text = (
        "CREATE TABLE a (id NUMBER);\n"
        "CREATE OR REPLACE PROCEDURE p IS\nBEGIN\n"
        "  <<inner>>\n  BEGIN\n    v := 1;\n  END inner;\n"
        "  ALTER TABLE a ADD CONSTRAINT a_pk PRIMARY KEY (id);\nEND;\n/\n"
        "CREATE TABLE b (id NUMBER)\n/\n"
    )
    names, keys, _ = _read(text, "oracle")
    assert (names, keys) == (["a", "b"], [])


def test_a_count_stops_at_the_create_of_another_routine() -> None:
    # p never closes (its last statement has no semicolon); the count stops at q's CREATE and
    # does not run on to the END that closes q
    text = (
        "CREATE TABLE a (id INT);\n"
        "CREATE PROCEDURE p() BEGIN SELECT 1 END;\n"
        "CREATE TABLE c (id INT);\n"
        "CREATE PROCEDURE q() BEGIN\n  CREATE TABLE in_0 (id INT);\nEND;\n"
        "CREATE TABLE b (id INT);\n"
    )
    assert _read(text, "mysql")[0] == ["a", "b", "c"]


def _as_before(text: str, dialect: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The text read with no block rule: no statement is taken as a routine."""
    with monkeypatch.context() as patch:
        patch.setattr(git, "_routine", lambda tokens: False)
        return _read(text, dialect)


AFTER = (
    "CREATE TABLE b (id INT, CONSTRAINT b_pk PRIMARY KEY (id));\n"
    "CREATE TABLE c (id INT);\nALTER TABLE c ADD COLUMN end DATE;\n"
    "CREATE TABLE d (id INT, begin INT, end INT);\n"
    "BEGIN\n  SELECT 1;\nEND;\n"
    "CREATE TABLE e (id INT);\n"
)


def test_limit_a_last_statement_with_no_semicolon_reads_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = (
        "CREATE TABLE a (id INT);\n"
        "CREATE PROCEDURE p() RETURNS STRING LANGUAGE SQL AS\nBEGIN\n"
        "  ALTER TABLE a ADD CONSTRAINT a_pk PRIMARY KEY (id)\nEND;\n" + AFTER
    )
    got = _read(text, "snowflake")
    assert got == _as_before(text, "snowflake", monkeypatch)
    assert got[0] == ["a", "b", "c", "d", "e"]
    assert got[1] == ["b_pk"]


def test_limit_a_body_that_creates_a_routine_of_its_own_reads_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = (
        "CREATE TABLE a (id INT64);\n"
        "CREATE PROCEDURE ds.p()\nBEGIN\n"
        "  CREATE TEMP FUNCTION f(x INT64) AS (x + 1);\n"
        "  CREATE TABLE ds.made (id INT64);\nEND;\n" + AFTER.replace("INT", "INT64")
    )
    got = _read(text, "bigquery")
    assert got == _as_before(text, "bigquery", monkeypatch)
    # as before: the table the body creates is an object; nothing after the routine is lost
    assert got[0] == ["a", "b", "c", "d", "e", "made"]


def test_a_one_statement_handler_that_begins_with_begin_as_a_value() -> None:
    # the statement a handler runs begins after its conditions, so ``SELECT begin`` there is a
    # value; nothing of the body is an object and nothing after the routine is lost
    for conditions in ("NOT FOUND", "SQLSTATE '02000'", "SQLEXCEPTION, SQLWARNING, 1329"):
        text = (
            "CREATE TABLE a (id INT);\n"
            "CREATE PROCEDURE p()\nBEGIN\n"
            f"  DECLARE CONTINUE HANDLER FOR {conditions} SELECT begin INTO v FROM r;\n"
            "  CREATE TABLE in_0 (id INT);\nEND;\n" + AFTER
        )
        got = _read(text, "mysql")
        assert got[0] == ["a", "b", "c", "d", "e"], conditions
        assert got[1] == ["b_pk"]


def test_a_written_string_after_a_command_word_is_no_command_string() -> None:
    # EXECUTE after THEN does not begin a statement for the tokenizer, so the string after it
    # is the file's own: its semicolon and its END are no words of the body
    for dialect in ("mysql", "bigquery", "snowflake"):
        int_ = INT[dialect]
        text = (
            f"CREATE TABLE a (id {int_});\n"
            + HEADS[dialect][0].format(
                n=0,
                b=f"IF x THEN EXECUTE 'SELECT 1; END'; END IF;\nCREATE TABLE in_0 (id {int_});",
            )
            + f"\nCREATE TABLE b (id {int_});\n"
        )
        assert _read(text, dialect)[0] == ["a", "b"], dialect


@pytest.mark.parametrize("count", list(itertools.product((1, 2), repeat=2)))
def test_routines_in_a_row_each_count_alone(count: tuple[int, int]) -> None:
    # a CASE expression left open by END FOR in one routine does not reach the next
    first, second = count
    value = VALUES[-1]
    bodies = [f"{value}\nCREATE TABLE in_{n} (id INT);" for n in range(first + second)]
    text = "CREATE TABLE a (id INT);\n"
    for n, body in enumerate(bodies):
        text += HEADS["mysql"][n % 2].format(n=n, b=body) + f"\nCREATE TABLE o{n} (id INT);\n"
    names = _read(text, "mysql")[0]
    assert names == sorted(["a", *(f"o{n}" for n in range(len(bodies)))])


def test_limit_an_end_alone_after_a_block_never_closed_closes_it() -> None:
    # stated in the docstring: the statements between are taken into the body
    text = (
        "CREATE TABLE a (id int);\n"
        "CREATE FUNCTION f() RETURNS int LANGUAGE sql\nBEGIN ATOMIC\n  SELECT 1\nEND;\n"
        "CREATE TABLE b (id int);\n"
        "BEGIN;\nCREATE TABLE c (id int);\nEND;\n"
        "CREATE TABLE d (id int);\n"
    )
    assert _read(text, "postgres")[0] == ["a", "d"]


@pytest.mark.parametrize("name", ['"end"', '"begin"'])
def test_a_quoted_name_that_begins_a_statement_is_no_block_word(name: str) -> None:
    # Snowflake: a statement may begin with a variable; quoted, begin and end are names
    text = (
        "CREATE TABLE a (id INT);\n"
        + HEADS["snowflake"][0].format(
            n=0, b=f"{name} := 1;\nCREATE TABLE in_0 (id INT);\nRETURN 'x';"
        )
        + "\nCREATE TABLE b (id INT);\n"
    )
    assert _read(text, "snowflake")[0] == ["a", "b"]


def test_a_word_after_a_dot_is_a_name() -> None:
    # r.case is a column: no CASE expression opens, so THEN begins the block after it
    body = "IF r.case > 0 THEN BEGIN\n  SELECT r.end, r.begin FROM r;\nEND; END IF;\n"
    text = (
        "CREATE TABLE a (id INT);\n"
        + HEADS["mysql"][0].format(n=0, b=body + "CREATE TABLE in_0 (id INT);")
        + "\nCREATE TABLE b (id INT);\n"
    )
    assert _read(text, "mysql")[0] == ["a", "b"]


# each entry of _OPENS_STATEMENT, a word and the first word of the statement it belongs to, with a
# dialect that writes it and a statement in which a block follows the word
BLOCK_AFTER = [
    ("THEN", "IF", "mysql", "IF x > 0 THEN {} END IF;"),
    ("THEN", "ELSEIF", "mysql", "IF x > 0 THEN SELECT 1; ELSEIF x < 0 THEN {} END IF;"),
    ("THEN", "ELSIF", "oracle", "IF x > 0 THEN NULL; ELSIF x < 0 THEN {} END IF;"),
    ("THEN", "CASE", "mysql", "CASE WHEN x > 0 THEN {} END CASE;"),
    ("THEN", "WHEN", "mysql", "CASE WHEN x > 0 THEN SELECT 1; WHEN x < 0 THEN {} END CASE;"),
    ("THEN", "WHEN", "bigquery", "CASE WHEN x > 0 THEN SELECT 1; WHEN x < 0 THEN {} END CASE;"),
    ("THEN", "WHEN", "oracle", "CASE x WHEN 1 THEN NULL; WHEN 2 THEN {} END CASE;"),
    ("THEN", "EXCEPTION", "snowflake", "BEGIN\nSELECT 1;\nEXCEPTION WHEN OTHER THEN {} END;"),
    ("DO", "WHILE", "mysql", "WHILE x < 3 DO {} END WHILE;"),
    ("DO", "FOR", "bigquery", "FOR r IN (SELECT id FROM t0) DO {} END FOR;"),
    ("DO", "FOR", "databricks", "FOR r AS SELECT id FROM t0 DO {} END FOR;"),
    ("DO", "FOR", "snowflake", "FOR i IN 1 TO 3 DO {} END FOR;"),
    ("LOOP", "LOOP", "mysql", "LOOP {} END LOOP;"),
    ("LOOP", "FOR", "oracle", "FOR i IN 1..3 LOOP {} END LOOP;"),
    ("LOOP", "WHILE", "oracle", "WHILE x < 3 LOOP {} END LOOP;"),
    ("ELSE", "ELSE", "mysql", "IF x > 0 THEN SELECT 1; ELSE {} END IF;"),
    ("REPEAT", "REPEAT", "mysql", "REPEAT {} UNTIL x > 3 END REPEAT;"),
    ("ATOMIC", "ATOMIC", "databricks", "BEGIN ATOMIC {} END;"),
    ("ATOMIC", "NOT", "mysql", "BEGIN NOT ATOMIC {} END;"),
]
ORACLE_HEAD = "CREATE OR REPLACE PROCEDURE p{n} IS\nBEGIN\n{b}\nEND;\n/"


def test_every_word_that_begins_a_statement_has_a_row() -> None:
    table = {(word, first) for word, firsts in git._OPENS_STATEMENT.items() for first in firsts}
    assert {(word, first) for word, first, _, _ in BLOCK_AFTER} == table


@pytest.mark.parametrize(
    ("word", "first", "dialect", "statement"),
    BLOCK_AFTER,
    ids=[f"{word} of {first}-{dialect}" for word, first, dialect, _ in BLOCK_AFTER],
)
def test_a_block_after_each_word_that_begins_a_statement(
    word: str, first: str, dialect: str, statement: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    int_ = INT.get(dialect, "NUMBER")
    head = HEADS[dialect][0] if dialect in HEADS else ORACLE_HEAD
    block = f"BEGIN\nCREATE TABLE in_0 (id {int_});\nEND;"
    body = f"{statement.format(block)}\nCREATE TABLE in_1 (id {int_});"
    text = (
        f"CREATE TABLE a (id {int_});\n"
        + head.format(n=0, b=body)
        + f"\nCREATE TABLE b (id {int_});\n"
    )
    assert _read(text, dialect)[0] == ["a", "b"]
    # without the entry the block opens nothing, so its END closes the routine too early
    kept = git._OPENS_STATEMENT[word] - {first}
    monkeypatch.setitem(git._OPENS_STATEMENT, word, kept)
    assert _read(text, dialect)[0] == ["a", "b", "in_1"]


def test_an_empty_atomic_body_ends_at_its_end() -> None:
    # PostgreSQL takes a body with no statement: the word after ATOMIC closes the block, and the
    # END of a later transaction closes nothing
    text = (
        "CREATE TABLE a (id int);\n"
        "CREATE FUNCTION f() RETURNS void LANGUAGE sql\nBEGIN ATOMIC END;\n"
        "CREATE TABLE b (id int);\n"
        "BEGIN;\nCREATE TABLE c (id int);\nEND;\n"
        "CREATE TABLE d (id int);\n"
    )
    assert _read(text, "postgres")[0] == ["a", "b", "c", "d"]


@pytest.mark.parametrize(
    "statement",
    [
        # only in a DECLARE statement does HANDLER begin a list of conditions: here it is a column,
        # and the END after it closes the CASE expression
        "IF CASE WHEN x THEN handler END > 0 THEN BEGIN\nSELECT 1;\nEND; END IF;",
        # a column at the end of a cursor's query: the semicolon ends the DECLARE statement, and
        # the block after it is a block
        "DECLARE c CURSOR FOR SELECT id FROM r ORDER BY handler;\nBEGIN\nSELECT 1;\nEND;",
    ],
    ids=["outside declare", "before a semicolon"],
)
def test_a_column_named_handler_begins_no_conditions(statement: str) -> None:
    text = (
        "CREATE TABLE a (id INT);\n"
        + HEADS["mysql"][0].format(n=0, b=f"{statement}\nCREATE TABLE in_0 (id INT);")
        + "\nCREATE TABLE b (id INT);\n"
    )
    assert _read(text, "mysql")[0] == ["a", "b"]


@pytest.mark.parametrize("dialect", ["postgres", "duckdb", "redshift"])
def test_a_command_whose_text_does_not_split_into_tokens_stops_nothing(dialect: str) -> None:
    # the tokenizer keeps what follows EXECUTE as one string and takes a ``$`` before the
    # semicolon; the string alone ends at the ``$``, which it cannot split, so it stays one string
    text = (
        "CREATE TABLE a (id int);\n"
        "CREATE FUNCTION f() RETURNS int LANGUAGE sql\nBEGIN ATOMIC\n"
        "  SELECT 1;\n  EXECUTE stmt $;\n  CREATE TABLE in_0 (id int);\nEND;\n"
        "CREATE TABLE b (id int);\n"
    )
    assert _read(text, dialect)[0] == ["a", "b"]
