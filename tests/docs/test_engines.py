"""The pages ``docs/engines/``: what they say an engine returns is what it returns.

An engine page holds one statement under each ``##`` heading: what the engine does, its SQL in a
``sql`` block (setup statements first, each ended by ``;`` at the end of a line), its result in a
``text`` block after ``Result:``, one line ``- Mark:`` and one line ``- In factmodel:``. The index
compares the statements in one table, and lists the engines of ``engine_dialect`` in its last
section. The words of a page are for a reader to check. In them the test reads a second mark on an
engine page (``MARK_LINE``) and, in the index, the name of an engine that no test runs and what is
written as code (``_faults_of_engines``).
``faults`` reads the pages and names what is not written so, and each statement marked ``run`` is
run through ``tests/engines.py``."""

import ast
import html
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from pathlib import Path

import markdown
import pytest
import yaml
from sqlglot.dialects.dialect import Dialects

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
TARGET = r"(?:[^()\s]|\([^()\s]*\))+"
LINKED = r"\[[^\[\]\\]+\]"  # the text of a link; a bracket after a backslash makes none
MARKS = re.compile(
    rf"- Mark: `(?:({RUN}|{NOT_VERIFIED})`"
    rf"|({DOCUMENTED})`, {LINKED}\(https://{TARGET}\), read for [^`]*[0-9][^`]*)"
)
# a line with the word before a colon says what the mark is, in whatever form it is written
MARK_LINE = re.compile(r"(?<![a-z])mark(?![a-z])[^a-z0-9]*:", re.IGNORECASE | re.ASCII)
NUMBER = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
# What the index writes as code, beside a number, a part of the SQL of the pages and the engine of
# an entry. A text that a change of the index needs is added here; the name of an engine is none.
CODE = {
    RUN,
    DOCUMENTED,
    NOT_VERIFIED,
    "error",
    "true",
    "false",
    "inf",
    "no rows",
    "<br>",
    "|",
    "fact equivalence",
    "sqlite3",
    "compose.yaml",
    "uv.lock",
    "PRAGMA foreign_keys=ON",
    "PRAGMA case_sensitive_like=ON",
    "SET integer_division=true",
}
# settings that change a row
SETTINGS = [
    (engines.SQLITE, "PRAGMA foreign_keys=ON"),
    (engines.SQLITE, "PRAGMA case_sensitive_like=ON"),
    (engines.DUCKDB, "SET integer_division=true"),
]
FENCE = re.compile(r"```|~~~")
LINK = re.compile(rf"\]\(({TARGET})\)")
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
    marks: list[str]  # each line that says a mark, in any form
    shape: str = ""  # a letter for each line that is not empty and for each block


@dataclass
class Statement:
    engine: str
    section: Section

    @property
    def where(self) -> str:
        return f"{self.engine}.md, {self.section.title}"

    def blocks(self, language: str) -> list[str]:
        return [text for kind, text in self.section.blocks if kind == language]

    @property
    def sql(self) -> list[str]:
        """The setup statements and, last, the one whose result is compared."""
        return engines.statements(self.engine, "\n".join(self.blocks("sql")))

    @property
    def result(self) -> str | None:
        return "\n".join(self.blocks("text")) or None

    def line(self, name: str) -> list[str]:
        start = f"- {name}: "
        return [x.removeprefix(start) for x in self.section.lines if x.startswith(start)]

    @property
    def mark(self) -> str | None:
        """The one mark, or None when there is none, more than one, or one not written so."""
        found = [MARKS.fullmatch(line) for line in self.section.marks]
        return found[0][1] or found[0][2] if len(found) == 1 and found[0] else None


@cache
def _extensions() -> tuple[list[str], dict[str, dict[str, object]]]:
    """The Markdown extensions of the site and their settings, from ``mkdocs.yml``."""
    configs: dict[str, dict[str, object]] = {}
    for entry in yaml.safe_load(_site())["markdown_extensions"]:
        configs.update(entry if isinstance(entry, dict) else {entry: {}})
    return [*configs], configs


@cache
def _on_the_site(text: str) -> tuple[str, tuple[tuple[int, str], ...]]:
    """The HTML the site makes of a page, and the level and the id of each heading."""
    names, configs = _extensions()
    page = markdown.Markdown(extensions=names, extension_configs=configs)
    shown = page.convert(text)
    found: list[tuple[int, str]] = []

    def walk(tokens: list[dict[str, object]]) -> None:
        for token in tokens:
            found.append((int(str(token["level"])), str(token["id"])))
            walk(token["children"])  # type: ignore[arg-type]

    walk(page.toc_tokens)  # type: ignore[attr-defined]
    return shown, tuple(found)


def _ids(text: str) -> tuple[tuple[int, str], ...]:
    return _on_the_site(text)[1]


def _kind(line: str) -> str:
    """The letter of a line in ``Section.shape``; ``?`` for a line that no statement has."""
    if not line.strip():
        return ""
    if line == "Result:":
        return "R"
    if MARK_LINE.search(line):
        return "M"
    if line.startswith("- In factmodel: "):
        return "F"
    return "?" if re.match(r"\s|\||#", line) else "W"


def _read(text: str) -> tuple[list[Section], list[str]]:
    """The sections of a page, and the fences that are not written as a page writes them."""
    ids = iter([anchor for level, anchor in _ids(text) if level == 2])
    sections = [Section("", "", [], [], [])]
    wrong: list[str] = []
    language: str | None = None
    block: list[str] = []
    for line in text.split("\n"):
        if language is not None:
            if line == "```":
                sections[-1].blocks.append((language, "\n".join(block)))
                sections[-1].shape += {"sql": "S", "text": "T"}.get(language, "?")
                language = None
            else:
                block.append(line)
                if FENCE.search(line):  # GitHub may end the block here, where the site does not
                    wrong.append(f"a block with {line!r} in it")
            continue
        if FENCE.search(line):
            language, block = line.removeprefix("```"), []
            if line not in ("```sql", "```text", "```bash"):
                wrong.append(f"a block that begins with {line!r}")
            continue
        if line.startswith("## "):
            sections.append(Section(line[3:].strip(), next(ids, ""), [], [], []))
        else:
            sections[-1].lines.append(line.rstrip())
            sections[-1].shape += _kind(line.rstrip())
        if MARK_LINE.search(line):
            sections[-1].marks.append(line)
    if language is not None:
        wrong.append("a block with no end")
    return sections, wrong


