"""Keys declared after the table join it, from any file of the snapshot; a statement that
changes a table in a way the snapshot cannot hold is named; one name gives one object; a pin
carries the line of its own CREATE word."""

import logging
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.adapters.base import AdapterError
from factmodel.adapters.git import NOT_READ, GitAdapter, read_ddl
from factmodel.cli import app
from tests.adapters.helpers import source
from tests.model.helpers import dump

TABLES = (
    "CREATE TABLE customers (id INT NOT NULL, name VARCHAR(50));\n"
    "CREATE TABLE orders (id INT, customer_id INT, code VARCHAR(9));\n"
)


def _keys(obj: dict[str, Any]) -> list[tuple[str, str, list[str], Any]]:
    return [
        (
            c["constraint_type"],
            c["name"],
            c["fields"],
            (c["references"]["object"], c["references"]["fields"]) if "references" in c else None,
        )
        for c in obj.get("constraints") or []
    ]


def _read(ddl: str, dialect: str = "postgres") -> tuple[dict[str, dict[str, Any]], list[int]]:
    not_read: list[int] = []
    objects, _ = read_ddl(ddl, dialect, True, not_read)
    return {o["name"]: o for o in objects}, not_read


def test_keys_added_after_the_table_join_its_constraints() -> None:
    objects, not_read = _read(
        TABLES
        + "ALTER TABLE ONLY public.orders ADD CONSTRAINT orders_pkey PRIMARY KEY (id);\n"
        + "ALTER TABLE ONLY public.orders ADD CONSTRAINT o_fk FOREIGN KEY (customer_id) "
        "REFERENCES public.customers(id) ON DELETE CASCADE;\n"
        + "ALTER TABLE orders ADD CONSTRAINT o_uq UNIQUE (code), ADD PRIMARY KEY (id);\n"
    )
    assert _keys(objects["orders"]) == [
        ("foreign_key", "o_fk", ["customer_id"], ("customers", ["id"])),
        ("primary_key", "orders_pkey", ["id"], None),
        ("unique", "o_uq", ["code"], None),
    ]
    # a primary key column is not nullable
    assert [f["nullable"] for f in objects["orders"]["fields"]] == [False, True, True]
    assert not_read == []


def test_a_key_added_with_no_name_is_named_for_its_type_table_and_columns() -> None:
    objects, _ = _read(TABLES + "ALTER TABLE orders ADD PRIMARY KEY (id);\n")
    assert _keys(objects["orders"]) == [("primary_key", "primary_key_orders_id", ["id"], None)]


def test_a_key_before_its_table_and_a_key_held_already() -> None:
    objects, _ = _read(
        "ALTER TABLE t ADD CONSTRAINT t_pk PRIMARY KEY (id);\nCREATE TABLE t (id INT);"
    )
    assert _keys(objects["t"]) == [("primary_key", "t_pk", ["id"], None)]
    assert objects["t"]["fields"][0]["nullable"] is False
    objects, _ = _read(
        "CREATE TABLE t (id INT PRIMARY KEY);\nALTER TABLE t ADD CONSTRAINT t_pk PRIMARY KEY (id);"
    )
    assert _keys(objects["t"]) == [("primary_key", "primary_key_t_id", ["id"], None)]


def test_an_ssms_foreign_key_with_check() -> None:
    ddl = (
        "CREATE TABLE [dbo].[Customers]([Id] [int] NOT NULL)\nGO\n"
        "CREATE TABLE [dbo].[Orders]([Id] [int] NOT NULL, [CustomerId] [int] NULL)\nGO\n"
        "ALTER TABLE [dbo].[Orders]  WITH CHECK ADD  CONSTRAINT [FK_Orders_Customers] "
        "FOREIGN KEY([CustomerId])\nREFERENCES [dbo].[Customers] ([Id])\nGO\n"
        "ALTER TABLE [dbo].[Orders] CHECK CONSTRAINT [FK_Orders_Customers]\nGO\n"
    )
    objects, not_read = _read(ddl, "tsql")
    assert _keys(objects["Orders"]) == [
        ("foreign_key", "FK_Orders_Customers", ["CustomerId"], ("Customers", ["Id"]))
    ]
    assert not_read == []


