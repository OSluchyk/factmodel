"""The pages ``docs/engines/``: what they say an engine returns is what it returns.

An engine page holds one statement under each ``##`` heading: what the engine does, its SQL in a
``sql`` block (setup statements first, each ended by ``;`` at the end of a line), its result in a
``text`` block after ``Result:``, one line ``- Mark:`` and one line ``- In factmodel:``. The index
compares the statements in one table. The words of a page are for a reader to check.
``faults`` reads the pages and names what is not written so, and each statement marked ``run`` is
run through ``tests/engines.py``."""

import ast
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from pathlib import Path

import markdown
import pytest
import yaml

from factmodel import vocabulary
from tests import engines

ROOT = Path(__file__).resolve().parents[2]
FOLDER = "docs/engines"
INDEX = "README.md"
NAMES = {engines.SQLITE: "SQLite", engines.POSTGRES: "PostgreSQL", engines.DUCKDB: "DuckDB"}
PAGES = (INDEX, *(f"{engine}.md" for engine in NAMES))
# the rows the index always holds, each run on the three engines
ROWS = [*map(str, range(1, 12)), "12a", "12b", "13a", "13b", *map(str, range(14, 21))]

RUN, DOCUMENTED, NOT_VERIFIED = "run", "documented", "not verified"
IS_DOCUMENTED = re.compile(rf"`{DOCUMENTED}`, \[[^\]]+\]\(https://[^)\s]+\), read for [^`]*\d[^`]*")
FENCE = re.compile(r"[\s>*+-]*(```|~~~)")
LINK = re.compile(r"\]\(([^)\s]+)\)")
CELL = re.compile(r"\[(?P<text>.+)\]\((?P<page>[\w-]+\.md)#(?P<anchor>[\w-]+)\)")
TEST = re.compile(r"(tests/[\w/]+\.py)(?:::(test_\w+))?")
# the parts of a statement in their order: words, SQL, a result, a mark, what factmodel does
SHAPE = re.compile(r"W+(S(RT)?)?MF")
# the statements that `fact equivalence` rewrites to another result
REWRITTEN = {
    engines.SQLITE: {"1", "2", "3"},
    engines.POSTGRES: {"1", "2", "5", "13a", "13b"},
    engines.DUCKDB: {"13a"},
}


# --- reading the pages -------------------------------------------------------------------------


@dataclass
class Section:
    """What stands under a ``##`` heading, or before the first one."""

    title: str
    anchor: str
    lines: list[str]
    blocks: list[tuple[str, str]]  # the language and the text of each fenced block
    shape: str = ""  # a letter for each line that is not empty and for each block


@dataclass
class Statement:
    engine: str
    section: Section

    @property
    def where(self) -> str:
        return f"{self.engine}.md, {self.section.title}"

    def _blocks(self, language: str) -> list[str]:
        return [text for kind, text in self.section.blocks if kind == language]

    @property
    def sql(self) -> list[str]:
        """The setup statements and, last, the one whose result is compared."""
        text = "\n".join(self._blocks("sql")).strip().removesuffix(";").strip()
        return re.split(r";[ \t]*\n", text) if text else []

    @property
    def result(self) -> str | None:
        return "\n".join(self._blocks("text")) or None

    def line(self, name: str) -> list[str]:
        start = f"- {name}: "
        return [x.removeprefix(start) for x in self.section.lines if x.startswith(start)]

    @property
    def mark(self) -> str | None:
        """The one mark, or None when there is none, more than one, or one not written so."""
        marks = self.line("Mark")
        if len(marks) != 1:
            return None
        if marks[0] in (f"`{RUN}`", f"`{NOT_VERIFIED}`"):
            return marks[0].strip("`")
        return DOCUMENTED if IS_DOCUMENTED.fullmatch(marks[0]) else None


@cache
def _ids(text: str) -> tuple[tuple[int, str], ...]:
    """The level and the id of each heading, as the site gives them."""
    page = markdown.Markdown(extensions=["tables", "pymdownx.superfences", "toc"])
    page.convert(text)
    found: list[tuple[int, str]] = []

    def walk(tokens: list[dict[str, object]]) -> None:
        for token in tokens:
            found.append((int(str(token["level"])), str(token["id"])))
            walk(token["children"])  # type: ignore[arg-type]

    walk(page.toc_tokens)  # type: ignore[attr-defined]
    return tuple(found)


