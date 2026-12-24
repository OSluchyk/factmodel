"""A column named by a word of the language (``alter``, ``between``, ``drop``) that a check or
a key names again, and a key that ``ALTER TABLE`` adds on such a column. PostgreSQL and DuckDB
take such a word as a name without quotes; sqlglot reads it at the head of a column and
nowhere else. The reader holds the column and the key as it does for a plain name. DuckDB
judges in process, PostgreSQL when ``FACT_PG_DSN`` is set; each engine is asked about the words
below, and with ``FACT_NAME_GRID=1`` about every word of the dialect's tokenizer."""

import os
import uuid
from collections.abc import Callable
from typing import Any

import duckdb
import pytest
from sqlglot.dialects.dialect import Dialect

from factmodel.adapters import git
from factmodel.adapters.base import AdapterError
from factmodel.adapters.git import read_ddl, words
from tests.adapters.helpers import PG_DSN, needs_pg

WHOLE = os.environ.get("FACT_NAME_GRID") == "1"
# words an engine takes as the name of a column that sqlglot reads as syntax in a check or a
# key, and words it reads as a name there; the nine DuckDB reads as a value or a type
WORDS = [
    *("alter", "between", "drop", "glob", "insert", "partitioned_by", "qualify", "regexp"),
    *("revoke", "rlike", "rollback", "uncache", "xor", "values", "force", "grant", "install"),
    *("name", "date", "type", "comment", "index", "key", "text", "left", "replace", "plain"),
    *("current_catalog", "current_date", "current_time", "current_timestamp", "current_user"),
    *("localtime", "localtimestamp", "session_user", "map"),
]
OTHER = "CREATE TABLE o ({w} INT PRIMARY KEY, a INT, UNIQUE (a, {w}));\n"
FORMS = [
    "CREATE TABLE t ({w} INT CHECK ({w} > 0), n INT);",
    "CREATE TABLE t ({w} INT, n INT, CHECK ({w} > 0));",
    "CREATE TABLE t ({w} INT NOT NULL, n INT, PRIMARY KEY ({w}));",
    "CREATE TABLE t ({w} INT, n INT, CONSTRAINT u UNIQUE (n, {w}), CHECK (n > {w} OR {w} = 1));",
    OTHER + "CREATE TABLE t ({w} INT REFERENCES o ({w}), n INT,"
    " FOREIGN KEY (n, {w}) REFERENCES o (a, {w}));",
    "CREATE TABLE t ({w} INT CHECK ({w} BETWEEN 1 AND 2 AND n BETWEEN {w} AND {w}), n INT,"
    " CHECK ({w} IS NULL OR {w} IN (1, 2) OR n = ({w})));",
    "CREATE TABLE t ({w} INT NOT NULL, n INT);\nALTER TABLE t ADD PRIMARY KEY ({w});",
    "CREATE TABLE t ({w} INT NOT NULL, n INT);\nALTER TABLE t ADD CONSTRAINT u UNIQUE ({w}, n);",
    "CREATE TABLE t ({w} INT NOT NULL, n INT);\nALTER TABLE t ADD UNIQUE ({w});",
    OTHER + "CREATE TABLE t ({w} INT, n INT);\n"
    "ALTER TABLE t ADD CONSTRAINT f FOREIGN KEY (n, {w}) REFERENCES o (a, {w});",
]
Held = tuple[list[str], list[tuple[str, tuple[str, ...]]]]


def _words(dialect: str) -> list[str]:
    if not WHOLE:
        return WORDS
    keywords = Dialect.get_or_raise(dialect).tokenizer_class.KEYWORDS
    return sorted({k.lower() for k in keywords if k.replace("_", "").isalpha()} | set(WORDS))


def _read(text: str, dialect: str) -> tuple[Held | None, list[str], list[int]]:
    """The columns and the keys of ``t`` as the reader gives them, and what it lists."""
    in_part: list[str] = []
    not_read: list[int] = []
    objects, _ = read_ddl(text, dialect, True, not_read=not_read, in_part=in_part)
    t = next((o for o in objects if o["name"] == "t"), None)
    if t is None:
        return None, in_part, not_read
    keys = sorted((k["constraint_type"], tuple(k["fields"])) for k in t.get("constraints", []))
    return ([f["name"] for f in t["fields"]], keys), in_part, not_read


