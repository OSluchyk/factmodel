"""PostgreSQL holds a name written without quotes in lower case, and the DDL reader writes it so
(D-048, #92). A quoted name stays as written; every other dialect is read as written."""

import re
import uuid
from typing import Any

import pytest

from factmodel.adapters.git import read_ddl, words
from factmodel.adapters.sql import SqlAdapter
from tests.adapters.helpers import PG_DSN, needs_pg, source

Neutral = dict[str, tuple[list[tuple[str, bool]], list[tuple[str, tuple[str, ...], Any]]]]

# schemas written with mixed letters, each as PostgreSQL 16 takes it
SCHEMAS = {
    "tables and keys": """
CREATE TABLE Areas (Area_Code TEXT PRIMARY KEY, "Title" TEXT NOT NULL, NAME text, Date DATE,
  "select" int);
CREATE TABLE Counts (Id INT, Area_Code TEXT REFERENCES AREAS (AREA_CODE), Year INT NOT NULL,
  CONSTRAINT Counts_PK PRIMARY KEY (ID), CONSTRAINT U UNIQUE (Id, AREA_code),
  FOREIGN KEY (Area_Code) REFERENCES areas);
CREATE TABLE "Mixed" ("X" int PRIMARY KEY, x int);
CREATE TABLE Refs (M int REFERENCES "Mixed" ("X"), N int, Alter int, "Between" int,
  UNIQUE (ALTER, N));
""",
    "keys added later": """
CREATE TABLE Parent (ID int, Code text, Other text);
CREATE TABLE Child (ID int, Parent_ID int, Code TEXT);
ALTER TABLE PARENT ADD CONSTRAINT Parent_PK PRIMARY KEY (id);
ALTER TABLE ONLY parent ADD UNIQUE (CODE);
ALTER TABLE Child ADD CONSTRAINT FK FOREIGN KEY (PARENT_ID) REFERENCES Parent (Id);
COMMENT ON TABLE PARENT IS 'the parent';
COMMENT ON COLUMN Parent.CODE IS 'the code';
""",
    "views": """
CREATE TABLE Base (A int, "B" text, C date);
CREATE VIEW V1 AS SELECT A, "B", C AS Renamed, A + 1 AS "Sum" FROM BASE;
CREATE VIEW "V2" (One, "Two") AS SELECT a, c FROM base;
""",
    "a schema on the names": """
CREATE TABLE Stats.Areas (Area_Code TEXT PRIMARY KEY);
CREATE TABLE STATS.Counts (ID int, Area_Code TEXT,
  FOREIGN KEY (AREA_CODE) REFERENCES stats.AREAS (area_code));
ALTER TABLE Stats.Counts ADD PRIMARY KEY (Id);
""",
    "one name quoted and not": """
CREATE TABLE "A" (X int PRIMARY KEY);
CREATE TABLE A (Y int PRIMARY KEY);
CREATE TABLE B (X int REFERENCES "A" (X), Y int REFERENCES A (Y));
""",
    "names that are words, and items read alone": """
CREATE TABLE Odd (Alter INT CHECK (ALTER > 0), DROP INT,
  N INT GENERATED ALWAYS AS (DROP * 2) STORED, UNIQUE (DROP, Alter));
CREATE TABLE Lists (Tags TEXT[], Grid INT ARRAY, Bits BIT VARYING(3),
  Nat NATIONAL CHARACTER VARYING(5), PRIMARY KEY (TAGS));
""",
    "letters outside A to Z": """
CREATE TABLE ÀÉÎ_Table (Ünïcode int PRIMARY KEY, ΣΑΣ int);
""",
}


def _keys(constraints: list[Any] | None) -> list[tuple[str, tuple[str, ...], Any]]:
    out = []
    for c in constraints or []:
        doc = c if isinstance(c, dict) else c.model_dump()
        ref = doc.get("references")
        target = (ref["object"], tuple(ref["fields"])) if ref else None
        out.append((doc["constraint_type"], tuple(doc["fields"]), target))
    return sorted(out, key=repr)


def _declared(ddl: str, dialect: str = "postgres") -> Neutral:
    lines: list[int] = []
    in_part: list[str] = []
    objects, _ = read_ddl(ddl, dialect, True, lines, None, None, in_part)
    assert (lines, in_part) == ([], [])
    return {
        o["name"]: (
            [(f["name"], f.get("nullable", True)) for f in o["fields"]],
            _keys(o.get("constraints")),
        )
        for o in objects
    }


def _deployed(ddl: str) -> Neutral:
    from sqlalchemy import create_engine, text

    assert PG_DSN is not None
    schema = f"t_{uuid.uuid4().hex[:8]}"
    engine = create_engine(PG_DSN)
    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        conn.execute(text(f'SET search_path TO "{schema}"'))
        conn.execute(text(re.sub(r"(?i)\bstats\.", f"{schema}.", ddl)))
    try:
        url = f"{PG_DSN}?options=-csearch_path%3D{schema}"
        snap = SqlAdapter().reflect(source(engine="postgres", location="shop"), url, "2026-11-01")
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()
    return {
        o.name: ([(f.name, f.nullable) for f in o.fields], _keys(o.constraints))
        for o in snap.objects
    }