def _kind(line: str) -> str:
    """The letter of a line in ``Section.shape``; ``?`` for a line that no statement has."""
    if not line.strip():
        return ""
    if line == "Result:":
        return "R"
    for start, letter in (("- Mark: ", "M"), ("- In factmodel: ", "F")):
        if line.startswith(start):
            return letter
    return "?" if re.match(r"\s|\||#|\W*(mark|in factmodel)\W", line, re.IGNORECASE) else "W"


def _read(text: str) -> tuple[list[Section], list[str]]:
    """The sections of a page, and the fences that are not written as a page writes them."""
    ids = iter([anchor for level, anchor in _ids(text) if level == 2])
    sections = [Section("", "", [], [])]
    wrong: list[str] = []
    language: str | None = None
    block: list[str] = []
    for line in text.splitlines():
        if language is not None:
            if line == "```":
                sections[-1].blocks.append((language, "\n".join(block)))
                sections[-1].shape += {"sql": "S", "text": "T"}.get(language, "?")
                language = None
            else:
                block.append(line)
        elif FENCE.match(line):
            language, block = line.removeprefix("```"), []
            if line not in ("```sql", "```text", "```bash"):
                wrong.append(f"a block that begins with {line!r}")
        elif line.startswith("## "):
            sections.append(Section(line[3:].strip(), next(ids, ""), [], []))
        else:
            line = line.rstrip()
            sections[-1].lines.append(line)
            sections[-1].shape += _kind(line)
    if language is not None:
        wrong.append("a block with no end")
    return sections, wrong


def _statements(engine: str, text: str) -> list[Statement]:
    return [Statement(engine, section) for section in _read(text)[0][1:]]


# --- what is not written as it should be -------------------------------------------------------


@cache
def _tests_of(path: str) -> frozenset[str]:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    return frozenset(node.name for node in tree.body if isinstance(node, ast.FunctionDef))


@cache
def _anchors(path: Path) -> frozenset[str]:
    return frozenset(anchor for _, anchor in _ids(path.read_text(encoding="utf-8")))


def _faults_of_names(page: str, text: str, pages: Mapping[str, str]) -> list[str]:
    """Each link into the repository and each test named on a page exists."""
    out = []
    plain = re.sub(r"^```.*?^```$|`[^`\n]*`", "", text, flags=re.MULTILINE | re.DOTALL)
    if (
        re.search(r"<[a-z/!]", plain.replace("<br>", ""), re.IGNORECASE)
        or "][" in plain
        or "]:" in plain
    ):
        out.append(f"{page}: HTML, or a link of another form")
    if text.count("](") != len(LINK.findall(text)):
        out.append(f"{page}: a link with a title")
    for target in LINK.findall(text):
        if target.startswith("https://"):
            if "osluchyk" in target.lower():
                out.append(f"{page}: {target} is written as a path")
            continue
        name, _, anchor = target.partition("#")
        path = (ROOT / FOLDER / (name or page)).resolve()
        if path.parent == ROOT / FOLDER and path.name in pages:
            known = {found for _, found in _ids(pages[path.name])}
        elif path.is_file() and path.is_relative_to(ROOT):
            known = set(_anchors(path)) if anchor else set()
        else:
            out.append(f"{page}: no file {target}")
            continue
        if anchor and anchor not in known:
            out.append(f"{page}: no heading {target}")
    for span in re.findall(r"tests/[^\s`,()]+", text):
        span = re.sub(r"(?<!:)[.:;]$", "", span)  # the end of a sentence
        found = TEST.fullmatch(span)
        if (
            found is None
            or not (ROOT / found[1]).is_file()
            or (found[2] and found[2] not in _tests_of(found[1]))
        ):
            out.append(f"{page}: no test {span}")
    return out


def _faults_of_statement(statement: Statement) -> list[str]:
    out = []
    if not SHAPE.fullmatch(statement.section.shape):
        out.append(
            "the parts are not: words, SQL, 'Result:' and the result, one line each "
            "for the mark and for factmodel"
        )
    mark, sql, result = statement.mark, statement.sql, statement.result
    if mark is None:
        out.append(f"no mark, or not one mark: {statement.line('Mark')}")
    if mark == RUN and not (sql and result):
        out.append("marked run, without SQL or without a result")
    if result and mark != RUN:
        out.append("a result that no test runs")
    if result and not sql:
        out.append("a result without SQL")
    for part in sql:
        try:
            engines.one_statement(part)
        except engines.NotOneStatement as error:
            out.append(str(error))
    does = statement.line("In factmodel")
    if len(does) != 1:
        out.append("not one line on what factmodel does")
    else:
        rule = r"`tests/[^`]+::|\]\(\.\./\.\./(decisions/D-|spec/)|`fact [a-z]"
        if ("not handled" in does[0]) == bool(re.search(rule, does[0])):
            out.append("names no test, record, heading or command, and not 'not handled' alone")
    return [f"{statement.where}: {fault}" for fault in out]