NAMED = {
    "add column": "ALTER TABLE orders ADD COLUMN note text;",
    "drop column": "ALTER TABLE orders DROP COLUMN code;",
    "rename column": "ALTER TABLE orders RENAME COLUMN code TO code2;",
    "rename table": "ALTER TABLE orders RENAME TO orders2;",
    "retype a column": "ALTER TABLE orders ALTER COLUMN code TYPE text;",
    "set not null": "ALTER TABLE orders ALTER COLUMN code SET NOT NULL;",
    "drop not null": "ALTER TABLE orders ALTER COLUMN code DROP NOT NULL;",
    "a key for a table no statement creates": "ALTER TABLE gone ADD PRIMARY KEY (id);",
}


@pytest.mark.parametrize("statement", NAMED.values(), ids=NAMED.keys())
def test_a_change_the_snapshot_cannot_hold_is_named(statement: str) -> None:
    objects, not_read = _read(TABLES + "\n" + statement)
    assert not_read == [4]
    assert [f["name"] for f in objects["orders"]["fields"]] == ["id", "customer_id", "code"]


def test_a_column_sqlglot_reads_as_a_command_is_named() -> None:
    ddl = (
        "CREATE TABLE dbo.c (Id INT)\nGO\nCREATE TABLE dbo.o (Id INT, CId INT)\nGO\n"
        "ALTER TABLE dbo.o ADD Note NVARCHAR(50) NULL\nGO\n"
    )
    objects, not_read = _read(ddl, "tsql")
    assert not_read == [5]
    assert _keys(objects["o"]) == []


def test_a_key_added_with_nocheck_is_held_and_not_enforced() -> None:
    ddl = (
        "CREATE TABLE dbo.c (Id INT)\nGO\nCREATE TABLE dbo.o (Id INT, CId INT)\nGO\n"
        "ALTER TABLE [dbo].[o]  WITH NOCHECK ADD  CONSTRAINT [FK] FOREIGN KEY([CId])\n"
        "REFERENCES [dbo].[c] ([Id])\nGO\n"
    )
    objects, not_read = _read(ddl, "tsql")
    assert not_read == []
    (key,) = objects["o"]["constraints"]
    assert (key["name"], key["fields"], key["enforced"]) == ("FK", ["CId"], False)


NOT_NAMED = {
    "owner": "ALTER TABLE public.orders OWNER TO app;",
    "default": "ALTER TABLE ONLY public.orders ALTER COLUMN id SET DEFAULT "
    "nextval('public.orders_id_seq'::regclass);",
    "check constraint": "ALTER TABLE orders ADD CONSTRAINT o_ck CHECK (id > 0);",
    "row level security": "ALTER TABLE orders ENABLE ROW LEVEL SECURITY;",
    "partition": "ALTER TABLE ONLY orders ATTACH PARTITION orders_2026 FOR VALUES FROM "
    "('2026-01-01') TO ('2027-01-01');",
    "replica identity": "ALTER TABLE ONLY orders REPLICA IDENTITY FULL;",
    "sequence": "ALTER SEQUENCE public.orders_id_seq OWNED BY public.orders.id;",
    "plain index": "CREATE INDEX o_code ON public.orders USING btree (code);",
    # a check, which the snapshot does not hold
    "drop constraint": "ALTER TABLE orders DROP CONSTRAINT o_ck;",
}


@pytest.mark.parametrize("statement", NOT_NAMED.values(), ids=NOT_NAMED.keys())
def test_an_alter_with_nothing_to_hold_is_not_named(statement: str) -> None:
    objects, not_read = _read(TABLES + statement)
    assert not_read == []
    assert _keys(objects["orders"]) == []


@pytest.mark.parametrize(
    "statement",
    [
        "ALTER TABLE [dbo].[o] CHECK CONSTRAINT [FK]",
        "ALTER TABLE [dbo].[o] NOCHECK CONSTRAINT [FK]",
        "ALTER TABLE [dbo].[o] ADD  CONSTRAINT [DF_o_Qty]  DEFAULT ((0)) FOR [Qty]",
        "ALTER TABLE [dbo].[o] SET (LOCK_ESCALATION = TABLE)",
        # a key word and no ADD; a key word inside a string
        "ALTER TABLE [dbo].[o] NOCHECK CONSTRAINT [UNIQUE]",
        "ALTER TABLE [dbo].[o] ADD  CONSTRAINT [DF]  DEFAULT ('UNIQUE') FOR [Qty]",
    ],
)
def test_a_tsql_alter_with_nothing_to_hold_is_not_named(statement: str) -> None:
    _, not_read = _read(f"CREATE TABLE dbo.o (Id INT, Qty INT)\nGO\n{statement}\nGO\n", "tsql")
    assert not_read == []