def _duckdb(text: str) -> Held | None:
    kinds = {"PRIMARY KEY": "primary_key", "UNIQUE": "unique", "FOREIGN KEY": "foreign_key"}
    query = (
        "SELECT constraint_type, constraint_column_names FROM duckdb_constraints() "
        "WHERE table_name = 't' AND constraint_type IN ('PRIMARY KEY', 'UNIQUE', 'FOREIGN KEY')"
    )
    with duckdb.connect() as conn:
        try:
            conn.execute(text)
        except duckdb.Error:
            return None
        columns = [row[0] for row in conn.execute("DESCRIBE t").fetchall()]
        keys = sorted((kinds[kind], tuple(names)) for kind, names in conn.execute(query).fetchall())
    return columns, keys


def _postgres(conn: Any, text: str) -> Held | None:
    import psycopg

    kinds = {"p": "primary_key", "u": "unique", "f": "foreign_key"}
    columns = (
        "SELECT attname FROM pg_attribute "
        "WHERE attrelid = 't'::regclass AND attnum > 0 ORDER BY attnum"
    )
    keys = (
        "SELECT contype, ARRAY(SELECT attname FROM unnest(conkey) WITH ORDINALITY AS k (n, o) "
        "JOIN pg_attribute ON attrelid = conrelid AND attnum = n ORDER BY o) "
        "FROM pg_constraint WHERE conrelid = 't'::regclass AND contype IN ('p', 'u', 'f')"
    )
    try:
        with conn.transaction(force_rollback=True):
            conn.execute(text)
            names = [row[0] for row in conn.execute(columns).fetchall()]
            held = sorted((kinds[kind], tuple(on)) for kind, on in conn.execute(keys).fetchall())
    except psycopg.Error:
        return None
    return names, held


def _findings(dialect: str, engine: Callable[[str], Held | None]) -> tuple[list[str], set[str]]:
    """Each text the engine takes that the reader reads otherwise or lists, and the words the
    engine took in a check and in a key."""
    found, taken = [], set()
    for word in _words(dialect):
        held = [engine(form.format(w=word)) for form in FORMS]
        if held[0] is not None and held[2] is not None:
            taken.add(word)
        for form, want in zip(FORMS, held, strict=True):
            text = form.format(w=word)
            if want is not None and _read(text, dialect) != (want, [], []):
                found.append(f"{text!r}: {_read(text, dialect)}, the engine holds {want}")
    return found, taken


def test_duckdb_holds_each_column_and_key_as_the_reader_gives_it() -> None:
    found, taken = _findings("duckdb", _duckdb)
    assert found == []
    wanted = {"alter", "between", "drop", "force", "grant", "insert", "install", "regexp"}
    assert wanted | {"revoke", "rollback", "xor", "current_date", "map"} <= taken


@needs_pg
def test_postgresql_holds_each_column_and_key_as_the_reader_gives_it() -> None:
    import psycopg

    assert PG_DSN is not None
    name = f"fact_words_{uuid.uuid4().hex}"
    with psycopg.connect(PG_DSN, autocommit=True) as server:
        server.execute(f"CREATE DATABASE {name}")  # type: ignore[call-overload]
        try:
            with psycopg.connect(PG_DSN, dbname=name, autocommit=True) as conn:
                found, taken = _findings("postgres", lambda text: _postgres(conn, text))
        finally:
            server.execute(f"DROP DATABASE {name}")  # type: ignore[call-overload]
    assert found == []
    wanted = {"alter", "between", "drop", "glob", "insert", "qualify", "regexp", "revoke"}
    assert wanted | {"rlike", "rollback", "uncache", "xor", "partitioned_by"} <= taken