def _table(index: str) -> list[list[str]]:
    """The table of the index, or nothing when its section holds anything but one table."""
    sections = _read(index)[0]
    lines = [line for s in sections if s.title == "The differences" for line in s.lines]
    lines = "\n".join(lines).strip().split("\n")
    others = [line for s in sections if s.title != "The differences" for line in s.lines]
    if not all(re.fullmatch(r"\| .* \|", line) for line in lines) or any(
        "|" in re.sub(r"`[^`]+`", "", line) for line in others
    ):
        return []
    return [[cell.strip() for cell in line[1:-1].split("|")] for line in lines]


def _faults_of_table(index: str, statements: list[Statement]) -> list[str]:
    table = _table(index)
    if len(table) < 2 or [bool(re.fullmatch(":?-+:?", c)) for c in table[1]] != [True] * 5:
        return [f"{INDEX}: not one table"]
    if table[0] != ["#", "Difference", *NAMES.values()]:
        return [f"{INDEX}: the columns are {table[0]}"]
    out = []
    by_link = {(f"{s.engine}.md", s.section.anchor): s for s in statements}
    linked: Counter[tuple[str, str]] = Counter()
    ids = Counter(row[0] for row in table[2:])
    out += [f"{INDEX}: no row {row}" for row in ROWS if row not in ids]
    out += [f"{INDEX}: row {row} stands twice" for row, times in ids.items() if times > 1]
    for number, *cells in table[2:]:
        where = f"{INDEX}, row {number}"
        if len(cells) != 1 + len(NAMES):
            out.append(f"{where}: not one cell for each engine")
            continue
        if "<br>" in cells[0]:
            out.append(f"{where}: a break outside a result")
        if number in ROWS and (number in ("14", "17")) != ("the same on the three" in cells[0]):
            out.append(f"{where}: 'the same on the three' belongs to rows 14 and 17")
        compared = set()
        for engine, cell in zip(NAMES, cells[1:], strict=True):
            link = CELL.fullmatch(cell)
            statement = by_link.get((link["page"], link["anchor"])) if link else None
            if link is None or statement is None or statement.engine != engine:
                out.append(f"{where}: {cell} is no link to a statement of {engine}")
                continue
            linked[link["page"], link["anchor"]] += 1
            shown = statement.result if statement.mark == RUN else statement.mark
            if link["text"].replace("<br>", "\n") != shown:
                out.append(f"{where}: {link['text']!r} for {engine}, the page has {shown!r}")
            if number in ROWS and statement.mark != RUN:
                out.append(f"{where}: the statement of {engine} is not marked run")
            if number in ROWS and statement.line("In factmodel"):
                says = re.search(
                    r"returns another (result|order) than the one shown",
                    statement.line("In factmodel")[0],
                )
                if bool(says) != (number in REWRITTEN[engine]):
                    out.append(f"{where}: {engine}.md and REWRITTEN do not agree")
            if statement.sql:
                compared.add(tuple(statement.sql))
        if len(compared) > 1:
            out.append(f"{where}: the engines do not run the same SQL")
        # what the row quotes is a part of the SQL it compares
        for span in re.findall(r"`([^`]+)`", cells[0]):
            if not any(span in "\n".join(sql) for sql in compared):
                out.append(f"{where}: {span!r} is not in the SQL")
    for link_to, statement in by_link.items():
        if linked[link_to] != 1:
            out.append(f"{statement.where}: {linked[link_to]} cells of the index link it, not one")
    return out