@pytest.mark.parametrize(
    ("ddl", "line"),
    [
        ("CREATE TABLE orders_archive (id INT);\n\nCREATE TABLE orders (id INT);", 3),
        (
            "-- CREATE TABLE orders (a INT)\n/* CREATE TABLE orders (b INT) */\n\n"
            "CREATE TABLE orders (id INT);",
            4,
        ),
        (
            "CREATE TABLE notes (t TEXT DEFAULT 'create table orders (');\n\n"
            "CREATE TABLE orders (id INT);",
            3,
        ),
    ],
    ids=["a name that begins another", "a commented statement", "a name inside a string"],
)
def test_an_object_carries_the_line_of_its_own_create_word(ddl: str, line: int) -> None:
    lines: dict[str, int] = {}
    read_ddl(ddl, "postgres", True, None, None, lines)
    assert lines["orders"] == line


def test_a_line_of_the_view_of_one_name_as_a_table_stops() -> None:
    with pytest.raises(AdapterError) as raised:
        read_ddl(
            "CREATE TABLE a.x (id INT);\n\nCREATE VIEW b.x AS SELECT 1 AS id;", "postgres", True
        )
    assert str(raised.value) == (
        "3: a second statement creates an object named 'x' (b.x; the first, a.x, is at line 1); "
        "a source reads one schema, so keep one of them"
    )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


def _repo(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True)
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text, encoding="utf-8")
    _git(path, "init", "-q")
    _git(path, "add", ".")
    _git(path, "commit", "-q", "-m", "schema")
    return path


def _source(repo: Path, engine: str = "postgres") -> Any:
    return source(
        id="ddl",
        source_kind="git",
        access_mode="agent_read",
        adapter="git",
        engine=engine,
        dialect="tsql" if engine == "sqlserver" else None,
        location=str(repo),
        include=["**/*.sql"],
    )


def _snapshot(tmp_path: Path, files: dict[str, str]) -> Any:
    repo = _repo(tmp_path / "schema", files)
    return GitAdapter().snapshot(_source(repo), repo)


@pytest.mark.parametrize(
    "files",
    [
        {"a_tables.sql": TABLES, "b_keys.sql": "ALTER TABLE orders ADD PRIMARY KEY (id);\n"},
        {"b_tables.sql": TABLES, "a_keys.sql": "ALTER TABLE orders ADD PRIMARY KEY (id);\n"},
    ],
    ids=["keys after", "keys before"],
)
def test_a_key_from_another_file_joins_the_table(tmp_path: Path, files: dict[str, str]) -> None:
    snap = _snapshot(tmp_path, files)
    orders = next(o for o in snap.objects if o.name == "orders")
    assert [(c.constraint_type, c.fields) for c in orders.constraints or []] == [
        ("primary_key", ["id"])
    ]
    assert [f.nullable for f in orders.fields] == [False, True, True]
    assert NOT_READ not in (snap.extensions or {})


def test_named_lines_come_in_the_order_of_their_numbers(tmp_path: Path) -> None:
    columns = "ALTER TABLE orders ADD COLUMN a text;\nALTER TABLE orders ADD COLUMN b text;\n"
    snap = _snapshot(tmp_path, {"a.sql": TABLES + "\n" * 6 + columns})
    assert (snap.extensions or {})[NOT_READ] == ["a.sql:9", "a.sql:10"]


def test_a_key_for_a_table_no_file_holds_is_named_in_its_place(tmp_path: Path) -> None:
    files = {
        "a.sql": TABLES + "ALTER TABLE orders ADD COLUMN note text;\n",
        "b.sql": "\nALTER TABLE gone ADD PRIMARY KEY (id);\n",
    }
    snap = _snapshot(tmp_path, files)
    assert (snap.extensions or {})[NOT_READ] == ["a.sql:3", "b.sql:2"]