@needs_pg
@pytest.mark.parametrize("name", list(SCHEMAS))
def test_ddl_and_catalog_give_the_same_names_and_keys(name: str) -> None:
    """#92: one schema, read from its DDL and from the catalog of PostgreSQL."""
    declared = _declared(SCHEMAS[name])
    assert declared == _deployed(SCHEMAS[name])
    assert declared  # and it holds something


def test_the_reading_of_the_report() -> None:
    """`Stats.Areas` is the object `areas`, and the key of another table to it is held."""
    held = _declared(SCHEMAS["a schema on the names"])
    assert held == {
        "areas": ([("area_code", False)], [("primary_key", ("area_code",), None)]),
        "counts": (
            [("id", False), ("area_code", True)],
            [
                ("foreign_key", ("area_code",), ("areas", ("area_code",))),
                ("primary_key", ("id",), None),
            ],
        ),
    }


def test_a_quoted_name_stays_as_written() -> None:
    held = _declared('CREATE TABLE "Areas" ("Area_Code" text, AREA_code int, "area_CODE" date);')
    assert list(held) == ["Areas"]
    assert [name for name, _ in held["Areas"][0]] == ["Area_Code", "area_code", "area_CODE"]


def test_a_name_quoted_and_the_same_name_not_quoted_are_two_objects() -> None:
    held = _declared(SCHEMAS["one name quoted and not"])
    assert set(held) == {"A", "a", "b"}
    assert held["b"][1] == [
        ("foreign_key", ("x",), ("A", ("x",))),
        ("foreign_key", ("y",), ("a", ("y",))),
    ]


def test_only_the_letters_a_to_z_are_folded() -> None:
    """PostgreSQL folds no other letter in a database encoded as UTF-8."""
    held = _declared(SCHEMAS["letters outside A to Z"])
    assert list(held) == ["ÀÉÎ_table"]
    assert [name for name, _ in held["ÀÉÎ_table"][0]] == ["Ünïcode", "ΣΑΣ"]
    assert words.held("ÀBÇ_İ", "postgres") == "ÀbÇ_İ"


def test_what_a_later_statement_says_joins_whatever_its_letters() -> None:
    """A description, a key and a drop reach the table: the names are one name."""
    lines: list[int] = []
    in_part: list[str] = []
    text = (
        "CREATE TABLE Orders (Id int, Code text);\n"
        "COMMENT ON TABLE ORDERS IS 'the orders';\n"
        "COMMENT ON COLUMN orders.ID IS 'the id';\n"
        "ALTER TABLE orders ADD CONSTRAINT Orders_PK PRIMARY KEY (ID);\n"
        "CREATE UNIQUE INDEX Orders_Code ON ORDERS (CODE);\n"
    )
    (orders,), _ = read_ddl(text, "postgres", True, lines, None, None, in_part)
    assert (orders["name"], orders["description"]) == ("orders", "the orders")
    assert [(f["name"], f.get("description")) for f in orders["fields"]] == [
        ("id", "the id"),
        ("code", None),
    ]
    assert [(k["constraint_type"], k["name"], k["fields"]) for k in orders["constraints"]] == [
        ("primary_key", "orders_pk", ["id"]),
        ("unique", "orders_code", ["code"]),
    ]
    assert (lines, in_part) == ([], [])


def test_the_type_text_keeps_its_letters() -> None:
    """Only names are folded: the type stays as the file writes it."""
    objects, _ = read_ddl(
        "CREATE TYPE Mood AS ENUM ('a');\n"
        'CREATE TABLE T (A VARCHAR(10), B Mood, C PG_CATALOG."int4", D Numeric(10, 2)[]);',
        "postgres",
        True,
    )
    assert [(f["name"], f["type"], f["type_class"]) for f in objects[0]["fields"]] == [
        ("a", "VARCHAR(10)", "text"),
        ("b", "Mood", "text"),
        ("c", 'PG_CATALOG."int4"', "integer"),
        ("d", "Numeric(10, 2)", "decimal"),
    ]


@pytest.mark.parametrize(
    "dialect",
    ["duckdb", "sqlite", "mysql", "tsql", "bigquery", "snowflake", "oracle", "redshift"],
)
def test_every_other_dialect_is_read_as_written(dialect: str) -> None:
    """Also one whose engine folds to upper case, and one derived from PostgreSQL."""
    assert not words.folds(dialect)
    objects, _ = read_ddl("CREATE TABLE Areas (Area_Code INT, NAME INT);", dialect, True)
    assert [(o["name"], [f["name"] for f in o["fields"]]) for o in objects] == [
        ("Areas", ["Area_Code", "NAME"])
    ]