def _faults_of_engines(index: str, known: set[str]) -> list[str]:
    """The list of engines is the one of the vocabulary, and only the local ones have results."""
    (section,) = [s for s in _read(index)[0] if s.title == "The engines"] or [None]
    if section is None:
        return [f"{INDEX}: no section 'The engines'"]
    lines = [line for line in section.lines if line][1:]  # the first one says what the list is
    named = [m.groups() for line in lines if (m := re.fullmatch(r"- `(\w+)`: (.+)", line))]
    engines_named = [name for name, _ in named]
    out = [f"{INDEX}: the engine {name} is not named" for name in sorted(known - {*engines_named})]
    out += [f"{INDEX}: {name} is no engine" for name in sorted({*engines_named} - known)]
    if len(engines_named) != len(set(engines_named)) or len(named) != len(lines):
        out.append(f"{INDEX}: an engine is named twice, or a line is not `engine`: text")
    for name, text in named:
        if name in NAMES:
            right = text == f"[How {NAMES[name]} computes]({name}.md)"
        elif name == "bigquery":
            link = "[BigQuery adopters](../adopters/bigquery.md)"
            right = text == f"`{NOT_VERIFIED}`. How to set it up is in {link}."
        else:
            right = text == f"`{NOT_VERIFIED}`"
        if not right:
            out.append(f"{INDEX}: the engine {name} says {text!r}")
    return out


def faults(pages: Mapping[str, str], site: str, known: set[str]) -> list[str]:
    """What is wrong in the four pages, the navigation ``site`` and the list of engines."""
    if set(pages) != set(PAGES):
        return [f"{FOLDER} holds {sorted(pages)}, not {sorted(PAGES)}"]
    out = []
    statements = []
    for page, text in pages.items():
        sections, wrong = _read(text)
        out += [f"{page}: {fault}" for fault in wrong]
        out += _faults_of_names(page, text, pages)
        if page == INDEX:
            continue
        if sections[0].blocks:
            out.append(f"{page}: a block outside a statement")
        if f"]({INDEX})" not in text:
            out.append(f"{page}: no link to the index")
        statements += _statements(page.removesuffix(".md"), text)
    index = pages[INDEX]
    for page, text in pages.items():
        for name in sorted(known - set(NAMES)):
            called = name + (r"|sql\s+server" if name == "mssql" else "")
            entry = f"- `{name}`:" if page == INDEX else None
            words = [x for x in text.splitlines() if not (entry and x.startswith(entry))]
            if re.search(called, "\n".join(words), re.IGNORECASE):
                out.append(f"{page}: words on {name} outside the list of engines")
    if any(kind != "bash" for section in _read(index)[0] for kind, _ in section.blocks):
        out.append(f"{INDEX}: SQL stands on the engine pages")
    for statement in statements:
        out += _faults_of_statement(statement)
    out += _faults_of_table(index, statements)
    out += _faults_of_engines(index, known)
    (guides,) = [entry["Guides"] for entry in yaml.safe_load(site)["nav"] if "Guides" in entry]
    in_site = [path for entry in guides for path in entry.values()]
    out += [f"mkdocs.yml: no {page}" for page in pages if in_site.count(f"{FOLDER}/{page}") != 1]
    return out


# --- the pages as they are ---------------------------------------------------------------------


def _pages() -> dict[str, str]:
    folder = ROOT / FOLDER
    files = [path for path in sorted(folder.rglob("*")) if path.is_file()]
    return {path.relative_to(folder).as_posix(): path.read_text("utf-8") for path in files}


def _site() -> str:
    return (ROOT / "mkdocs.yml").read_text(encoding="utf-8")


def _known() -> set[str]:
    return set(vocabulary.text_map("engine_dialect"))


def test_the_pages_are_written_as_the_index_says() -> None:
    assert set(NAMES) == set(engines.ENGINES)
    assert len(ROWS) == 22
    found = faults(_pages(), _site(), _known())
    assert not found, "\n".join(found)


needs_pg = pytest.mark.skipif(not engines.PG_DSN, reason="FACT_PG_DSN is not set")


def _on(engine: str, *values: object, name: str) -> object:
    marks = needs_pg if engine == engines.POSTGRES else ()
    return pytest.param(*values, id=f"{engine}-{name}", marks=marks)


@pytest.mark.parametrize(
    "statement",
    [
        _on(engine, statement, name=statement.section.anchor)
        for engine in NAMES
        for statement in _statements(engine, _pages().get(f"{engine}.md", ""))
        if statement.mark == RUN
    ],
)
def test_the_engine_returns_what_the_page_shows(statement: Statement) -> None:
    *setup, sql = statement.sql
    result = engines.run(statement.engine, sql, setup)
    engines.check(statement.result or "", result, statement.where)