# a check sqlglot reads with no word as a name (``ESCAPE`` and a column), a column in quotes
# that its check names without them, and the key of a partitioned table of PostgreSQL
UNREAD = "CREATE TABLE t (e TEXT, x TEXT, {w} INT CHECK ({w} > 0 AND x LIKE 'a' ESCAPE e), n INT);"
QUOTED = [
    'CREATE TABLE t ("{w}" INT CHECK ({w} > 0), n INT);',
    'CREATE TABLE t (n INT, "{w}" INT, CHECK (n > {w} OR {w} IS NULL));',
]
PARTITIONED = [
    "CREATE TABLE t ({w} INT, n INT) PARTITION BY RANGE ({w});",
    "CREATE TABLE t ({w} INT, n INT) PARTITION BY LIST ({w});",
    "CREATE TABLE t (n INT, {w} INT) PARTITION BY HASH (n, {w});",
    "CREATE TABLE t ({w} INT, n INT) PARTITION BY RANGE (({w} + 1), n);",
]


def _more_findings(
    dialect: str, engine: Callable[[str], Held | None]
) -> tuple[list[str], set[str]]:
    """Each text the engine takes that the reader reads otherwise, and the words it took in
    every text. A
    table with a check that does not read holds every column and names the one cut, as it does
    for the plain name ``xa``; the other texts lose nothing and list nothing."""
    found: list[str] = []
    taken = set(_words(dialect))
    plain = _read(UNREAD.format(w="xa"), dialect)
    assert plain == ((["e", "x", "xa", "n"], []), ["t", "t.xa"], [])
    forms = [*QUOTED, *(PARTITIONED if dialect == "postgres" else [])]
    for word in _words(dialect):
        for form in (UNREAD, *forms):
            text = form.format(w=word)
            want = engine(text)
            said = ["t", f"t.{word}"] if form == UNREAD else []
            if want is None:
                taken.discard(word)
            elif _read(text, dialect) != (want, said, []):
                found.append(f"{text!r}: {_read(text, dialect)}, the engine holds {want}")
    return found, taken


def test_duckdb_a_column_is_held_or_named_when_its_check_does_not_read() -> None:
    found, taken = _more_findings("duckdb", _duckdb)
    assert found == []
    assert {"alter", "between", "drop", "insert", "revoke", "xor", "current_date"} <= taken


@needs_pg
def test_postgresql_a_column_is_held_or_named_when_its_check_does_not_read() -> None:
    import psycopg

    assert PG_DSN is not None
    name = f"fact_words_{uuid.uuid4().hex}"
    with psycopg.connect(PG_DSN, autocommit=True) as server:
        server.execute(f"CREATE DATABASE {name}")  # type: ignore[call-overload]
        try:
            with psycopg.connect(PG_DSN, dbname=name, autocommit=True) as conn:
                found, taken = _more_findings("postgres", lambda text: _postgres(conn, text))
        finally:
            server.execute(f"DROP DATABASE {name}")  # type: ignore[call-overload]
    assert found == []
    assert {"alter", "between", "drop", "insert", "revoke", "xor", "qualify"} <= taken


def test_an_item_that_is_no_column_is_not_made_one_by_its_first_word() -> None:
    """An item sqlglot reads as a column when it is cut is one only when its first word can
    name it: not a value (PostgreSQL refuses ``current_user`` as a name), and not the first
    word of an item of the table in another engine, before a type sqlglot does not know."""
    text = "CREATE TABLE t (n INT FOO BAR, current_user mytype FOO BAR);"
    assert _read(text, "postgres") == ((["n"], []), ["t", "t.n"], [])
    text = "CREATE TABLE t (n INT FOO BAR, INDEX ix HASH (n) WITH (BUCKET_COUNT = 8));"
    assert _read(text, "postgres") == ((["n"], []), ["t", "t.n"], [])
    text = "CREATE TABLE t (n INT FOO BAR, index INT CHECK (index > 0 AND 'a' LIKE 'a' ESCAPE n));"
    assert _read(text, "postgres") == ((["n", "index"], []), ["t", "t.index", "t.n"], [])