def _faults_of_the_site(page: str, text: str) -> list[str]:
    """What a reader of the site sees and ``_read`` does not, or the other way round."""
    shown = re.split(r"(?=<h2[ >])", _on_the_site(text)[0])
    sections = _read(text)[0]
    if len(shown) != len(sections) or len(re.findall(r"<h[13-6][ >]", "".join(shown))) != 1:
        return [f"{page}: the site shows other headings"]
    out = []
    for section, part in zip(sections, shown, strict=True):
        blocks = [
            html.unescape(re.sub(r"<[^>]*>", "", block)).strip()
            for block in re.findall(r"<pre>(.*?)</pre>", part, re.DOTALL)
        ]
        if blocks != [block.strip() for _, block in section.blocks]:
            out.append(f"{page}, {section.title}: the site shows other blocks: {blocks}")
        is_table = page == INDEX and section.title == "The differences"
        if (part.count("<table"), part.count("<tr")) != (
            (1, len(_table(text)) - 1) if is_table else (0, 0)
        ):
            out.append(f"{page}, {section.title}: the site shows another table")
    return out


def _run(engine: str, sql: str, setup: Sequence[str] = ()) -> engines.Result:
    """What a statement of a page returns: each is one statement and commits nothing, and the last
    is of a kind whose result is known."""
    for statement in (*setup, sql):
        engines.one_statement(engine, statement)
    if not engines.is_known(engine, sql):
        raise engines.NotOneStatement(f"{engine}: the kind of the statement is not known: {sql}")
    return engines.run(engine, sql, setup, real=False)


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
    text = re.sub(r"^```.*?^```$", "", text, flags=re.MULTILINE | re.DOTALL)
    plain = re.sub(r"`[^`\n]*`", "", text)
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
        if not span.endswith(".py") and "::" not in span and (ROOT / span).exists():
            continue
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
        out.append(f"no mark, or not one mark: {statement.section.marks}")
    if mark == RUN and not (sql and result):
        out.append("marked run, without SQL or without a result")
    if result and mark != RUN:
        out.append("a result that no test runs")
    if result and not sql:
        out.append("a result without SQL")
    for part in sql if mark == RUN else []:
        try:
            engines.one_statement(statement.engine, part)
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
    rows = [re.split(r"(?<!\\)\|", line[1:-1]) for line in lines]
    return [[cell.strip().replace("\\|", "|") for cell in row] for row in rows]


def _cells_shown(index: str) -> list[list[str]]:
    """The HTML of each cell of the table, row by row, with the heads."""
    rows = re.findall(r"<tr>(.*?)</tr>", _on_the_site(index)[0], re.DOTALL)
    return [re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.DOTALL) for row in rows]


def _link_shown(cell: str) -> str | None:
    """The text of a cell that is one link, as a reader sees it, or None when the text is
    formatted: a code span or emphasis takes characters away. Of two spaces a reader sees one;
    ``&nbsp;`` keeps them."""
    link = re.fullmatch(r"<a href=\"[^\"]*\">(.*)</a>", cell)
    if link is None:
        return None
    rows = re.split(r"<br ?/?>", link[1])
    if any(re.search(r"<|\s\s", row) for row in rows):
        return None
    rows = [re.sub(r"[ \t\r\n]+", " ", html.unescape(row)) for row in rows]
    return "\n".join(re.sub(r"(?<=[ \xa0])\xa0|\xa0(?=[ \xa0])", " ", row) for row in rows)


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
    cells_shown = _cells_shown(index)[1:]
    if len(cells_shown) != len(table) - 2:
        return [f"{INDEX}: the site shows another table"]
    for (number, *cells), (_, _, *in_site) in zip(table[2:], cells_shown, strict=True):
        where = f"{INDEX}, row {number}"
        if len(cells) != 1 + len(NAMES):
            out.append(f"{where}: not one cell for each engine")
            continue
        if "<br>" in cells[0]:
            out.append(f"{where}: a break outside a result")
        if number in ROWS and (number in ("14", "17")) != ("the same on the three" in cells[0]):
            out.append(f"{where}: 'the same on the three' belongs to rows 14 and 17")
        compared = set()
        for engine, cell, in_html in zip(NAMES, cells[1:], in_site, strict=True):
            link = CELL.fullmatch(cell)
            statement = by_link.get((link["page"], link["anchor"])) if link else None
            if link is None or statement is None or statement.engine != engine:
                out.append(f"{where}: {cell} is no link to a statement of {engine}")
                continue
            linked[link["page"], link["anchor"]] += 1
            shown = statement.result if statement.mark == RUN else statement.mark
            if (text := _link_shown(in_html)) != shown:
                text = in_html if text is None else text
                out.append(f"{where}: {text!r} for {engine}, the page has {shown!r}")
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
                compared.add("\n".join(statement.blocks("sql")).strip().removesuffix(";"))
        if len(compared) > 1:
            out.append(f"{where}: the engines do not run the same SQL")
    for link_to, statement in by_link.items():
        if linked[link_to] != 1:
            out.append(f"{statement.where}: {linked[link_to]} cells of the index link it, not one")
    return out


def _entry(line: str, known: Mapping[str, str]) -> str | None:
    """The engine of a line that is an entry of the list of engines."""
    return next((name for name in known if line.startswith(f"- `{name}`:")), None)


def _is_right(entry: str, name: str) -> bool:
    """An entry has one form, so that it cannot hold a result."""
    text = entry.removeprefix(f"- `{name}`: ")
    if name in NAMES:
        return re.fullmatch(rf"{LINKED}\({name}\.md\)", text) is not None
    if name != "bigquery":
        return text == f"`{NOT_VERIFIED}`"
    mark, _, says = text.partition(". ")
    words = r"[^.!?\[\]\\]*"
    link = rf"{LINKED}\(\.\./adopters/bigquery\.md\)"
    return (
        mark == f"`{NOT_VERIFIED}`"
        and re.search(r"[`\d]|[.!?][^.]*\]", says) is None
        and re.fullmatch(rf"{words}{link}{words}[.!?]", says) is not None
    )