# a setting the first section of the index names, the row it changes, and the result it gives
SETTINGS = [
    (engines.SQLITE, "PRAGMA foreign_keys=ON", "19", "error IntegrityError"),
    (engines.SQLITE, "PRAGMA case_sensitive_like=ON", "16", "0"),
    (engines.DUCKDB, "SET integer_division=true", "1", "0"),
]


@pytest.mark.parametrize(("engine", "setting", "row", "result"), SETTINGS)
def test_a_setting_changes_the_row_the_index_names(
    engine: str, setting: str, row: str, result: str
) -> None:
    pages = _pages()
    says = "an error" if result.startswith("error") else f"return {result}"
    assert re.search(rf"`{re.escape(setting)}` makes row {row} {says}\b", pages[INDEX])
    (cells,) = [cells for cells in _table(pages[INDEX]) if cells[0] == row]
    link = CELL.fullmatch(cells[2 + list(NAMES).index(engine)])
    assert link is not None
    (statement,) = [
        s for s in _statements(engine, pages[link["page"]]) if s.section.anchor == link["anchor"]
    ]
    *setup, sql = statement.sql
    assert engines.write(engines.run(engine, sql, [setting, *setup])) == result != statement.result


# --- a page that is wrong is seen --------------------------------------------------------------

LITE, PG, DUCK = PAGES[1:]
UNMARKED = "\n## One more\n\n- In factmodel: not handled.\n"
TABLE_END = "\n\n## The engines"
# page, what stands there, what is written instead, what is said
WRONG: dict[str, tuple[str, str, str, str]] = {
    "a page out of the navigation": ("mkdocs.yml", f"{FOLDER}/{PG}", "docs/faq.md", f"no {PG}"),
    "a cell that links no heading": (
        INDEX,
        f"{DUCK}#whole-number-division)",
        f"{DUCK}#nope)",
        "row 1:",
    ),
    "a cell with another result": (INDEX, f"[0.5]({DUCK}", f"[0]({DUCK}", "row 1:"),
    "a cell that ends with a break": (INDEX, f"[0.5]({DUCK}", f"[0.5<br>]({DUCK}", "row 1:"),
    "three rows as three columns": (
        INDEX,
        f"[1<br>2<br>NULL]({PG}",
        f"[1, 2, NULL]({PG}",
        "row 13a:",
    ),
    "a break and a comma": (INDEX, f"[1<br>2<br>NULL]({PG}", f"[1<br>2, NULL]({PG}", "row 13a:"),
    "a cell of another engine": (INDEX, f"[0.5]({DUCK}", f"[0]({LITE}", "row 1:"),
    "a row that is gone": (INDEX, "\n| 20 |", "\n| 22 |", "no row 20"),
    "a row that stands twice": (INDEX, "\n| 20 |", "\n| 19 |", "row 19 stands twice"),
    "a quote that is not in the SQL": (INDEX, "`7 % 0`", "`8 % 0`", "'8 % 0' is not in the SQL"),
    "a second table": (
        INDEX,
        TABLE_END,
        f"\n\n| a | b |\n| --- | --- |{TABLE_END}",
        "not one table",
    ),
    "a table cut in two": (INDEX, "\n| 20 |", "\n\n| 20 |", "not one table"),
    "a row with no bar before it": (
        INDEX,
        TABLE_END,
        f"\n22 | a | 9 | 9 | 9 |{TABLE_END}",
        "not one",
    ),
    "a row in a comment": (INDEX, "\n| 20 |", "\n<!--\n| 20 |", "not one table"),
    "a page in HTML": (INDEX, TABLE_END, f"{TABLE_END}\n\n<table></table>", "HTML"),
    "a break in the words of a row": (
        INDEX,
        "Whole-number division,",
        "Whole<br>",
        "a break outside",
    ),
    "a row that is the same": (
        INDEX,
        "`NULL = NULL`: the same on the three",
        "`NULL = NULL`",
        "row 14:",
    ),
    "words on an engine nobody ran": (
        INDEX,
        TABLE_END,
        f"{TABLE_END}\n\nMySQL gives 0.5.",
        "words on mysql",
    ),
    "an engine by its other name": (
        PG,
        "\nThe query fails.\n",
        "\nSQL Server gives 0.\n",
        "words on mssql",
    ),
    "a heading in a statement": (
        PG,
        "\nThe query fails.\n",
        "\nThe query fails.\n\n### More\n",
        "the parts are",
    ),
    "the same where it is not": (
        INDEX,
        "| `REAL` against",
        "| the same on the three, `REAL` against",
        "row 7:",
    ),
    "SQL in the index": (
        INDEX,
        TABLE_END,
        f"\n\n```sql\nSELECT 1\n```{TABLE_END}",
        "SQL stands on",
    ),
    "a result after the mark of an engine": (
        INDEX,
        "- `mysql`: `not verified`",
        "- `mysql`: `not verified`. It gives 0.5",
        "mysql says",
    ),
    "an engine on a line of another form": (
        INDEX,
        "- `mysql`:",
        "* `exasol`: 0\n- `mysql`:",
        "a line is not",
    ),
    "an engine that is no engine": (INDEX, "- `oracle`:", "- `exasol`:", "exasol is no engine"),
    "a result for an engine nobody ran": (
        INDEX,
        "- `mysql`: `not verified`",
        "- `mysql`: 0",
        "mysql says",
    ),
    "other SQL on one engine": (PG, "SELECT 7 % 0", "SELECT 8 % 0", "row 12a: the engines do not"),
    "a result and no SQL": (PG, "```sql\nSELECT 7 % 0\n```\n", "", "without SQL"),
    "SQL and no result": (PG, "```text\nerror 42883\n```\n", "", "without a result"),
    "two statements on a line": (PG, "SELECT 7 % 0", "SELECT 7 % 0; SELECT 1", "not one statement"),
    "a comment after a statement": (
        PG,
        "NameCase (Id INTEGER);",
        "NameCase (Id INTEGER); -- a",
        "a comment",
    ),
    "a second mark of another form": (
        PG,
        "- Mark: `documented`",
        "* Mark: `run`\n- Mark: `documented`",
        "the parts are",
    ),
    "a line that goes on": (
        PG,
        "- In factmodel: not handled.\n",
        "- In factmodel: not handled.\nBut it is.\n",
        "the parts are",
    ),
    "SQL that is only indented": (
        PG,
        "\nThe query fails.\n",
        "\nThe query fails.\n\n    SELECT 1\n",
        "the parts are",
    ),
    "a rewrite that is not named": (
        LITE,
        "so it returns another result than the one shown",
        "so it is not the same",
        "row 1: sqlite.md and REWRITTEN",
    ),
    "no mark": (PG, "error 42883\n```\n\n- Mark: `run`", "error 42883\n```\n", "no mark"),
    "two marks": (
        PG,
        "error 42883\n```\n\n",
        "error 42883\n```\n\n- Mark: `not verified`\n",
        "no mark",
    ),
    "a mark of its own": (
        PG,
        "error 42883\n```\n\n- Mark: `run`",
        "error 42883\n```\n\n- Mark: `ran`",
        "no mark",
    ),
    "documented without a link": (
        PG,
        "[Collation Support](https://www.postgresql.org/docs/16/collation.html), ",
        "",
        "no mark",
    ),
    "documented without a version": (PG, ", read for PostgreSQL 16", "", "no mark"),
    "documented with a result": (
        PG,
        "- Mark: `documented`",
        "```text\n'B'\n```\n\n- Mark: `documented`",
        "no test runs",
    ),
    "SQL before the first statement": (
        PG,
        "\n## Whole-number division\n",
        "\n```sql\nSELECT 1\n```\n\n## Whole-number division\n",
        "outside a statement",
    ),
    "SQL with another fence": (
        PG,
        "```sql\nSELECT 7 % 0",
        "~~~sql\nSELECT 7 % 0",
        "a block that begins with",
    ),
    "a statement the index lacks": (
        PG,
        "\n## Whole-number division\n",
        f"{UNMARKED}\n## Whole-number division\n",
        "0 cells",
    ),
    "a test that is not there": (
        DUCK,
        "::test_duckdb_enforces_foreign_keys",
        "::test_no_such",
        "no test",
    ),
    "a test that is not there, in plain words": (
        DUCK,
        "`tests/adapters/test_duckdb.py::test_duckdb_enforces_foreign_keys`",
        "tests/adapters/test_duckdb.py::test_no",
        "no test",
    ),
    "a test with no name": (DUCK, "::test_duckdb_enforces_foreign_keys", "::", "no test"),
    "a link with a title": (
        DUCK,
        "VOCABULARY.md#access-modes)",
        'VOCABULARY.md#access-modes "a")',
        "with a title",
    ),
    "a link by the address of the site": (
        DUCK,
        "../../spec/VOCABULARY.md#access-modes",
        "https://osluchyk.github.io/factmodel/spec/VOCABULARY/",
        "as a path",
    ),
    "a heading that is not there": (
        DUCK,
        "VOCABULARY.md#access-modes",
        "VOCABULARY.md#no-such-heading",
        "no heading",
    ),
    "a record that is not there": (
        PG,
        "D-048-postgresql-names-in-lower-case.md",
        "D-048-names.md",
        "no file",
    ),
}