def test_the_rule_is_for_the_dialect_postgres_itself() -> None:
    assert words.folds("postgres")
    assert not words.folds("") and not words.folds("materialize") and not words.folds("risingwave")
    assert words.held("Areas", "postgres") == "areas"
    assert words.held("Areas", "duckdb") == "Areas"


# a text in mixed letters and the same text in lower case read to the same snapshot
FORMS = [
    "CREATE TABLE T (A INT PRIMARY KEY, B TEXT NOT NULL, UNIQUE (B, A));",
    "CREATE TABLE P (A INT PRIMARY KEY); CREATE TABLE T (X INT REFERENCES P (A));",
    "CREATE TABLE P (A INT PRIMARY KEY); CREATE TABLE T (X INT REFERENCES P);",
    "CREATE TABLE P (A INT, B INT, PRIMARY KEY (A, B));"
    " CREATE TABLE T (X INT, Y INT, FOREIGN KEY (X, Y) REFERENCES P (A, B));",
    "CREATE TABLE S.T (A INT); ALTER TABLE S.T ADD PRIMARY KEY (A);",
    "CREATE TABLE T (A INT); ALTER TABLE ONLY T ADD CONSTRAINT K UNIQUE (A);",
    "CREATE TABLE T (A INT, CONSTRAINT K UNIQUE (A)); ALTER TABLE T DROP CONSTRAINT K;",
    "CREATE TABLE T (A INT); ALTER TABLE T ADD CONSTRAINT K UNIQUE (A);"
    " ALTER TABLE T DROP CONSTRAINT K;",
    "CREATE TABLE P (A INT PRIMARY KEY); CREATE TABLE T (X INT);"
    " ALTER TABLE T ADD CONSTRAINT F FOREIGN KEY (X) REFERENCES P (A) NOT VALID;"
    " ALTER TABLE T VALIDATE CONSTRAINT F;",
    "CREATE TABLE T (A INT); CREATE UNIQUE INDEX IX ON T (A); DROP INDEX IX;",
    "CREATE TABLE T (A INT); CREATE UNIQUE INDEX IX ON T USING BTREE (A ASC NULLS LAST);",
    "CREATE TABLE T (A INT); DROP TABLE T;",
    "CREATE TABLE T (A INT); ALTER TABLE T RENAME TO U;",
    "CREATE TABLE T (A INT); ALTER TABLE T ADD COLUMN B INT;",
    "CREATE TABLE T (A INT); COMMENT ON TABLE T IS 'x'; COMMENT ON COLUMN T.A IS 'y';",
    "CREATE TABLE T (A INT); CREATE VIEW V AS SELECT A, A AS B FROM T; COMMENT ON VIEW V IS 'x';",
    "CREATE TABLE T (A INT); CREATE VIEW V (X) AS SELECT A FROM T; DROP VIEW V;",
    "CREATE TABLE T (A INT); CREATE MATERIALIZED VIEW M AS SELECT A FROM T;",
    "CREATE TABLE T (NAME INT, DATE INT, TYPE INT, ALTER INT, PRIMARY KEY (NAME, ALTER));",
    "CREATE TABLE T (A INT FOO BAR, B INT, PRIMARY KEY (B));",
    "CREATE TEMPORARY TABLE T (A INT); CREATE TABLE U (A INT);",
    "CREATE TABLE T (A INT GENERATED ALWAYS AS IDENTITY, B INT DEFAULT 1 CHECK (B > A));",
    "CREATE TABLE T (A INT) PARTITION BY RANGE (A); CREATE TABLE T1 PARTITION OF T DEFAULT;",
    "CREATE TABLE T (A INT); CREATE TABLE U (LIKE T, B INT);",
    "CREATE TABLE T (A INT); SELECT A INTO U FROM T;",
]


def _all(text: str) -> tuple[Any, list[int], list[str]]:
    lines: list[int] = []
    in_part: list[str] = []
    objects, _ = read_ddl(text.replace("; ", ";\n"), "postgres", True, lines, None, None, in_part)
    held = [
        (
            o["name"],
            o["object_type"],
            o.get("description"),
            [(f["name"], f.get("nullable", True), f.get("description")) for f in o["fields"]],
            [
                (k["name"], k["enforced"], k["constraint_type"], k["fields"], k.get("references"))
                for k in o.get("constraints") or []
            ],
        )
        for o in objects
    ]
    return held, lines, sorted(in_part)


def _mixed(text: str) -> str:
    """Every second letter of each word in lower case: no word keeps the letters of another."""
    return re.sub(
        r"[A-Za-z_]+|'[^']*'",
        lambda m: (
            m[0]
            if m[0].startswith("'")
            else "".join(c.lower() if k % 2 else c.upper() for k, c in enumerate(m[0]))
        ),
        text,
    )


@pytest.mark.parametrize("form", FORMS)
def test_the_letters_of_a_text_do_not_change_what_is_read(form: str) -> None:
    lower = _all(form.lower())
    assert _all(form) == lower
    assert _all(_mixed(form)) == lower
    assert lower[0] or lower[1]  # the form says something