# items of ``CREATE TABLE t (id INT NOT NULL, c TEXT, ...)`` that are the index of another
# engine, and columns named by the same words, which PostgreSQL and DuckDB take
INDEXES = [
    *("INDEX date (id)", "KEY text (id)", "INDEX int (id, c DESC)", "index time (ID ASC)"),
    *("FULLTEXT varchar (c)", "SPATIAL bool (c)", "KEY uuid (id, c)", "KEY numeric (id)"),
    *("INDEX time HASH (id)", "INDEX date HASH (id) WITH (BUCKET_COUNT = 8)"),
    *("INDEX ix HASH (id)", "KEY int BTREE (c, id)"),
]
# the same under a name sqlglot does not know: an index, or a column of a type of an extension
# and, with more than names of columns in the list, after a type that takes no word too; an
# item whose second word is KEY before a list
UNSURE = [
    *("INDEX ix (id)", "KEY k (id)", "FULLTEXT f (c)", "SPATIAL s (c)", "key k (id, c)"),
    *("KEY k (c(10))", "KEY k ((id + 1))", "INDEX ix (missing)", "FULLTEXT f (c, 3)"),
    *("KEY text (c(10))", "INDEX date (missing)", "KEY int ((id + 1), c)"),
    *("SHARD KEY (id)", "SORT KEY (id, c)", "sort key (c(10))"),
]
# columns named by such a word whose type holds numbers alone: nothing to say
NUMBERS = ["key vector(3)", "index mytype(10, 2)", "KEY k (10)", "shard key"]
# tables DuckDB takes, with a column named by such a word whose type holds words in its
# parentheses, and columns named like those words
WORDS_IN_A_TYPE = [
    "CREATE TABLE t (date DATE, text VARCHAR, key MAP(date, text));",
    "CREATE TABLE t (varchar VARCHAR, integer INTEGER, index MAP(VARCHAR, INTEGER) NOT NULL);",
    "CREATE TABLE t (date DATE, key MAP(date, date)[]);",
    "CREATE TABLE t (active BOOLEAN, closed BOOLEAN, key ENUM('active', 'closed'));",
    "CREATE TABLE t (active INT, closed INT, index ENUM('active', 'closed') NOT NULL);",
    "CREATE TABLE t (a INT, b INT, key STRUCT(a INT, b INT), index UNION(a INT, b INT));",
    "CREATE TABLE t (int INT, fulltext MAP(INT, INT), spatial MAP(int, int));",
    "CREATE TABLE t (a INT, key ROW(a INT), index DECIMAL(4, 2));",
]
# the same with the types of PostGIS, which PostgreSQL takes when the extension is there
GEOMETRIES = [
    ("CREATE TABLE t (point geometry(Point, 4326), key geometry(Point));", ["point", "key"]),
    (
        "CREATE TABLE t (id int, point int, index geography(point) NOT NULL);",
        ["id", "point", "index"],
    ),
    ("CREATE TABLE t (linestring text, key geometry (LineString));", ["linestring", "key"]),
]
COLUMNS = [
    *("{w} date", "{w} int", "{w} numeric(10, 2)", "{w} varchar(20) NOT NULL", "{w} time (3)"),
    *("{w} INT CHECK (id > 0)", "{w} INT CHECK ({w} > id)", "{w} BOOLEAN CHECK ({w})"),
    *("{w} INT REFERENCES o (id)", "{w} INT DEFAULT (1)", "{w} INT[]", "{w} bit varying (3)"),
    *('{w} TEXT COLLATE "C"', "{w} STRUCT(id INT, c TEXT)", "{w} DECIMAL(4) CHECK (id > 0)"),
]
ITEMS = "CREATE TABLE o (id INT PRIMARY KEY);\nCREATE TABLE t (id INT NOT NULL, c TEXT, {item});"


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
@pytest.mark.parametrize("item", INDEXES)
def test_the_index_of_another_engine_is_no_column(dialect: str, item: str) -> None:
    """Neither engine takes the text. Whatever the name of the index is, a type or not, the
    table holds its own columns and is listed."""
    text = ITEMS.format(item=item)
    assert _duckdb(text) is None
    held, in_part, not_read = _read(text, dialect)
    assert held is not None
    assert (held[0], in_part, not_read) == (["id", "c"], ["t"], [])


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
@pytest.mark.parametrize("item", UNSURE)
def test_an_item_that_may_be_an_index_is_held_and_its_table_is_listed(
    dialect: str, item: str
) -> None:
    """Under a name sqlglot does not know the item reads as a column of that type, and a type
    of an extension can take words in its parentheses. The column is held, and the table is
    listed so that the reading is not silent."""
    text = ITEMS.format(item=item)
    assert _duckdb(text) is None
    held, in_part, not_read = _read(text, dialect)
    assert held is not None
    name = words.held(item.split()[0], dialect)  # PostgreSQL holds it in lower case (D-048)
    assert (held[0], in_part, not_read) == (["id", "c", name], ["t"], [])


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
@pytest.mark.parametrize("item", NUMBERS)
def test_a_type_sqlglot_does_not_know_with_numbers_alone_is_a_column_and_not_listed(
    dialect: str, item: str
) -> None:
    """The type of an extension with a length (``vector(3)``): no index lists numbers."""
    held, in_part, not_read = _read(ITEMS.format(item=item), dialect)
    assert held is not None
    name = words.held(item.split()[0], dialect)
    assert (held[0], in_part, not_read) == (["id", "c", name], [], [])