@pytest.mark.parametrize("name", WRONG)
def test_a_page_that_is_wrong_is_seen(name: str) -> None:
    page, old, new, said = WRONG[name]
    texts = {**_pages(), "mkdocs.yml": _site()}
    assert old in texts[page]
    texts[page] = texts[page].replace(old, new, 1)
    site = texts.pop("mkdocs.yml")
    assert any(said in fault for fault in faults(texts, site, _known()))


def test_one_of_the_rows_that_no_test_runs_is_seen() -> None:
    """Also when the page and the index agree, and when the index has one row more."""
    pages = _pages()
    mark = "`documented`, [Functions](https://www.postgresql.org/docs/16/), read for PostgreSQL 16"
    pages[PG] = pages[PG].replace(
        "Result:\n\n```text\nerror 42883\n```\n\n- Mark: `run`", f"- Mark: {mark}"
    )
    pages[INDEX] = pages[INDEX].replace(f"[error 42883]({PG}", f"[documented]({PG}")
    assert faults(pages, _site(), _known()) == [
        f"{INDEX}, row 5: the statement of {engines.POSTGRES} is not marked run"
    ]


@pytest.mark.parametrize("change", ["one more", "one less"])
def test_the_folder_holds_the_pages_and_nothing_else(change: str) -> None:
    pages = _pages()
    if change == "one more":
        pages["mysql.md"] = pages[PG]
    else:
        del pages[PG]
    (fault,) = faults(pages, _site(), _known())
    assert fault.startswith(f"{FOLDER} holds")


