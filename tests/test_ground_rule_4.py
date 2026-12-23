"""Ground rule 4 (`spec/ROADMAP.md`): the core package does no network or database I/O.

Every source file under `src/factmodel` is parsed with `ast`, and an import of a module that
does network, database or process I/O fails the test unless its file is in `ALLOWED`, with the
same modules. An import inside a function or a `try` counts too.

What this test cannot see: a library that does I/O while it parses or reads (for example a YAML
or JSON reader given a URL), an import made by name through `importlib` or `__import__` (the gate
loads probe modules and the harness loads a consumer that way), `os.system`, `os.popen`, and
I/O done by code the core calls but does not import by one of the names below.
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "factmodel"

# a module counts when its name is one of these or starts with one of these and a dot
IO_MODULES = (
    "sqlalchemy", "subprocess", "socket", "urllib.request", "requests", "httpx", "duckdb",
    "psycopg", "psycopg2", "sqlite3", "http.client", "ftplib", "smtplib",
)  # fmt: skip

# file under src/factmodel -> (the I/O modules it imports, why it may)
ALLOWED = {
    "adapters/sql/__init__.py": ({"sqlalchemy"}, "an adapter; it runs SQL on an engine"),
    "adapters/git/__init__.py": ({"subprocess"}, "an adapter; it calls git"),
    "equivalence/harness.py": ({"sqlalchemy"}, "it runs queries on a seeded local engine"),
    "bench/agents.py": ({"subprocess"}, "it runs the command the user names to ask a model"),
    "release/build.py": ({"subprocess"}, "it reads the commit of the release"),
    "demo.py": ({"sqlite3", "subprocess"}, "it seeds the demo's SQLite file with seed.py"),
}


def io_imports(source: str, name: str = "<source>") -> set[str]:
    """The I/O modules a source imports, each as its entry of `IO_MODULES`."""
    found = set()
    for node in ast.walk(ast.parse(source, name)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module] + [f"{node.module}.{alias.name}" for alias in node.names]
        else:
            continue
        for imported in names:
            found |= {m for m in IO_MODULES if imported == m or imported.startswith(m + ".")}
    return found


def scan() -> dict[str, set[str]]:
    files = {p.relative_to(SRC).as_posix(): p for p in sorted(SRC.rglob("*.py"))}
    found = {rel: io_imports(p.read_text(encoding="utf-8"), str(p)) for rel, p in files.items()}
    return {rel: modules for rel, modules in found.items() if modules}


def outside_the_map(found: dict[str, set[str]]) -> dict[str, list[str]]:
    """Files that import an I/O module and are not in `ALLOWED`."""
    return {rel: sorted(modules) for rel, modules in found.items() if rel not in ALLOWED}


def stale_entries(found: dict[str, set[str]]) -> dict[str, dict[str, list[str]]]:
    """Entries of `ALLOWED` whose file imports other I/O modules than the entry says, or none."""
    return {
        rel: {"map": sorted(modules), "imports": sorted(found.get(rel, set()))}
        for rel, (modules, _reason) in ALLOWED.items()
        if found.get(rel, set()) != modules
    }


def test_no_io_import_outside_the_map() -> None:
    outside = outside_the_map(scan())
    assert not outside, f"I/O imports outside the allowed map (ground rule 4): {outside}"


def test_each_entry_of_the_map_imports_what_it_says() -> None:
    stale = stale_entries(scan())
    assert not stale, f"entries of the allowed map that do not match their file: {stale}"


def test_the_checks_name_the_file() -> None:
    found = {rel: set(modules) for rel, (modules, _reason) in ALLOWED.items()}
    assert outside_the_map(found) == {} and stale_entries(found) == {}
    assert outside_the_map({**found, "core/x.py": {"sqlalchemy"}}) == {"core/x.py": ["sqlalchemy"]}
    assert stale_entries({**found, "demo.py": set()}) == {
        "demo.py": {"map": ["sqlite3", "subprocess"], "imports": []}
    }
    assert stale_entries({**found, "demo.py": {"subprocess", "sqlite3", "socket"}}) != {}


def test_each_entry_has_a_reason() -> None:
    assert all(reason.strip() for _modules, reason in ALLOWED.values())


def test_the_scan_sees_each_form_of_import() -> None:
    assert io_imports("import sqlalchemy") == {"sqlalchemy"}
    assert io_imports("import sqlalchemy.engine as e") == {"sqlalchemy"}
    assert io_imports("from sqlalchemy.exc import SQLAlchemyError") == {"sqlalchemy"}
    assert io_imports("from urllib import request") == {"urllib.request"}
    assert io_imports(
        "def f():\n    try:\n        import socket\n    except ImportError:\n        pass"
    ) == {"socket"}
    assert (
        io_imports("import urllib.parse\nfrom http import HTTPStatus\nimport sqlalchemyx") == set()
    )
    assert io_imports("from . import subprocess") == set()  # a module of factmodel itself
    assert io_imports("from .subprocess import run") == set()