def _faults_of_engines(index: str, sql: Sequence[str], known: Mapping[str, str]) -> list[str]:
    """The index lists each engine of ``known``, the map ``engine_dialect``, and names no other,
    by three rules on its text. A name that neither the map nor sqlglot has is seen only as code;
    in plain words it is for a reader."""
    lines = index.split("\n")
    out = []

    # each engine has one entry, written in one way
    starts = [i for i, line in enumerate(lines) if line.rstrip() == "## The engines"]
    if len(starts) != 1:
        return [f"{INDEX}: not one section 'The engines'"]
    ends = [i for i, line in enumerate(lines) if i > starts[0] and line.startswith("#")]
    entries = {
        i: name
        for i in range(starts[0], min([*ends, len(lines)]))
        if (name := _entry(lines[i], known))
    }
    times = Counter(entries.values())
    out += [
        f"{INDEX}: {times[name]} entries of {name}, not one" for name in known if times[name] != 1
    ]
    for i, name in entries.items():
        if not _is_right(lines[i], name):
            out.append(f"{INDEX}: the entry of {name} says more, or something else: {lines[i]!r}")

    # a known name stands nowhere else, in a link and a block too
    names = {*known, *known.values(), *(dialect.value for dialect in Dialects)} - {""}
    names = {name.lower() for name in names} - {*NAMES}
    for i, line in enumerate(lines):
        for word in re.findall(r"[A-Za-z0-9_]+", line):
            if word.lower() in names and word.lower() != entries.get(i):
                out.append(f"{INDEX}: {word} is named outside its entry: {line!r}")

    # what stands as code is a text that somebody has looked at
    in_block = False
    for i, line in enumerate(lines):
        if line.startswith("```"):
            in_block = not in_block
            continue
        if in_block:
            continue
        parts = line.split("`")
        if len(parts) % 2 == 0:
            out.append(f"{INDEX}: a backtick without another: {line!r}")
        for at, code in enumerate(parts[1::2]):
            if at == 0 and i in entries:
                continue
            if not code:
                out.append(f"{INDEX}: an empty code span: {line!r}")
            elif not (code in CODE or NUMBER.fullmatch(code) or any(code in x for x in sql)):
                out.append(
                    f"{INDEX}: `{code}` is no number and no part of the SQL of the pages; if it "
                    f"names no engine, add it to CODE of this test: {line!r}"
                )
    return out


def faults(pages: Mapping[str, str], site: str, known: Mapping[str, str]) -> list[str]:
    """What is wrong in the four pages, the navigation ``site`` and the list of engines."""
    if set(pages) != set(PAGES):
        return [f"{FOLDER} holds {sorted(pages)}, not {sorted(PAGES)}"]
    out = []
    statements = []
    for page, text in pages.items():
        sections, wrong = _read(text)
        out += [f"{page}: {fault}" for fault in wrong]
        out += _faults_of_names(page, text, pages)
        out += _faults_of_the_site(page, text)
        if page == INDEX:
            continue
        if sections[0].blocks:
            out.append(f"{page}: a block outside a statement")
        if sections[0].marks:
            out.append(f"{page}: a mark outside a statement: {sections[0].marks}")
        if f"]({INDEX})" not in text:
            out.append(f"{page}: no link to the index")
        statements += _statements(page.removesuffix(".md"), text)
    index = pages[INDEX]
    if any(kind != "bash" for section in _read(index)[0] for kind, _ in section.blocks):
        out.append(f"{INDEX}: SQL stands on the engine pages")
    for statement in statements:
        out += _faults_of_statement(statement)
    out += _faults_of_table(index, statements)
    sql = [text for statement in statements for text in statement.blocks("sql")]
    out += _faults_of_engines(index, sql, known)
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


def _known() -> Mapping[str, str]:
    return vocabulary.text_map("engine_dialect")


def test_the_pages_are_written_as_the_index_says() -> None:
    assert set(NAMES) == set(engines.ENGINES)
    assert len(ROWS) == 22
    found = faults(_pages(), _site(), _known())
    assert not found, "\n".join(found)


needs_pg = pytest.mark.skipif(not engines.PG_DSN, reason="FACT_PG_DSN is not set")


def _on(engine: str, *values: object, name: str) -> object:
    """A case on an engine. Those on PostgreSQL run on one worker: two of them can create a table
    of the same name, and one would wait for the other."""
    group = pytest.mark.xdist_group("engines_on_postgresql")
    marks = (needs_pg, group) if engine == engines.POSTGRES else ()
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
    result = _run(statement.engine, sql, setup)
    engines.check(statement.result or "", result, statement.where)


# the settings the first section of the index names; the row and its new result stand there
@pytest.mark.parametrize(("engine", "setting"), SETTINGS)
def test_a_setting_changes_the_row_the_index_names(engine: str, setting: str) -> None:
    pages = _pages()
    says = re.search(
        rf"`{re.escape(setting)}` makes row (\w+) (?:an (error)|return (\S+?))[.,]?\s", pages[INDEX]
    )
    assert says is not None
    (cells,) = [cells for cells in _table(pages[INDEX]) if cells[0] == says[1]]
    link = CELL.fullmatch(cells[2 + list(NAMES).index(engine)])
    assert link is not None
    (statement,) = [
        s for s in _statements(engine, pages[link["page"]]) if s.section.anchor == link["anchor"]
    ]
    *setup, sql = statement.sql
    result = engines.write(_run(engine, sql, [setting, *setup]), exponent=False)
    assert result.split()[0] == (says[2] or says[3])
    assert result != statement.result


# --- a page that is wrong is seen --------------------------------------------------------------

LITE, PG, DUCK = PAGES[1:]
UNMARKED = "\n## One more\n\n- In factmodel: not handled.\n"
TABLE_END = "\n\n## The engines"
EXAMPLE_ENGINES = {**{name: name for name in NAMES}, "bigquery": "bigquery"}
EXAMPLE_ENGINES |= {"mysql": "mysql", "oracle": "oracle", "mssql": "tsql"}
EXAMPLE_SITE = "nav:\n  - Guides:\n" + "".join(f"      - a: {FOLDER}/{page}\n" for page in PAGES)