def test_two_files_that_create_one_name_stop_with_one_line(tmp_path: Path) -> None:
    files = {
        "dbo/a.sql": "CREATE TABLE dbo.a (id INT);\n",
        "sales/a.sql": "\nCREATE TABLE sales.a (id INT);\n",
    }
    with pytest.raises(AdapterError) as raised:
        _snapshot(tmp_path, files)
    assert str(raised.value) == (
        "sales/a.sql:2: a second statement creates an object named 'a' (the first is at "
        "dbo/a.sql:1); a source reads one schema, so narrow include to the files of one"
    )


def test_a_pin_carries_the_line_of_the_create_word(tmp_path: Path) -> None:
    files = {
        "a.sql": "-- CREATE TABLE orders (a INT)\n"
        "CREATE TABLE orders_archive (id INT);\n\nCREATE TABLE orders (id INT);\n"
    }
    snap = _snapshot(tmp_path, files)
    assert {o.name: (o.pin or "").rsplit(":", 1)[1] for o in snap.objects} == {
        "orders": "4",
        "orders_archive": "2",
    }


def test_references_without_a_column_is_the_primary_key(tmp_path: Path) -> None:
    files = {
        "a.sql": "CREATE TABLE orders (id INT, region INT);\n"
        "CREATE TABLE items (order_id INT REFERENCES orders, n INT);\n",
        "b.sql": "ALTER TABLE orders ADD CONSTRAINT o_pk PRIMARY KEY (id);\n",
    }
    snap = _snapshot(tmp_path, files)
    items = next(o for o in snap.objects if o.name == "items")
    ((key,),) = [[c for c in items.constraints or [] if c.constraint_type == "foreign_key"]]
    assert key.references is not None
    assert (key.references.object, key.references.fields) == ("orders", ["id"])


@pytest.mark.parametrize(
    "orders",
    [
        "CREATE TABLE orders (id INT, region INT);\n",
        "CREATE TABLE orders (id INT, region INT, PRIMARY KEY (id, region));\n",
    ],
    ids=["no primary key", "a key of two columns"],
)
def test_references_without_a_column_and_no_such_key_stops(tmp_path: Path, orders: str) -> None:
    files = {"a.sql": orders + "CREATE TABLE items (order_id INT REFERENCES orders);\n"}
    with pytest.raises(AdapterError) as raised:
        _snapshot(tmp_path, files)
    assert str(raised.value) == (
        "a.sql:2: items (order_id) references orders without a column, and the snapshot holds "
        "no primary key of orders with as many columns; write the column in the file"
    )


SSMS = (
    "CREATE TABLE [dbo].[o]([Id] [int] NOT NULL)\nGO\n"
    "ALTER TABLE [dbo].[o] CHECK CONSTRAINT [FK]\nGO\n"
    "ALTER TABLE [dbo].[o] SET (LOCK_ESCALATION = TABLE)\nGO\n"
)


def test_sqlglot_warnings_stay_off_the_terminal(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    repo = _repo(tmp_path / "schema", {"a.sql": SSMS})
    GitAdapter().snapshot(_source(repo, "sqlserver"), repo)
    assert [r.getMessage() for r in caplog.records if r.name.startswith("sqlglot")] == []
    # and the level of sqlglot's logger is what it was
    assert logging.getLogger("sqlglot").level == logging.NOTSET


def test_fact_snapshot_prints_no_warning_of_sqlglot(tmp_path: Path) -> None:
    _repo(tmp_path / "schema", {"a.sql": SSMS})
    root = tmp_path / "model"
    runner = CliRunner()
    assert runner.invoke(app, ["init", str(root), "--profile", "retail"]).exit_code == 0
    doc = {
        "kind": "source",
        "id": "ddl",
        "title": "Schema repository",
        "source_kind": "git",
        "access_mode": "agent_read",
        "adapter": "git",
        "engine": "sqlserver",
        "dialect": "tsql",
        "location": "../schema",
        "include": ["*.sql"],
    }
    (root / "sources" / "ddl.yaml").write_text(dump(doc), encoding="utf-8")
    result = runner.invoke(app, ["snapshot", "--root", str(root), "--source", "ddl"])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert "Falling back" not in result.output