@pytest.mark.parametrize("text", WORDS_IN_A_TYPE)
def test_duckdb_a_type_with_words_in_its_parentheses_makes_a_column(text: str) -> None:
    want = _duckdb(text)
    assert want is not None
    assert _read(text, "duckdb") == (want, [], [])


@pytest.mark.parametrize(("text", "columns"), GEOMETRIES)
def test_postgresql_a_type_of_postgis_makes_a_column(text: str, columns: list[str]) -> None:
    """No engine is asked here: the suite has no PostGIS. PostgreSQL 16 with PostGIS 3 takes
    each text and holds these columns."""
    assert _read(text, "postgres") == ((columns, []), [], [])


def _column_findings(dialect: str, engine: Callable[[str], Held | None]) -> tuple[list[str], int]:
    found, taken = [], 0
    # PostgreSQL holds a name without quotes in lower case and the reader as it is written
    heads = ("index", "key", "fulltext", "spatial", *(("INDEX", "Key") * (dialect == "duckdb")))
    for head in heads:
        for form in COLUMNS:
            text = ITEMS.format(item=form.format(w=head))
            want = engine(text)
            taken += want is not None
            if want is not None and _read(text, dialect) != (want, [], []):
                found.append(f"{text!r}: {_read(text, dialect)}, the engine holds {want}")
    return found, taken


def test_duckdb_a_column_named_index_or_key_stays_a_column() -> None:
    found, taken = _column_findings("duckdb", _duckdb)
    assert (found, taken >= 6 * 12) == ([], True)


@needs_pg
def test_postgresql_a_column_named_index_or_key_stays_a_column() -> None:
    import psycopg

    assert PG_DSN is not None
    name = f"fact_words_{uuid.uuid4().hex}"
    with psycopg.connect(PG_DSN, autocommit=True) as server:
        server.execute(f"CREATE DATABASE {name}")  # type: ignore[call-overload]
        try:
            with psycopg.connect(PG_DSN, dbname=name, autocommit=True) as conn:
                found, taken = _column_findings("postgres", lambda text: _postgres(conn, text))
        finally:
            server.execute(f"DROP DATABASE {name}")  # type: ignore[call-overload]
    assert (found, taken >= 4 * 12) == ([], True)


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_the_word_column_begins_no_column(dialect: str) -> None:
    """Both engines refuse ``column`` as a name: the item is left out and the table listed."""
    text = "CREATE TABLE t (id INT NOT NULL, c TEXT, COLUMN c2 INT);"
    assert _duckdb(text) is None
    assert _read(text, dialect) == ((["id", "c"], []), ["t"], [])