def _example() -> dict[str, str]:
    """Four small pages with nothing wrong. The cases below change these and not the real ones,
    so an example of a real page can change, or a row be added, and no case is in the way. Their
    SQL is not run."""
    names = 'CREATE TABLE NameCase (Id INTEGER);\nSELECT "Id" FROM "NameCase"'
    own = {  # the heading, the words of the row, the SQL, and the result on each engine
        "1": (
            "Whole-number division",
            "Whole-number division, `1 / 2`",
            "SELECT 1 / 2",
            "0",
            "0",
            "0.5",
        ),
        "12a": (
            "Remainder by zero",
            "By zero, `7 % 0`",
            "SELECT 7 % 0",
            "NULL",
            "error 22012",
            "NULL",
        ),
        "5": ("Rounding", "Rounding", "SELECT 5", "5", "error 42883", "5"),
        "13a": ("Order", "Order", "SELECT 13", "NULL\n1\n2", "1\n2\nNULL", "1\n2\nNULL"),
        "14": ("NULL", "`NULL = NULL`: the same on the three", "SELECT NULL = NULL", *["NULL"] * 3),
        "17": ("Case", "The same letters: the same on the three", "SELECT 17", *["1"] * 3),
        "18": ("Names", "Names", names, *["no rows"] * 3),
        "21": ("Text", "Text", "SELECT 21", "1", "", "1"),
    }
    does = {
        "18": "the names ([D-048](../../decisions/D-048-postgresql-names-in-lower-case.md)).",
        "19": "a key ([modes](../../spec/VOCABULARY.md#access-modes), "
        "`tests/adapters/test_duckdb.py::test_duckdb_enforces_foreign_keys`).",
    }
    documented = "[Collation Support](https://www.postgresql.org/docs/16/collation.html)"
    pages = {f"{engine}.md": f"# {name}\n\nSee [it]({INDEX}).\n" for engine, name in NAMES.items()}
    table = [
        "| # | Difference | " + " | ".join(NAMES.values()) + " |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in (*ROWS, "21"):
        title, words, sql, *results = own.get(row, (f"Row {row}", f"Row {row}", "SELECT 1", *"111"))
        cells = []
        for engine, result in zip(NAMES, results, strict=True):
            what = does.get(row, "not handled.")
            if row in REWRITTEN[engine]:
                what = (
                    "`fact equivalence` divides, so it returns another result than the one shown."
                )
            mark = f"`{RUN}`" if result else f"`{DOCUMENTED}`, {documented}, read for PostgreSQL 16"
            shown = f"Result:\n\n```text\n{result}\n```\n\n" if result else ""
            pages[f"{engine}.md"] += (
                f"\n## {title}\n\nThe query {'fails' if 'error' in result else 'runs'}.\n\n"
                f"```sql\n{sql}\n```\n\n{shown}- Mark: {mark}\n- In factmodel: {what}\n"
            )
            text = result.replace("\n", "<br>") or DOCUMENTED
            cells.append(f"[{text}]({engine}.md#{title.lower().replace(' ', '-')})")
        table.append(f"| {row} | {words} | {' | '.join(cells)} |")
    entries = [
        f"- `{engine}`: [How {name} computes]({engine}.md)" for engine, name in NAMES.items()
    ]
    link = "[BigQuery adopters](../adopters/bigquery.md)"
    entries += [f"- `bigquery`: `{NOT_VERIFIED}`. How to set it up is in {link}."]
    entries += [f"- `{engine}`: `{NOT_VERIFIED}`" for engine in ("mysql", "oracle", "mssql")]
    pages[INDEX] = (
        "# The index\n\n## How to read it\n\nThe page says where it does.\n\n"
        "```bash\nuv run pytest\n```\n\n"
        "## The differences\n\n"
        + "\n".join(table)
        + f"{TABLE_END}\n\nThe engines.\n\n"
        + "\n".join(entries)
        + "\n"
    )
    return pages


def _faults_of_example(pages: Mapping[str, str]) -> list[str]:
    return faults(pages, EXAMPLE_SITE, EXAMPLE_ENGINES)


def test_the_example_has_no_fault() -> None:
    assert _faults_of_example(_example()) == []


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
    "a page with no link to the index": (PG, f"]({INDEX})", "](sqlite.md)", "no link to the index"),
    "an engine named twice": (
        INDEX,
        "- `mysql`: `not verified`\n",
        "- `mysql`: `not verified`\n- `mysql`: `not verified`\n",
        "2 entries of mysql",
    ),
    "not handled beside a command": (
        PG,
        "- In factmodel: not handled.",
        "- In factmodel: not handled by `fact check`.",
        "'not handled' alone",
    ),
    "a cell with a code span": (INDEX, f"[0.5]({DUCK}", f"[`0.5`]({DUCK}", "row 1:"),
    "a cell with a space too many": (INDEX, f"[0.5]({DUCK}", f"[0.5  ]({DUCK}", "row 1:"),
    "a cell with a line end as a break": (
        INDEX,
        f"[1<br>2<br>NULL]({PG}",
        f"[1&#10;2&#10;NULL]({PG}",
        "row 13a:",
    ),
    "a cell in bold": (INDEX, f"[0.5]({DUCK}", f"[**0.5**]({DUCK}", "row 1:"),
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
    "a quote that is not in the SQL": (INDEX, "`7 % 0`", "`8 % 0`", "`8 % 0` is no number"),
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
    "a heading in a statement": (
        PG,
        "\nThe query fails.\n",
        "\nThe query fails.\n\n### More\n",
        "the parts are",
    ),
    "the same where it is not": (
        INDEX,
        "| Row 7 |",
        "| Row 7, the same on the three |",
        "row 7:",
    ),
    "SQL after a block that ends with a space": (
        INDEX,
        "uv run pytest\n```\n",
        "uv run pytest\n``` \n\n```sql\nSELECT 1\n```\n",
        "a block with '``` ' in it",
    ),
    "SQL after a block that ends with more marks": (
        INDEX,
        "uv run pytest\n```\n",
        "uv run pytest\n````\n\n```sql\nSELECT 1\n```\n",
        "a block with '````' in it",
    ),
    "a heading written with a line under it": (
        PG,
        "\nThe query fails.\n",
        "\nMore\n===\n\nThe query fails.\n",
        "other headings",
    ),
    "SQL in the index": (
        INDEX,
        TABLE_END,
        f"\n\n```sql\nSELECT 1\n```{TABLE_END}",
        "SQL stands on",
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
    "documented with a link that is none": (PG, "Collation Support]", "Collation\\]", "no mark"),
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
    texts = {**_example(), "mkdocs.yml": EXAMPLE_SITE}
    assert old in texts[page]
    texts[page] = texts[page].replace(old, new, 1)
    site = texts.pop("mkdocs.yml")
    assert any(said in fault for fault in faults(texts, site, EXAMPLE_ENGINES))


def test_one_of_the_rows_that_no_test_runs_is_seen() -> None:
    """Also when the page and the index agree, and when the index has one row more."""
    pages = _example()
    mark = "`documented`, [Functions](https://www.postgresql.org/docs/16/), read for PostgreSQL 16"
    pages[PG] = pages[PG].replace(
        "Result:\n\n```text\nerror 42883\n```\n\n- Mark: `run`", f"- Mark: {mark}"
    )
    pages[INDEX] = pages[INDEX].replace(f"[error 42883]({PG}", f"[documented]({PG}")
    assert _faults_of_example(pages) == [
        f"{INDEX}, row 5: the statement of {engines.POSTGRES} is not marked run"
    ]


@pytest.mark.parametrize("change", ["one more", "one less"])
def test_the_folder_holds_the_pages_and_nothing_else(change: str) -> None:
    pages = _example()
    if change == "one more":
        pages["mysql.md"] = pages[PG]
    else:
        del pages[PG]
    (fault,) = _faults_of_example(pages)
    assert fault.startswith(f"{FOLDER} holds")


def test_an_engine_added_to_the_vocabulary_is_asked_for() -> None:
    assert faults(_example(), EXAMPLE_SITE, {**EXAMPLE_ENGINES, "exasol": "exasol"}) == [
        f"{INDEX}: 0 entries of exasol, not one"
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


@pytest.mark.parametrize("value", ["a|b", "a\nb", "a\n", "a\u2028b", "a<br>b"])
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
    assert engines.write([(value, None)], exponent=False) == f"{text}, NULL"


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
        _run(engine, sql)


VISITS = "CREATE TABLE visits (visits INTEGER, name VARCHAR(20))"
CHANGES = {  # what a statement returns, as a page writes it
    "INSERT INTO visits VALUES (7, 'x'), (8, 'y') RETURNING visits": "7\n8",
    "INSERT INTO visits VALUES (7, 'returning')": "no rows",
    "UPDATE visits SET visits = 1": "no rows",
    "UPDATE visits SET visits = 1 RETURNING visits": "no rows",
    "DELETE FROM visits": "no rows",
    "CREATE TABLE t3 AS SELECT 1 AS a": "no rows",
    "CREATE VIEW t3 AS SELECT 1 AS a": "no rows",
    "ALTER TABLE visits ADD COLUMN a INTEGER": "no rows",
    "DROP TABLE visits": "no rows",
    'SELECT 7 AS "Count"': "7",
    "VALUES (7)": "7",
    "INSERT INTO visits VALUES (7, 'x') RETURNING CAST(1 AS BIGINT) AS \"Count\"": "1",
}
QUOTED = {  # for DuckDB and PostgreSQL; SQLite has no text between dollar signs
    "INSERT INTO visits VALUES (7, $tag$ returning $tag$)": "no rows",
    "INSERT INTO visits (visits) SELECT 7 AS returning": "no rows",
}
ON_DUCKDB = {"INSERT INTO visits VALUES (7, $$O'Neil$$) RETURNING visits AS 'Count'": "7"}


@pytest.mark.parametrize(
    ("engine", "sql", "text"),
    [
        _on(engine, engine, sql, text, name=sql)
        for engine, cases in (
            (engines.SQLITE, CHANGES),
            (engines.POSTGRES, CHANGES | QUOTED),
            (engines.DUCKDB, CHANGES | QUOTED | ON_DUCKDB),
        )
        for sql, text in cases.items()
    ],
)
def test_a_statement_that_changes_rows_returns_those_it_names(
    engine: str, sql: str, text: str
) -> None:
    """The number of changed rows that DuckDB returns is no result."""
    assert engines.write(_run(engine, sql, [VISITS])) == text
    assert engines.write(engines.run(engine, sql, [VISITS])) == text


@pytest.mark.parametrize(
    ("engine", "sql"),
    [
        (engines.DUCKDB, "EXECUTE p"),
        (engines.DUCKDB, "PRAGMA version"),
        (engines.DUCKDB, "SHOW ALL"),
        (engines.DUCKDB, "SET threads = 1"),
        (engines.DUCKDB, "COPY visits TO 'a.csv'"),
        (engines.DUCKDB, "CREATE INDEX i ON visits (visits)"),
        (engines.DUCKDB, "SELEC 1"),
        (engines.SQLITE, "PRAGMA user_version"),
        (engines.SQLITE, "CREATE INDEX i ON visits (visits)"),
        (engines.SQLITE, 'CREATE INDEX "view" ON visits (visits)'),
        _on(
            engines.POSTGRES,
            engines.POSTGRES,
            "WITH s AS (SELECT 1 AS n) MERGE INTO visits USING s ON visits = n "
            "WHEN MATCHED THEN DELETE",
            name="merge",
        ),
    ],
)
def test_a_statement_of_another_kind_is_no_example(engine: str, sql: str) -> None:
    setup = [VISITS]
    if engine == engines.DUCKDB:
        setup.append("PREPARE p AS INSERT INTO visits VALUES (9, 'p')")
    with pytest.raises(engines.NotOneStatement, match="is not known"):
        _run(engine, sql, setup)


@pytest.mark.parametrize(
    "sql",
    ["/* a */ COMMIT", "SELECT 1; COMMIT", "SELECT 1 -- a", "SELECT 1;", "", "SELECT 'a"],
)
def test_only_one_statement_is_run(sql: str) -> None:
    for statements in ((sql, []), ("SELECT 1", [sql])):
        with pytest.raises(engines.NotOneStatement):
            _run(engines.SQLITE, *statements)


@pytest.mark.parametrize(
    "sql",
    [
        "COMMIT",
        " end",
        "BEGIN",
        "ROLLBACK",
        "SAVEPOINT a",
        "START TRANSACTION",
        "PREPARE TRANSACTION 'a'",
        "prepare transaction'a'",
    ],
)
def test_no_page_leaves_the_transaction_of_postgresql(sql: str) -> None:
    """It holds what a page creates, so that nothing stays in the database of the tests."""
    with pytest.raises(engines.NotOneStatement, match="one transaction"):
        engines.one_statement(engines.POSTGRES, sql)


TRIGGER = (
    "CREATE TRIGGER t AFTER INSERT ON visits BEGIN\n"
    "  UPDATE visits SET visits = CASE WHEN visits > 1 THEN 9 END;\n"
    "  DELETE FROM visits WHERE visits IS NULL;\nEND"
)


def test_a_semicolon_inside_a_statement_does_not_end_it() -> None:
    insert = "INSERT INTO visits VALUES (7, 'a;\nb')"
    last = "SELECT visits FROM visits"
    setup = [VISITS, TRIGGER, insert]
    text = ";\n".join([*setup, last])
    assert engines.statements(engines.SQLITE, text) == [*setup, last]
    assert engines.statements(engines.SQLITE, f"{text};\n") == [*setup, last]
    assert engines.write(_run(engines.SQLITE, last, setup)) == "9"
    # a trigger of the other two has no END, so what follows is a statement of its own
    trigger = "CREATE TRIGGER t AFTER INSERT ON visits FOR EACH ROW EXECUTE FUNCTION f()"
    for engine in (engines.POSTGRES, engines.DUCKDB):
        assert engines.statements(engine, f"{trigger};\nEND;\nSELECT 1") == [
            trigger,
            "END",
            "SELECT 1",
        ]


@needs_pg
@pytest.mark.xdist_group("engines_on_postgresql")
@pytest.mark.parametrize(
    "setup",
    [
        ["DO $$ BEGIN\n  NULL;\nEND $$"],
        [
            "CREATE FUNCTION engines_f (a INTEGER) RETURNS INTEGER LANGUAGE sql BEGIN ATOMIC\n"
            "  SELECT CASE WHEN a > 1 THEN 9 END;\n  SELECT a * 2;\nEND",
            "SELECT engines_f(4)",
        ],
        [
            VISITS,
            "CREATE RULE engines_r AS ON DELETE TO visits DO ALSO (\n  SELECT 1;\n  SELECT 2)",
        ],
        ['CREATE TABLE "commit" (id INTEGER)', 'SELECT 1 FROM "commit" a JOIN "commit" ON true'],
        ["CREATE TEMP TABLE visits (a INTEGER) ON COMMIT PRESERVE ROWS", "LOCK TABLE visits"],
        ["SET LOCAL search_path = public", "SET CONSTRAINTS ALL DEFERRED"],
        ["PREPARE transaction AS SELECT 1", "EXECUTE transaction"],
        [VISITS, "PREPARE p AS INSERT INTO visits VALUES ($1,$2)", "EXECUTE p (7, 'a')"],
        ["CREATE PROCEDURE engines_q () BEGIN ATOMIC END", "CALL engines_q()"],
        ["CREATE FUNCTION engines_f (atomic INTEGER) RETURNS INTEGER LANGUAGE sql AS 'SELECT 1'"],
    ],
)
def test_a_setup_of_postgresql_can_be_of_any_other_kind(setup: list[str]) -> None:
    text = ";\n".join([*setup, "SELECT 1"])
    assert engines.statements(engines.POSTGRES, text) == [*setup, "SELECT 1"]
    assert _run(engines.POSTGRES, "SELECT 1", setup) == [(1,)]


@pytest.mark.parametrize("engine", [_on(engine, engine, name="parentheses") for engine in NAMES])
def test_a_parenthesis_does_not_hide_the_end_of_a_statement(engine: str) -> None:
    last = "SELECT name FROM visits"
    for wrong in ("INSERT INTO visits VALUES (7, 'x'", "CREATE TABLE t3 (a INTEGER"):
        text = ";\n".join([VISITS, wrong, last])
        assert engines.statements(engine, text) == [VISITS, wrong, last]
        with pytest.raises(engines.SetupFailed):
            _run(engine, last, [VISITS, wrong])
    quoted = {"'('": "(", "'BEGIN'": "BEGIN"}
    if engine != engines.SQLITE:
        quoted |= {"$$($$": "(", "$$;$$": ";"}
    if engine == engines.POSTGRES:
        quoted |= {"E'('": "(", "U&'('": "("}
    for text, value in quoted.items():
        insert = f"INSERT INTO visits VALUES (7, {text})"
        assert engines.statements(engine, f"{insert};\n{last}") == [insert, last]
        assert _run(engine, last, [VISITS, insert]) == [(value,)]


def test_a_trigger_can_name_a_column_as_a_word_of_its_body() -> None:
    setup = [
        "CREATE TABLE spans (begin INTEGER, end INTEGER)",
        "CREATE TRIGGER t AFTER INSERT ON spans WHEN new.begin > 0 BEGIN\n"
        "  UPDATE spans SET end = begin + 1;\n  UPDATE spans SET begin = 5;\nEND",
        "INSERT INTO spans VALUES (1, 0)",
    ]
    last = "SELECT begin, end FROM spans"
    assert engines.statements(engines.SQLITE, ";\n".join([*setup, last])) == [*setup, last]
    assert _run(engines.SQLITE, last, setup) == [(5, 2)]


def test_a_body_that_is_not_closed_is_refused() -> None:
    text = "CREATE TRIGGER t AFTER INSERT ON visits BEGIN\n  SELECT 1;\nSELECT 2"
    assert engines.statements(engines.SQLITE, text) == [text]
    with pytest.raises(engines.NotOneStatement, match="is not known"):
        _run(engines.SQLITE, text, [VISITS])


@needs_pg
@pytest.mark.xdist_group("engines_on_postgresql")
def test_a_query_can_stand_in_the_setup_too() -> None:
    view = "CREATE OR REPLACE VIEW engines_v AS SELECT 1 AS a"
    query = "SELECT * FROM engines_v"
    assert _run(engines.POSTGRES, query, [view, query, f"{view}, 2 AS b"]) == [(1, 2)]
    assert _run(engines.POSTGRES, "SELECT $1") == engines.Failed("42P02")


@needs_pg
@pytest.mark.xdist_group("engines_on_postgresql")
def test_a_text_cannot_hide_a_commit() -> None:
    """A setting can change what stands in quotes, and then PostgreSQL itself refuses the text."""
    setting = "SET standard_conforming_strings = off"
    hidden = "SELECT '\\'' ; COMMIT; --'"
    engines.one_statement(engines.POSTGRES, hidden)
    assert _run(engines.POSTGRES, hidden, [setting]) == engines.Failed("42601")
    with pytest.raises(engines.SetupFailed, match="multiple commands"):
        _run(engines.POSTGRES, "SELECT 1", [setting, hidden])


# page, what stands there, what a person may write instead
RIGHT: dict[str, tuple[str, str, str]] = {
    "a last semicolon": (PG, 'SELECT "Id" FROM "NameCase"', 'SELECT "Id" FROM "NameCase";'),
    "words on two lines": (PG, "\nThe query fails.\n", "\nThe query\nfails.\n"),
    "a list": (PG, "\nThe query fails.\n", "\nThe query fails:\n\n- `a || b`\n- 1 < 2\n"),
    "a space at the end": (PG, "Result:\n", "Result: \n"),
    "a space after a heading": (INDEX, "\n## The engines\n", "\n## The engines \n"),
    "a table with its sides": (INDEX, "| --- | --- |", "| :-- | --: |"),
    "another number for the last row": (INDEX, "\n| 21 | ", "\n| 22 | "),
    "a mark in the words of the index": (
        INDEX,
        "\nThe page says where it does.\n",
        "\nMark `not verified` is for no PostgreSQL server.\n\n- `inf`: infinity\n",
    ),
    "a link with parentheses": (PG, "docs/16/collation.html", "docs/16/collation_(a).html"),
    "a path at the end": (INDEX, "says where it does.", "says where. See tests/engines.py."),
    "a folder of tests": (PG, "\nThe query fails.\n", "\nThe query fails. See `tests/docs/`.\n"),
}


@pytest.mark.parametrize("name", RIGHT)
def test_a_page_written_a_little_differently_is_right(name: str) -> None:
    page, old, new = RIGHT[name]
    pages = _example()
    assert old in pages[page]
    # the SQL of a row is the same on the three pages
    for each in pages if "SELECT" in old else [page]:
        pages[each] = pages[each].replace(old, new)
    assert _faults_of_example(pages) == []


def test_a_mark_in_a_text_is_no_end_of_a_statement() -> None:
    for engine in NAMES:
        engines.one_statement(engine, "SELECT 'a;b' = 'a--b', '/* it''s; */', \"x;y\"")
    engines.one_statement(engines.DUCKDB, "SELECT $$it's; --$$, $a$/*$a$")


@pytest.mark.parametrize("engine", [_on(engine, engine, name="setup") for engine in NAMES])
def test_a_setup_that_fails_is_no_result(engine: str) -> None:
    setup = ["CREATE TABLE engines_s (i INTEGER)", "SELECT nothing FROM engines_s"]
    with pytest.raises(engines.SetupFailed, match="SELECT nothing"):
        engines.run(engine, "SELECT 1", setup)


LATE = [  # it fails on a later row, which a driver reads only when it is asked for
    (
        engines.SQLITE,
        "SELECT json_extract(column1, '$.n') FROM (VALUES ('{\"n\":1}'), ('bad'))",
        "malformed JSON",
    ),
    (engines.SQLITE, "SELECT abs(1) UNION ALL SELECT abs(-9223372036854775808)", "overflow"),
    (
        engines.DUCKDB,
        "SELECT CASE WHEN i = 4999999 THEN error('late') ELSE 'a' END FROM range(5000000) t(i)",
        "late",
    ),
]


@pytest.mark.parametrize(("engine", "sql", "says"), LATE)
def test_a_setup_that_fails_on_a_later_row_is_no_result(engine: str, sql: str, says: str) -> None:
    assert isinstance(engines.run(engine, sql), engines.Failed)
    with pytest.raises(engines.SetupFailed, match=says):
        engines.run(engine, "SELECT 1", [sql])


MARKED = ["'a  '", "'`column`'", "'*value*'", "'__a__'", "'a\\*b'", "'[a](b)'", "'&amp;'"]


@pytest.mark.parametrize("result", MARKED)
def test_a_cell_shows_each_character_of_a_result(result: str) -> None:
    def with_cell(cell: str) -> dict[str, str]:
        pages = _example()
        pages[LITE] = pages[LITE].replace("SELECT 21", f"SELECT {result}")
        head, last = pages[LITE].split("## Text\n")
        pages[LITE] = f"{head}## Text\n" + last.replace("text\n1\n", f"text\n{result}\n")
        for page in (PG, DUCK):
            pages[page] = pages[page].replace("SELECT 21", f"SELECT {result}")
        pages[INDEX] = pages[INDEX].replace(f"[1]({LITE}#text)", f"[{cell}]({LITE}#text)")
        assert cell in pages[INDEX]
        return pages

    found = _faults_of_example(with_cell(result))
    # the site shows a link in a link as it is written, and GitHub as a link to a file
    assert any("row 21:" in fault or "no file b" in fault for fault in found), found
    escaped = re.sub(r"[\\`*_\[\]&]", lambda m: f"&#{ord(m[0])};", result)
    escaped = escaped.replace("  ", "&nbsp;&nbsp;")
    assert _faults_of_example(with_cell(escaped)) == []


# what is put before the differences of the index, and what is said
OUTSIDE = {
    "- Engine: `mariadb` (`not verified`)": "`mariadb` is no number",
    "- `mariadb` 11.4: 0.5 for `1 / 2`": "`mariadb` is no number",
    "- Engine: ``mariadb`` (`not verified`)": "an empty code span",
    "The key `postgres` is a name.": "`postgres` is no number",
    "A ` alone.": "a backtick without another",
    "Spark is not run.": "Spark is named",
    "It is like tsql, more or less.": "tsql is named",
    "| a | MySQL |": "MySQL is named",
    "See [it](https://example.org/oracle).": "oracle is named",
    "```bash\nmysql -e 'SELECT 1'\n```": "mysql is named",
    "- `mysql`: `not verified`": "mysql is named",
    "`1.` is a number": "`1.` is no number",
    "`- 1` is a number": "`- 1` is no number",
}


@pytest.mark.parametrize("text", OUTSIDE)
def test_an_engine_outside_the_list_is_seen(text: str) -> None:
    pages = _example()
    before = "\n## The differences\n"
    pages[INDEX] = pages[INDEX].replace(before, f"\n{text}\n{before}")
    found = _faults_of_example(pages)
    assert any(OUTSIDE[text] in fault for fault in found), found


# an entry of the example, what stands in its place, and what is said
IN_THE_LIST = [
    ("- `mysql`: `not verified`", "- `mysql`: `not verified`, 0.5 for `1 / 2`", "of mysql says"),
    ("- `mysql`: `not verified`", "- `mysql`: `not verified`, returns 0.5", "of mysql says"),
    ("- `mysql`: `not verified`", "- `mysql`:`not verified`", "of mysql says"),
    ("- `mysql`: `not verified`", "- `mysql`: 0", "of mysql says"),
    ("- `mysql`: `not verified`", "* `mysql`: `not verified`", "0 entries of mysql"),
    ("- `mysql`: `not verified`", "- `MySQL`: `not verified`", "0 entries of mysql"),
    ("- `oracle`: `not verified`", "", "0 entries of oracle"),
    ("- `oracle`: `not verified`", "- `exasol`: `not verified`", "exasol is named"),
    ("- `oracle`: `not verified`", "- `oracle`: `not verified`\n- `db2`: 1", "`db2` is no"),
    ("(sqlite.md)\n", "(sqlite.md) returns 0.5\n", "of sqlite says"),
    ("](sqlite.md)\n", "](duckdb.md)\n", "of sqlite says"),
    ("How to set it up is in", "It returns 0.5, see", "of bigquery says"),
    ("How to set it up is in", "It is fast. See", "of bigquery says"),
    (". How to set it up is in [BigQuery adopters](../adopters/bigquery.md).", "", "of bigquery"),
    ("(../adopters/bigquery.md).", "(README.md).", "of bigquery says"),
    ("[BigQuery adopters]", "BigQuery adopters]", "of bigquery says"),
    ("[BigQuery adopters]", "\\[BigQuery adopters]", "of bigquery says"),
    ("[BigQuery adopters]", "[BigQuery adopters 2]", "of bigquery says"),
    ("[BigQuery adopters]", "[It is slow. BigQuery adopters]", "of bigquery says"),
    ("[How SQLite computes]", "[How SQLite computes\\]", "of sqlite says"),
    ("\n## The engines\n", "\n## Engines\n", "not one section"),
    ("\n- `mysql`:", "\n## More\n\n- `mysql`:", "0 entries of mysql"),
]


@pytest.mark.parametrize(("old", "new", "said"), IN_THE_LIST)
def test_an_entry_has_one_form(old: str, new: str, said: str) -> None:
    pages = _example()
    head, entries = pages[INDEX].split("| 21 |")
    assert old in entries
    pages[INDEX] = f"{head}| 21 |{entries.replace(old, new, 1)}"
    found = _faults_of_example(pages)
    assert any(said in fault for fault in found), found


# a second mark in the words of a statement, or one that no line of the page may hold
MARK_LINES = [
    "1. Mark: `not verified`",
    "* **Mark**: `not verified`",
    "Mark: `run`",
    "> mark : `documented`",
    "It ends with a question mark: no.",
    "#### The mark:",
    "MARK (**):",
]


@pytest.mark.parametrize("line", MARK_LINES)
def test_a_second_mark_is_seen_in_any_form(line: str) -> None:
    pages = _example()
    pages[PG] = pages[PG].replace("\nThe query fails.\n", f"\nThe query fails.\n\n{line}\n", 1)
    found = _faults_of_example(pages)
    assert any("postgres.md, " in fault and "not one mark" in fault for fault in found), found


@pytest.mark.parametrize("line", ["- Mark: `run`", "1. Mark: `run`"])
def test_a_mark_before_the_first_statement_is_seen(line: str) -> None:
    pages = _example()
    pages[PG] = pages[PG].replace("\n## ", f"\n{line}\n\n## ", 1)
    assert any("a mark outside a statement" in fault for fault in _faults_of_example(pages))


def test_a_heading_that_says_a_mark_is_seen() -> None:
    pages = _example()
    pages[PG] = pages[PG].replace("\n## Rounding\n", "\n## Mark: `run`\n", 1)
    assert any("not one mark: ['## Mark" in fault for fault in _faults_of_example(pages))


@pytest.mark.parametrize(
    "line",
    [
        "Marks: see the index.",
        "Remark: it is so.",
        "Marked as run.",
        "The mark is run.",
        "Mark (`run`): x",
    ],
)
def test_words_that_say_no_mark_are_right(line: str) -> None:
    pages = _example()
    pages[PG] = pages[PG].replace("\nThe query fails.\n", f"\nThe query fails.\n\n{line}\n", 1)
    assert _faults_of_example(pages) == []


@pytest.mark.parametrize(
    "words", [r"Text and a number, 7 \|\| 0", r"By zero, `7 % 0` \| more", "`SELECT`: `0.5`, `-1`"]
)
def test_the_words_of_a_row_can_hold_a_bar_or_a_number(words: str) -> None:
    pages = _example()
    pages[INDEX] = pages[INDEX].replace("| By zero, `7 % 0` |", f"| {words} |")
    assert words in pages[INDEX]
    assert _faults_of_example(pages) == []


@pytest.mark.parametrize(
    ("sql", "text"),
    [
        ("CREATE TABLE t3 (a INTEGER PRIMARY KEY) WITHOUT ROWID", "no rows"),
        ("REPLACE INTO visits VALUES (7, 'x') RETURNING visits", "7"),
        ("CREATE TEMP VIEW t3 AS SELECT 1", "no rows"),
        ("CREATE VIRTUAL TABLE t3 USING fts5 (a)", "no rows"),
        ("WITH merge AS (SELECT 7 AS n), b (n) AS (SELECT 8) SELECT n FROM merge", "7"),
        ("UPDATE OR IGNORE visits SET visits = 1", "no rows"),
        ("WITH a (n) AS (VALUES (7)) VALUES (1), (2)", "1\n2"),
    ],
)
def test_a_statement_that_only_sqlite_has_is_run(sql: str, text: str) -> None:
    assert engines.write(_run(engines.SQLITE, sql, [VISITS])) == text


def test_the_sql_of_an_example_that_is_not_run_is_not_read() -> None:
    pages = _example()
    pages[PG] = pages[PG].replace("SELECT 21", "SELECT $$O'Neil$$ -- a")
    pages[LITE] = pages[LITE].replace("SELECT 21", "SELECT $$O'Neil$$ -- a")
    pages[DUCK] = pages[DUCK].replace("SELECT 21", "SELECT $$O'Neil$$ -- a")
    found = _faults_of_example(pages)
    assert found
    assert not [fault for fault in found if fault.startswith(PG)]


def test_the_helper_runs_a_query_with_a_comment() -> None:
    assert engines.run(engines.SQLITE, "SELECT 1 /* a; b */ -- c") == [(1,)]
    assert engines.run(engines.DUCKDB, "SELECT $$a;b$$ -- c") == [("a;b",)]


def test_a_page_is_read_with_the_extensions_of_the_site() -> None:
    assert 'class="admonition note"' in _on_the_site("!!! note\n    Text.")[0]


DEFERRED = [
    "CREATE TABLE engines_p (id INTEGER PRIMARY KEY)",
    "CREATE TABLE engines_c (p INTEGER REFERENCES engines_p (id) DEFERRABLE INITIALLY DEFERRED)",
    "INSERT INTO engines_c VALUES (1)",
]


@pytest.mark.parametrize(
    "engine", [_on(e, e, name="deferred") for e in (engines.SQLITE, engines.POSTGRES)]
)
def test_a_constraint_that_waits_for_the_commit_is_checked(engine: str) -> None:
    before = ["PRAGMA foreign_keys=ON"] if engine == engines.SQLITE else []
    code = "IntegrityError" if engine == engines.SQLITE else "23503"
    assert engines.run(engine, DEFERRED[-1], [*before, *DEFERRED[:-1]]) == engines.Failed(code)
    with pytest.raises(engines.SetupFailed, match="INSERT"):
        engines.run(engine, "SELECT 1", [*before, *DEFERRED])
    if engine == engines.POSTGRES:
        later = "DO $$ BEGIN SET CONSTRAINTS ALL DEFERRED; END $$"
        assert engines.run(engine, DEFERRED[-1], [*DEFERRED[:-1], later]) == engines.Failed(code)


OPEN = {  # a transaction that the setup leaves open, and that cannot be committed
    engines.SQLITE: ["PRAGMA foreign_keys=ON", *DEFERRED[:-1], "BEGIN", DEFERRED[-1]],
    engines.DUCKDB: [
        "CREATE TABLE u (a INTEGER)",
        "INSERT INTO u VALUES (2)",
        "BEGIN",
        "INSERT INTO u VALUES (2)",
        "ALTER TABLE u ADD PRIMARY KEY (a)",
    ],
}


@pytest.mark.parametrize("engine", OPEN)
def test_a_transaction_of_a_setup_is_committed(engine: str) -> None:
    with pytest.raises(engines.SetupFailed, match="constraint"):
        _run(engine, "SELECT 1", OPEN[engine])
    setup = [VISITS, "BEGIN", "INSERT INTO visits VALUES (7, 'x')", "COMMIT", "BEGIN"]
    assert _run(engine, "SELECT visits FROM visits", setup) == [(7,)]
    setup = [VISITS, "BEGIN", "INSERT INTO visits VALUES (7, 'x')", "ROLLBACK"]
    assert _run(engine, "SELECT visits FROM visits", setup) == []


def test_a_missing_table_is_not_a_variable_of_python() -> None:
    result = engines.run(engines.DUCKDB, "SELECT * FROM setup")
    assert result == engines.Failed("CatalogException")


def test_a_row_beyond_the_22_may_be_the_same_on_the_three() -> None:
    pages = _example()
    more = (
        "\n## One more\n\nIt is a sum.\n\n```sql\nSELECT 1 + 1\n```\n\nResult:\n\n```text\n2\n```\n"
    )
    more += "\n- Mark: `run`\n- In factmodel: not handled.\n"
    cells = " | ".join(f"[2]({page}#one-more)" for page in PAGES[1:])
    for page in PAGES[1:]:
        pages[page] += more
    row = f"\n| 22 | `1 + 1`: the same on the three | {cells} |"
    pages[INDEX] = pages[INDEX].replace(TABLE_END, row + TABLE_END)
    assert _faults_of_example(pages) == []