def test_an_engine_added_to_the_vocabulary_is_asked_for() -> None:
    assert faults(_pages(), _site(), _known() | {"exasol"}) == [
        f"{INDEX}: the engine exasol is not named"
    ]


# --- the comparison ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "result"),
    [
        ("0", [(0.5,)]),
        ("1", [(1.0,)]),
        ("0.14", [("0.14",)]),
        ("2\n1", [(1,), (2,)]),
        ("1, 2", [(1,), (2,)]),
        ("error 22012", engines.Failed("22P02")),
        ("NULL", []),
    ],
)
def test_another_result_is_not_the_one_shown(text: str, result: engines.Result) -> None:
    with pytest.raises(AssertionError, match="here: the engine returns"):
        engines.check(text, result, "here")


@pytest.mark.parametrize("value", ["a|b", "a\nb", "a<br>b"])
def test_a_text_that_no_cell_can_hold_is_refused(value: str) -> None:
    with pytest.raises(engines.NotWritten, match="does not fit"):
        engines.check(f"'{value}'", [(value,)], "here")


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (Decimal("0E-20"), "0.00000000000000000000"),
        (Decimal("0.00000012"), "0.00000012"),
        (Decimal("14.50"), "14.50"),
        (float("inf"), "inf"),
        (True, "true"),
        ("it's", "'it''s'"),
    ],
)
def test_a_value_is_written_as_the_index_says(value: object, text: str) -> None:
    assert engines.write([(value, None)]) == f"{text}, NULL"


@pytest.mark.parametrize(
    ("engine", "sql"),
    [
        _on(engine, engine, sql, name=sql)
        for engine, sql in [
            (engines.SQLITE, "SELECT x'00'"),
            (engines.DUCKDB, "SELECT DATE '2026-01-01'"),
            (engines.DUCKDB, "SELECT CAST(0.1 AS REAL)"),
            (engines.DUCKDB, "SELECT [1]"),
            (engines.POSTGRES, "SELECT DATE '2026-01-01'"),
            (engines.POSTGRES, "SELECT CAST(0.1 AS REAL)"),
            (engines.POSTGRES, "SELECT CAST('1' AS MONEY)"),
            (engines.POSTGRES, "SELECT CAST('null' AS JSON)"),
        ]
    ],
)
def test_a_value_with_no_form_is_refused(engine: str, sql: str) -> None:
    with pytest.raises(engines.NotWritten, match="no written form"):
        engines.run(engine, sql)


