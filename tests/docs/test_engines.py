"""The pages ``docs/engines/``: what they say an engine returns is what it returns.

An engine page holds one statement under each ``##`` heading: what the engine does, its SQL in a
``sql`` block (setup statements first, each ended by ``;`` at the end of a line), its result in a
``text`` block after ``Result:``, one line ``- Mark:`` and one line ``- In factmodel:``. The index
compares the statements in one table; it has three sections, and engines that no test runs are
named only in the list of the last one. The words of a page are for a reader to check.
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
from sqlglot import exp
from sqlglot.dialects.dialect import Dialects
from sqlglot.tokens import Tokenizer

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
IS_DOCUMENTED = re.compile(
    rf"`{DOCUMENTED}`, \[[^\]]+\]\(https://{TARGET}\), read for [^`]*\d[^`]*"
)
ENTRY = re.compile(r"- `(\w+)`: (.+)")
# The forms of an entry for an engine: names as code, alone or before a colon, a dash or the mark
# `not verified`; that mark before names as code; a list item with a label of up to three words
# before the mark. A name in plain words is for a reader, as all words are.
SPANS = r"`[^`]+`(?:(?:[,;/]| and|, and| or|, or| /| &) ?`[^`]+`)*"
AS_CODE = re.compile(
    rf"({SPANS})(?: \([^)]*\))?(?:\W*|\s*[:=(\u2013\u2014-].*|[^`]{{0,20}}`{NOT_VERIFIED}`.*)"
)
LABEL = r"[\w.+-]+(?: [\w.+-]+){0,2}"
AS_LABEL = re.compile(
    rf"- ({LABEL}(?:(?:[,;/]| and|, and| or|, or| /| &) ?{LABEL})*)(?: \([^)]*\))?"
    rf"(?:\s*[:=(,\u2013\u2014-]\s*`?(?i:{NOT_VERIFIED})\b| `{NOT_VERIFIED}`).*"
)
LOCAL = {name.lower() for pair in NAMES.items() for name in pair}
# with one of these a label is no name
GENERAL = {"the", "a", "an", "mark", "marks", "engine", "engines", "row", "rows", "statement"}
GENERAL |= {"statements", "other", "others", "else", "rest", "are", "it", "nothing", "see", "is"}
# what a line of the index can explain as code, beside the SQL of the pages, a command of factmodel,
# a file of the repository and a class of an error; add a name here when it is no engine
EXPLAINED = {RUN, DOCUMENTED, NOT_VERIFIED, "error", "true", "false", "inf", "nan", "no rows"}
EXPLAINED |= {*("sqlite3", "psycopg", "uv", "pytest", "python", "docker compose", "sqlstate")}
EXPLAINED |= {"fact_pg_dsn", "nulls first", "nulls last", "<br>", "|"}
EXPLAINED_FORMS = r"fact [a-z].*|error \w+|\w+(Error|Exception)|-?\d[\d.]*|'.*'"
EXPLAINED |= {name.lower() for name in (*exp.FUNCTION_BY_NAME, *Tokenizer.KEYWORDS)}
# settings that change a row
SETTINGS = [
    (engines.SQLITE, "PRAGMA foreign_keys=ON"),
    (engines.SQLITE, "PRAGMA case_sensitive_like=ON"),
    (engines.DUCKDB, "SET integer_division=true"),
]
FENCE = re.compile(r"[\s>*+-]*(```|~~~)")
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
    for line in map(str.rstrip, text.splitlines()):
        if language is not None:
            if line == "```":
                sections[-1].blocks.append((language, "\n".join(block)))
                sections[-1].shape += {"sql": "S", "text": "T"}.get(language, "?")
                language = None
            else:
                block.append(line)
                if FENCE.match(line):  # GitHub may end the block here, where the site does not
                    wrong.append(f"a block with {line!r} in it")
        elif FENCE.match(line):
            language, block = line.removeprefix("```"), []
            if line not in ("```sql", "```text", "```bash"):
                wrong.append(f"a block that begins with {line!r}")
        elif line.startswith("## "):
            sections.append(Section(line[3:].strip(), next(ids, ""), [], []))
        else:
            sections[-1].lines.append(line)
            sections[-1].shape += _kind(line)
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
        if page == INDEX and section.title == "The engines":
            entries = [line for line in section.lines if ENTRY.fullmatch(line)]
            if part.count("<li") != len(entries):
                out.append(f"{page}: the site shows other engines")
    return out


def _run(engine: str, sql: str, setup: Sequence[str] = ()) -> engines.Result:
    """A statement of a page, which is one statement and commits nothing."""
    for statement in (*setup, sql):
        engines.one_statement(statement)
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
    return "\n".join(row.replace("\xa0", " ") for row in rows)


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
                compared.add(tuple(statement.sql))
        if len(compared) > 1:
            out.append(f"{where}: the engines do not run the same SQL")
        # what the row quotes is a part of the SQL it compares
        for span in re.findall(r"`([^`]+)`", cells[0]):
            in_sql = any(span in "\n".join(sql) for sql in compared)
            if compared and not in_sql and span.lower() not in EXPLAINED:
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
    lines = [line for line in section.lines if line]
    while lines and not ENTRY.fullmatch(lines[0]):  # what the list is, in words
        del lines[0]
    named = [m.groups() for line in lines if (m := ENTRY.fullmatch(line))]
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


def _entries(index: str) -> list[str]:
    """The lines of the list of engines."""
    sections = [section for section in _read(index)[0] if section.title == "The engines"]
    return [line for section in sections for line in section.lines if ENTRY.fullmatch(line)]


def _faults_of_other_engines(page: str, text: str, known: set[str]) -> list[str]:
    """An engine that no test runs is named in the list of the index and nowhere else, so that no
    words give a result for it. The names are those of the vocabulary and of sqlglot, without
    three that are words of plain English."""
    names = {*known, *(dialect.value for dialect in Dialects), "sql server", "ms sql"}
    names -= {*NAMES, "", "drill", "fabric", "materialize"}
    engine = re.compile(rf"\b(?:{'|'.join(map(re.escape, sorted(names)))})\b", re.IGNORECASE)

    def count(source: str) -> Counter[str]:
        shown = re.sub(r"<[^>]*>", "", _on_the_site(source)[0].replace("<br", " <br"))
        return Counter(engine.findall(" ".join(html.unescape(shown).split())))

    more = count(text) - count("\n".join(_entries(text) if page == INDEX else []))
    return [f"{page}: {name} is named outside the list of engines" for name in more]


def _faults_of_other_entries(index: str, sql: str) -> list[str]:
    """No line outside the list has the form of an entry, whatever name it gives. ``sql`` is the
    SQL of the pages: its words can be explained in the index."""
    explained = EXPLAINED | LOCAL | {*re.findall(r"\w+", sql.lower())}
    explained |= {setting.lower() for _, setting in SETTINGS}
    explained |= {word for _, setting in SETTINGS for word in re.findall(r"\w+", setting.lower())}

    def parts(source: str) -> Counter[str]:
        """The text of each paragraph, list item and line, with a code span in its marks."""
        shown = re.sub(r"<(t[dh])\b.*?</\1>", "", _on_the_site(source)[0], flags=re.DOTALL)
        shown = "".join(
            re.sub("</?code>", "", part) if part.startswith("<pre") else part.replace("\n", " ")
            for part in re.split(r"(<pre.*?</pre>)", shown, flags=re.DOTALL)
        )
        shown = re.sub(r"</?code>", "`", re.sub(r"<li>\s*(?:<p>)?", "\n- ", shown))
        shown = re.sub(r"</?(?:p|li|ul|ol|br|div|pre|blockquote|h\d)\b[^>]*>", "\n", shown)
        lines = html.unescape(re.sub(r"<[^>]*>", "", shown)).splitlines()
        return Counter(line.strip() for line in lines)

    out = []
    if [section.title for section in _read(index)[0]][2:] != ["The differences", "The engines"]:
        out.append(f"{INDEX}: not three sections: how to read it, the differences, the engines")

    def is_explained(span: str) -> bool:
        return (
            span.lower() in explained
            or re.search(rf"(?<!\w){re.escape(span)}(?!\w)", sql) is not None
            or re.fullmatch(EXPLAINED_FORMS, span) is not None
            or (len(span) < 200 and (ROOT / span).is_file())
        )

    def is_entry(part: str) -> bool:
        if label := AS_LABEL.fullmatch(part):
            words = {*re.findall(r"\w*[a-z]\w*", label[1].lower())}
            return bool(words - LOCAL) and not words & GENERAL
        found = AS_CODE.fullmatch(re.sub(r"^[^\w`]+", "", part))
        if found is None:
            return False
        spans = re.findall(r"`([^`]+)`", found[1])
        after = part.partition(found[1])[2]
        if spans == [NOT_VERIFIED] and (names := re.fullmatch(rf"\W*?({SPANS})\W*", after)):
            spans = re.findall(r"`([^`]+)`", names[1])
        return not all(map(is_explained, spans))

    lines = [*(parts(index) - parts("\n".join(_entries(index))))]
    # a list right after a paragraph is no list on the site, and GitHub shows it as one
    lines += [
        re.sub(r"\*\*|__", "", re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "- ", line))
        for line in index.splitlines()
        if re.match(r"\s*(?:[-*+]|\d+[.)])\s", line) and line not in _entries(index)
    ]
    lines += [part for row in _table(index)[2:] for part in re.split(r"[(;]", row[1])]
    for line in dict.fromkeys(lines):
        if is_entry(line):
            out.append(
                f"{INDEX}: {line!r} has the form of an engine outside the list; a name as code "
                "that is no engine belongs in EXPLAINED of this test, a word of a label in GENERAL"
            )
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
        out += _faults_of_the_site(page, text)
        out += _faults_of_other_engines(page, text, known)
        if page == INDEX:
            continue
        if sections[0].blocks:
            out.append(f"{page}: a block outside a statement")
        if f"]({INDEX})" not in text:
            out.append(f"{page}: no link to the index")
        statements += _statements(page.removesuffix(".md"), text)
    index = pages[INDEX]
    if any(kind != "bash" for section in _read(index)[0] for kind, _ in section.blocks):
        out.append(f"{INDEX}: SQL stands on the engine pages")
    for statement in statements:
        out += _faults_of_statement(statement)
    out += _faults_of_table(index, statements)
    out += _faults_of_engines(index, known)
    out += _faults_of_other_entries(index, "\n".join(sql for s in statements for sql in s.sql))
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
EXAMPLE_ENGINES = {*NAMES, "bigquery", "mysql", "oracle"}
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
    entries += [f"- `{engine}`: `{NOT_VERIFIED}`" for engine in ("mysql", "oracle")]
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
        "named twice",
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
        "SQL stands on",
    ),
    "SQL after a block that ends with more marks": (
        INDEX,
        "uv run pytest\n```\n",
        "uv run pytest\n````\n\n```sql\nSELECT 1\n```\n",
        "a block with '````' in it",
    ),
    "an engine in place of the words of the list": (
        INDEX,
        "\nThe engines.\n",
        "\n- `exasol`: `not verified`\n",
        "exasol is no engine",
    ),
    "an engine in another list before the words": (
        INDEX,
        "\nThe engines.\n",
        "\n* exasol\n\nThe engines.\n",
        "the site shows other engines",
    ),
    "an engine in a paragraph before the list": (
        INDEX,
        "\nThe engines.\n",
        "\n`exasol`: `not verified`\n",
        "exasol is named outside",
    ),
    "an engine in a list of the first section": (
        INDEX,
        "\nThe page says where it does.\n",
        "\nThe page says where it does.\n\n- **exasol** (`not verified`)\n",
        "exasol is named outside",
    ),
    "a result of an engine that is not run, in a section of its own": (
        INDEX,
        "\n## The differences\n",
        "\n## Other engines\n\n- `mysql`: 0.5\n\n## The differences\n",
        "mysql is named outside",
    ),
    "an engine in the words before the list": (
        INDEX,
        "\nThe engines.\n",
        "\nOne more - `exasol`: 0.5\n",
        "exasol is named outside",
    ),
    "an engine with marks around its name": (
        INDEX,
        "\nThe page says where it does.\n",
        "\nThe page says where it does. On _exasol_ it returns 0.5.\n",
        "exasol is named outside",
    ),
    "an engine in a block after the list": (
        INDEX,
        "- `oracle`: `not verified`\n",
        "- `oracle`: `not verified`\n\n```bash\n- `mysql`: 0.5\n```\n",
        "mysql is named outside",
    ),
    "an engine after a line break": (
        INDEX,
        "\nThe page says where it does.\n",
        "\nThe page says where it does. SQLite: 0<br>MySQL: 0.5\n",
        "MySQL is named outside",
    ),
    "a section of its own": (
        INDEX,
        "\n## The differences\n",
        "\n## MariaDB\n\nNobody has checked it.\n\n## The differences\n",
        "not three sections",
    ),
    "an engine in a section after the list": (
        INDEX,
        "- `oracle`: `not verified`\n",
        "- `oracle`: `not verified`\n\n## More\n\n1. `exasol`: 1\n",
        "exasol is named outside",
    ),
    "a result of an engine that is not run, in the words of a page": (
        PG,
        "\nThe query fails.\n",
        "\nThe query fails. On MySQL it returns `NULL`.\n",
        "MySQL is named outside",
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
    assert faults(_example(), EXAMPLE_SITE, EXAMPLE_ENGINES | {"exasol"}) == [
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
            _run(engines.SQLITE, *statements)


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
    "a folder of tests": (INDEX, "says where it does.", "says where. See `tests/docs/`."),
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
    engines.one_statement("SELECT 'a;b' = 'a--b', '/* it''s; */', \"x;y\"")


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


# a name that neither the vocabulary nor sqlglot has
ENTRIES = [
    "- `mariadb`: `not verified`",
    "- `DB2`: nobody has checked it",
    "- `sap_hana`: 0.5",
    "- `cockroach.db`: 0.5",
    "- `vertica` \u2013 `not verified`",
    "- mariadb: `not verified`, nobody has checked it",
    "- SQLite Cloud: `not verified`",
    "- MariaDB (`not verified`)",
    "- MariaDB - `not verified`",
    "- MariaDB, `not verified`",
    "- **Vertica** `not verified`",
    "- MariaDB / Vertica: `not verified`",
    "- MariaDB, Vertica: `not verified`",
    "- `mariadb` & `vertica`: `not verified`",
    "- SAP HANA (cloud): `not verified`",
    "- Vertica: `not verified`. Nobody has it.",
    "- `DB2`: [How DB2 computes](sqlite.md)",
    "- `sap hana`: no result yet",
    "- `mariadb`",
    "- `mariadb`, `not verified`",
    "- `mariadb` `not verified`",
    "- `mariadb` 11.4: `not verified`",
    "- `mariadb` or `vertica`: `not verified`",
    "- `ase`: 0.5",
    "1) `mariadb`: 0.5",
    "Engines that nobody has run:\n- `mariadb`: `not verified`",
    "- `sqlite`, `mariadb`: `not verified`",
    "- `mariadb` (11.4): `not verified`",
    "- `mariadb` is `not verified`.",
    "- `not verified`: `mariadb`, `cockroachdb`",
    "- Vertica: `not verified`",
    "- SAP HANA: Not verified yet",
    "- **Greenplum**: `not verified`",
    "1. `mariadb`: 0.5",
    "- `mariadb`, `db2`: no result yet",
    "`mariadb`: [no page](sqlite.md)",
    "The rest.<br>`mariadb`: 0.5",
    "```bash\n- `mariadb`: 0.5\n```",
]


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("before", ["\n## The differences\n", "\nThe engines.\n"])
def test_an_entry_of_a_name_nobody_knows_is_seen(entry: str, before: str) -> None:
    pages = _example()
    assert before in pages[INDEX]
    pages[INDEX] = pages[INDEX].replace(before, f"\n{entry}\n{before}")
    found = _faults_of_example(pages)
    seen = "form of an engine|is no engine|other engines"  # in the list the last two say it
    assert any(re.search(seen, fault) for fault in found), found


WORDS = [
    "- `inf`: infinity",
    "- `run`: a test runs it",
    "- `not verified`: nobody has checked it",
    "- `NULL`: no value",
    "- `NaN`: not a number",
    "- `ROUND`: how it rounds",
    "- `FACT_PG_DSN`: the address",
    "- `integer_division`: a setting of DuckDB",
    "- `compose.yaml`: the image of PostgreSQL",
    "- `sqlite3`: the driver of SQLite",
    "- `fact equivalence`: a command that rewrites SQL before it runs it",
    "- `SQLSTATE`: the code of an error on PostgreSQL",
    "- `OperationalError`: the class of the driver of SQLite",
    "- `NULLS FIRST`: where `NULL` stands",
    "- `PRAGMA foreign_keys=ON`: a setting of SQLite",
    "- `0.5`, `3.0`, `inf`: a double",
    "- `error 42883`: no function has this name",
    "- Other engines: `not verified`.",
    "- They are `not verified`.",
    "- Order of text is `not verified`.",
    "- See `not verified` above.",
    "- A `not verified` statement has no result.",
    "- Such statements are not verified.",
    "- PostgreSQL 17: `not verified`",
    "- Row 21 (`not verified`)",
    "Eight engines (`not verified`) have no result.",
    "It is `not verified`.",
    "They are `not verified`.",
    "Order of text is `not verified`.",
    "- Everything else: `not verified`.",
    "`documented`, `not verified`: no test runs it",
    "`not verified`: Nobody.",
    "NaN: not a number",
    "OperationalError: the class of the driver",
    "JavaScript is not needed.",
    "- `sqlite`: 0.5 is not what it returns",
    "- **Marks**: `run`, `documented` and `not verified`.",
    "- The third mark: `not verified`.",
    "- Booleans: `true`, `false`.",
    "- Infinity: `inf`.",
    "- Python: 3.13",
    "- GitHub: the table looks the same there",
    "- Row 5: error 42883",
    "- Measured: 2026-12-30",
    "- PostgreSQL 16: 0.5",
    "- SQLite version: 3.45",
    "- PostgreSQL",
    "- Rows: 22",
    "See `not verified` above.",
    "A `not verified` statement has no result.",
    "Eight engines are `not verified`.",
    "Every row is run.",
    "Every row of the table is `run`.",
    "Every example is run, in CI and on each pull request.",
    "One statement is `documented`.",
    "There are three marks: `run`, `documented`, `not verified`.",
    "Row 21 on PostgreSQL is `documented`.",
    "Setup statements are run, then the query.",
    "How long it takes to run",
    "On SQLite: 0",
    "For example: 0.5",
]


@pytest.mark.parametrize("words", WORDS)
def test_words_that_name_no_engine_are_right(words: str) -> None:
    pages = _example()
    pages[INDEX] = pages[INDEX].replace(
        "\n## The differences\n", f"\n{words}\n\n## The differences\n"
    )
    assert words in pages[INDEX]
    assert _faults_of_example(pages) == []


@pytest.mark.parametrize("words", ["MySQL: 0.5", "A half (`mariadb`: 0.5)"])
def test_an_engine_in_the_words_of_a_row_is_seen(words: str) -> None:
    pages = _example()
    pages[INDEX] = pages[INDEX].replace("| 5 | Rounding |", f"| 5 | {words} |")
    assert any(
        re.search("form of an engine|is named outside", x) for x in _faults_of_example(pages)
    )


@pytest.mark.parametrize("words", ["Rounding a half: 2.5", "Half: 0.5", "ROUND of a double: 2.5"])
def test_a_number_in_the_words_of_a_row_is_right(words: str) -> None:
    pages = _example()
    pages[INDEX] = pages[INDEX].replace("| 5 | Rounding |", f"| 5 | {words} |")
    assert words in pages[INDEX]
    assert _faults_of_example(pages) == []


@pytest.mark.parametrize(
    "words", [r"Text and a number, 7 \|\| 0", r"By zero, `7 % 0` \| more", "Of an `INTEGER`"]
)
def test_the_words_of_a_row_can_hold_a_bar_or_a_type(words: str) -> None:
    pages = _example()
    pages[INDEX] = pages[INDEX].replace("| By zero, `7 % 0` |", f"| {words} |")
    assert words in pages[INDEX]
    assert _faults_of_example(pages) == []


def test_a_row_with_no_sql_can_quote_a_word() -> None:
    pages = _example()
    for page in PAGES[1:]:
        pages[page] += "\n## Order of ENUM\n\nIt is kept.\n\n- Mark: `not verified`\n"
        pages[page] += "- In factmodel: not handled.\n"
    cells = " | ".join(f"[not verified]({page}#order-of-enum)" for page in PAGES[1:])
    row = f"\n| 22 | Order of `ENUM` values | {cells} |"
    pages[INDEX] = pages[INDEX].replace(TABLE_END, row + TABLE_END)
    assert _faults_of_example(pages) == []


def test_the_helper_runs_a_query_with_a_comment() -> None:
    assert engines.run(engines.SQLITE, "SELECT 1 /* a; b */ -- c") == [(1,)]
    assert engines.run(engines.DUCKDB, "SELECT $$a;b$$ -- c") == [("a;b",)]


def test_a_page_is_read_with_the_extensions_of_the_site() -> None:
    assert 'class="admonition note"' in _on_the_site("!!! note\n    Text.")[0]


DEFERRED = [
    "CREATE TABLE fk_p (id INTEGER PRIMARY KEY)",
    "CREATE TABLE fk_c (p INTEGER REFERENCES fk_p (id) DEFERRABLE INITIALLY DEFERRED)",
    "INSERT INTO fk_c VALUES (1)",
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