@pytest.mark.parametrize("dialect", ["snowflake", "postgres", "duckdb", "mysql"])
def test_a_name_of_a_view_that_reads_as_a_value_before_a_comment_gives_no_empty_name(
    dialect: str,
) -> None:
    text = "CREATE VIEW v (a COMMENT 'x', current_date COMMENT 'y', n) AS SELECT k, j, i FROM p;"
    in_part: list[str] = []
    try:
        objects, _ = read_ddl(text, dialect, True, in_part=in_part)
    except AdapterError:
        return  # the dialect does not read a comment in the list
    fields = [f["name"] for o in objects for f in o["fields"]]
    assert "" not in fields
    assert not [entry for entry in in_part if entry.endswith(".")]
    if dialect == "snowflake":
        assert (fields, in_part) == (["a", "n"], ["v"])


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_a_column_in_quotes_is_named_by_the_word_as_the_engine_reads_it(dialect: str) -> None:
    """PostgreSQL reads a word without quotes in lower case, so it does not name ``"ALTER"``;
    DuckDB reads it in any case."""
    text = 'CREATE TABLE t ("ALTER" INT CHECK (alter > 0), n INT);'
    held = _duckdb(text) if dialect == "duckdb" else None
    listed = [] if dialect == "duckdb" else ["t", "t.ALTER"]
    assert _read(text, dialect) == ((["ALTER", "n"], []), listed, [])
    assert held in (None, (["ALTER", "n"], []))


def test_postgresql_a_word_after_the_column_list_is_a_name_only_in_the_key_of_partitions() -> None:
    """``PARTITION BY RANGE (alter)`` names the column. Another list after the columns is read
    as sqlglot reads it, and the table is listed when it does not."""
    text = "CREATE TABLE t (alter INT, n INT) WITH (alter);"
    assert _read(text, "postgres") == ((["alter", "n"], []), ["t"], [])
    tokens = git.sqlglot.tokenize(text.replace("WITH", "PARTITION BY RANGE"), read="postgres")
    assert [tokens[k].text for k in git._keywords_as_names(tokens, "postgres")] == ["alter"]
    assert git._keywords_as_names(git.sqlglot.tokenize(text, read="postgres"), "postgres") == set()


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_the_word_as_an_operator_stays_one(dialect: str) -> None:
    """Beside a column named ``between`` the word between two values is the operator."""
    text = (
        "CREATE TABLE t (between INT, n INT, name INT, PRIMARY KEY (between),"
        " CHECK (n BETWEEN 1 AND 2 AND between BETWEEN n AND between"
        " AND name BETWEEN 1 AND between AND (n) BETWEEN 1 AND 2));"
    )
    want = (["between", "n", "name"], [("primary_key", ("between",))])
    assert _read(text, dialect) == (want, [], [])
    assert _duckdb(text) == want


def test_the_case_the_file_writes_is_kept() -> None:
    text = "CREATE TABLE t (Alter INT CHECK (ALTER > 0), DROP INT, UNIQUE (DROP, Alter));"
    assert _read(text, "duckdb") == ((["Alter", "DROP"], [("unique", ("DROP", "Alter"))]), [], [])


def test_postgres_holds_the_word_in_lower_case() -> None:
    """D-048: a name without quotes is read as PostgreSQL holds it, also one that is a word."""
    text = "CREATE TABLE t (Alter INT CHECK (ALTER > 0), DROP INT, UNIQUE (DROP, Alter));"
    assert _read(text, "postgres") == ((["alter", "drop"], [("unique", ("drop", "alter"))]), [], [])


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_a_table_read_by_its_items_keeps_the_column_and_the_key(dialect: str) -> None:
    """Another item does not read, so each item is read alone: the key list holds the name."""
    text = "CREATE TABLE t (alter INT CHECK (alter > 0), n INT FOO BAR, PRIMARY KEY (alter));"
    held, in_part, not_read = _read(text, dialect)
    assert held == (["alter", "n"], [("primary_key", ("alter",))])
    assert (in_part, not_read) == (["t", "t.n"], [])


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_a_statement_that_reads_neither_way_keeps_its_first_reason(dialect: str) -> None:
    for text in ("CREATE TABLE t (alter INT, PRIMARY KEY (alter)", "ALTER TABLE t ADD KEY (drop"):
        with pytest.raises(git.ParseError) as first:
            git.sqlglot.parse(text, read=dialect)
        with pytest.raises(git.ParseError) as raised:
            git._parse(text, dialect)
        assert str(raised.value) == str(first.value)
    with pytest.raises(AdapterError, match=r"^1:"):
        read_ddl("CREATE TABLE t (alter INT, PRIMARY KEY (alter)", dialect, True)