@pytest.mark.parametrize("engine", [_on(engine, engine, name="changes") for engine in NAMES])
def test_a_statement_that_changes_rows_returns_none(engine: str) -> None:
    setup = ["CREATE TABLE engines_t (i INTEGER)"]
    text = "CREATE TABLE engines_x (t VARCHAR(9))"
    into = "INSERT INTO engines_x VALUES ('returning')"
    assert engines.write(engines.run(engine, into, [text])) == "no rows"
    for sql in ("INSERT INTO engines_t VALUES (1)", "DELETE FROM engines_t", *setup):
        assert (
            engines.write(engines.run(engine, sql, setup if sql not in setup else ())) == "no rows"
        )
    returning = "INSERT INTO engines_t VALUES (7) RETURNING i"
    assert engines.write(engines.run(engine, returning, setup)) == "7"
    returning = 'INSERT INTO engines_t VALUES (7) RETURNING i AS "Count"'
    assert engines.write(engines.run(engine, returning, setup)) == "7"


@pytest.mark.parametrize(
    "sql",
    ["COMMIT", " end", "/* a */ COMMIT", "SELECT 1; COMMIT", "SELECT 1 -- a", "SELECT 1;", ""],
)
def test_only_one_statement_that_commits_nothing_is_run(sql: str) -> None:
    for statements in ((sql, []), ("SELECT 1", [sql])):
        with pytest.raises(engines.NotOneStatement):
            engines.run(engines.SQLITE, *statements)


# page, what stands there, what a person may write instead
RIGHT: dict[str, tuple[str, str, str]] = {
    "a last semicolon": (PG, 'SELECT "Id" FROM "NameCase"', 'SELECT "Id" FROM "NameCase";'),
    "words on two lines": (PG, "\nThe query fails.\n", "\nThe query\nfails.\n"),
    "a list": (PG, "\nThe query fails.\n", "\nThe query fails:\n\n- `a || b`\n- 1 < 2\n"),
    "a space at the end": (PG, "Result:\n", "Result: \n"),
    "a table with its sides": (INDEX, "| --- | --- |", "| :-- | --: |"),
    "a path at the end": (INDEX, "says where it does.", "says where. See tests/engines.py."),
}


@pytest.mark.parametrize("name", RIGHT)
def test_a_page_written_a_little_differently_is_right(name: str) -> None:
    page, old, new = RIGHT[name]
    pages = _pages()
    assert old in pages[page]
    # the SQL of a row is the same on the three pages
    for each in pages if "SELECT" in old else [page]:
        pages[each] = pages[each].replace(old, new)
    assert faults(pages, _site(), _known()) == []


def test_a_mark_in_a_text_is_no_end_of_a_statement() -> None:
    engines.one_statement("SELECT 'a;b' = 'a--b', '/* it''s; */', \"x;y\"")


@pytest.mark.parametrize("engine", [_on(engine, engine, name="setup") for engine in NAMES])
def test_a_setup_that_fails_is_no_result(engine: str) -> None:
    setup = ["CREATE TABLE engines_s (i INTEGER)", "SELECT nothing FROM engines_s"]
    with pytest.raises(engines.SetupFailed, match="SELECT nothing"):
        engines.run(engine, "SELECT 1", setup)


def test_a_row_beyond_the_22_may_be_the_same_on_the_three() -> None:
    pages = _pages()
    more = (
        "\n## One more\n\nIt is a sum.\n\n```sql\nSELECT 1 + 1\n```\n\nResult:\n\n```text\n2\n```\n"
    )
    more += "\n- Mark: `run`\n- In factmodel: not handled.\n"
    cells = " | ".join(f"[2]({page}#one-more)" for page in PAGES[1:])
    for page in PAGES[1:]:
        pages[page] += more
    row = f"\n| 22 | `1 + 1`: the same on the three | {cells} |"
    pages[INDEX] = pages[INDEX].replace(TABLE_END, row + TABLE_END)
    assert faults(pages, _site(), _known()) == []