def test_a_statement_sqlglot_reads_is_parsed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The words are looked for only after sqlglot refused the statement as it is written."""
    looked = [0]
    words = git._keywords_as_names

    def counted(*args: Any) -> Any:
        looked[0] += 1
        return words(*args)

    monkeypatch.setattr(git, "_keywords_as_names", counted)
    read_ddl(
        "CREATE TABLE t (name INT CHECK (name > 0), n INT, PRIMARY KEY (name));", "postgres", True
    )
    assert looked[0] == 0
    read_ddl(
        "CREATE TABLE t (drop INT CHECK (drop > 0), n INT, PRIMARY KEY (drop));", "postgres", True
    )
    assert looked[0] == 1


@pytest.mark.parametrize("dialect", ["redshift", "tsql", "snowflake", "bigquery"])
def test_other_dialects_read_as_before(dialect: str) -> None:
    """No engine of these was asked which words it takes as a name: the table is listed."""
    held, in_part, _ = _read(
        "CREATE TABLE t (alter INT NOT NULL, n INT, PRIMARY KEY (alter));", dialect
    )
    assert held == (["alter", "n"], [])
    assert in_part == ["t"]


# --- DuckDB: a key that ALTER TABLE adds on a word sqlglot reads as a value or a type ------


def test_duckdb_a_key_from_alter_table_names_every_such_column() -> None:
    text = (
        "CREATE TABLE o (map INT, localtime INT, PRIMARY KEY (map, localtime));\n"
        "CREATE TABLE t (map INT NOT NULL, current_date INT NOT NULL, session_user INT, n INT);\n"
        "ALTER TABLE t ADD PRIMARY KEY (map, current_date);\n"
        "ALTER TABLE t ADD CONSTRAINT f FOREIGN KEY (map, session_user)"
        " REFERENCES o (map, localtime);\n"
    )
    in_part: list[str] = []
    not_read: list[int] = []
    objects, _ = read_ddl(text, "duckdb", True, not_read=not_read, in_part=in_part)
    held = [
        (k["constraint_type"], k["fields"], (k.get("references") or {}).get("fields"))
        for k in objects[1]["constraints"]
    ]
    assert sorted(held, reverse=True) == [
        ("primary_key", ["map", "current_date"], None),
        ("foreign_key", ["map", "session_user"], ["map", "localtime"]),
    ]
    assert (in_part, not_read) == ([], [])


def test_duckdb_the_word_as_a_value_in_an_alter_table_stays_one() -> None:
    text = (
        "CREATE TABLE t (d DATE, n INT);\n"
        "ALTER TABLE t ALTER COLUMN d SET DEFAULT current_date;\n"
        "ALTER TABLE t ADD CONSTRAINT u UNIQUE (n);\n"
    )
    held, in_part, not_read = _read(text, "duckdb")
    assert held == (["d", "n"], [("unique", ("n",))])
    assert (in_part, not_read) == ([], [])
    assert _duckdb(text) == held


TABLE = "CREATE TABLE p (current_date INT, map INT, localtime INT, k INT);\n"
# a view, the columns DuckDB gives it, and the columns the reader holds (None: no object)
VIEWS: list[tuple[str, list[str], list[str] | None]] = [
    ("CREATE VIEW t AS SELECT current_date, k FROM p;", ["current_date", "k"], ["k"]),
    ("CREATE VIEW t AS SELECT localtime, k AS n FROM p;", ["localtime", "n"], ["n"]),
    ("CREATE VIEW t AS SELECT map, k FROM p;", ["map", "k"], None),
    (
        "CREATE VIEW t AS SELECT current_date, map, k AS n FROM p;",
        ["current_date", "map", "n"],
        None,
    ),
]


@pytest.mark.parametrize(("view", "made", "held"), VIEWS)
def test_duckdb_a_view_that_names_such_a_column_is_listed_and_reads_when_quoted(
    view: str, made: list[str], held: list[str] | None
) -> None:
    """In a query the word is also the value (``SELECT current_date`` is the day), so the view
    is listed, never guessed: without the column, or as a statement not read."""
    with duckdb.connect() as conn:
        conn.execute(TABLE + view)
        assert [row[0] for row in conn.execute("DESCRIBE t").fetchall()] == made
    got, in_part, not_read = _read(TABLE + view, "duckdb")
    if held is None:
        assert (got, in_part, not_read) == (None, [], [2])
    else:
        assert (got, in_part, not_read) == ((held, []), ["t"], [])
    quoted = view
    for name in ("current_date", "localtime", "map"):
        quoted = quoted.replace(name, f'"{name}"')
    assert _read(TABLE + quoted, "duckdb") == ((made, []), [], [])


NAMES = [w for w in WORDS if w.startswith(("current_", "local", "session_")) or w == "map"]
# the list of names of a view with the word first, last and in the middle, and its query
LISTS = [("{w}, n", "k, j"), ("n, {w}", "k, j"), ("a, {w}, n", "k, j, k + j")]


@pytest.mark.parametrize("word", NAMES)
@pytest.mark.parametrize(("names", "query"), LISTS)
def test_duckdb_a_list_of_names_of_a_view_holds_such_a_word_as_a_name(
    word: str, names: str, query: str
) -> None:
    """The list of names holds nothing but names, so the word is one: the view has the columns
    DuckDB gives it, each at its place, and none the query alone names."""
    text = f"CREATE TABLE p (k INT, j INT);\nCREATE VIEW t ({names.format(w=word)}) AS "
    text += f"SELECT {query} FROM p;"
    with duckdb.connect() as conn:
        conn.execute(text)
        made = [row[0] for row in conn.execute("DESCRIBE t").fetchall()]
    assert made == names.format(w=word).split(", ")
    assert _read(text, "duckdb") == ((made, []), [], [])


@pytest.mark.parametrize("head", ["CREATE OR REPLACE VIEW s.t", "CREATE VIEW IF NOT EXISTS t"])
def test_duckdb_the_list_of_names_is_found_after_any_head_of_a_view(head: str) -> None:
    text = f"{head} (localtime, map, n) AS SELECT 1, 2, current_date;"
    assert _read(text, "duckdb") == ((["localtime", "map", "n"], []), [], [])


def test_duckdb_the_word_is_a_value_in_the_query_after_a_list_of_names() -> None:
    """Only the list of names is read so: in the query ``current_date`` is the day."""
    text = "CREATE VIEW t (current_date, n) AS SELECT current_date, (current_date) FROM p;"
    objects, _ = read_ddl(TABLE + text, "duckdb", True)
    assert [f["name"] for f in objects[1]["fields"]] == ["current_date", "n"]
    tokens = git.sqlglot.tokenize(text, read="duckdb")
    assert [tokens[k].start for k in git._words_as_names(tokens, "duckdb")] == [15]


@pytest.mark.parametrize("dialect", ["postgres", "snowflake", "sqlite"])
def test_a_name_of_a_list_that_reads_as_a_value_keeps_its_place(dialect: str) -> None:
    """Where the word is not known to be a name, the view holds only the columns whose name is
    certain: the names after the word do not move, and the query names no column of the list."""
    text = "CREATE VIEW v (a, current_date, n) AS SELECT k, j, m FROM p;"
    in_part: list[str] = []
    objects, _ = read_ddl(text, dialect, True, in_part=in_part)
    assert ([f["name"] for f in objects[0]["fields"]], in_part) == (["a", "n"], ["v"])
    in_part = []
    text = "CREATE VIEW v (a, current_date) AS SELECT k, j, m FROM p;"
    objects, _ = read_ddl(text, dialect, True, in_part=in_part)
    want = ["a"] if dialect == "sqlite" else ["a", "m"]
    assert ([f["name"] for f in objects[0]["fields"]], in_part) == (want, ["v"])


def test_duckdb_such_a_column_written_after_its_table_reads_in_a_view() -> None:
    view = "CREATE VIEW t AS SELECT p.current_date, p.map, p.localtime FROM p;"
    assert _read(TABLE + view, "duckdb") == ((["current_date", "map", "localtime"], []), [], [])


def test_duckdb_a_table_made_by_a_query_gives_no_object_as_before() -> None:
    text = TABLE + "CREATE TABLE t AS SELECT current_date, map, k AS n FROM p;"
    assert _read(text, "duckdb") == (None, [], [2])
