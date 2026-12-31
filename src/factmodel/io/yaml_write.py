"""How FactModel writes YAML: the emitter of the files it writes whole, in lines of 80 columns,
and the reader and writer of a file that it changes in place."""

import io
import re
import sys
from collections import deque
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.constructor import RoundTripConstructor
from ruamel.yaml.emitter import Emitter, RoundTripEmitter
from ruamel.yaml.error import MarkedYAMLError, YAMLError
from ruamel.yaml.events import CollectionEndEvent, Event, NodeEvent, ScalarEvent
from ruamel.yaml.nodes import ScalarNode
from ruamel.yaml.representer import RoundTripRepresenter
from ruamel.yaml.scalarstring import FoldedScalarString

from factmodel.io.yaml_strict import YamlLoadError, loads


def _reads_back(scalar: str, text: str) -> bool:
    try:
        return bool(loads(scalar).data == text)
    except YamlLoadError:
        return False


class TextEmitter(Emitter):
    """The emitter of ruamel.yaml, but for three forms that YAML does not read as the text
    (issue #321).

    A text in double quotes that ruamel.yaml breaks right after an escape can read back with a
    space more. A text whose broken form reads back changed is written on one line; each other
    text keeps its line breaks.

    U+0085 (next line) stands raw in single quotes, where YAML reads it as a line break and folds
    it to a space. Such a text is written in double quotes, with the escape ``\\N``.

    A key without quotes and without ``? `` before it is broken where it passes the width, and
    YAML reads no such key of two lines. It stays on one line.

    A loss that is left: of two or more spaces in a row, a text without quotes that is broken there
    keeps one.
    """

    def choose_scalar_style(self) -> Any:
        style = super().choose_scalar_style()
        return '"' if style == "'" and "\x85" in self.event.value else style

    def write_plain(self, text: Any, split: Any = True) -> None:
        width = self.best_width
        if not split:  # a key: ruamel.yaml breaks it all the same where it passes the width
            self.best_width = sys.maxsize
        try:
            super().write_plain(text, split)
        finally:
            self.best_width = width

    def write_double_quoted(self, text: Any, split: Any = True) -> None:
        if not split:
            super().write_double_quoted(text, split)
            return
        target = self.stream
        before = (self.line, self.column, self.whitespace, self.indention, self.open_ended)
        self.stream = io.StringIO()
        try:
            super().write_double_quoted(text, split)
            written = self.stream.getvalue()
        finally:
            self.stream = target
        if "\n" not in written or _reads_back(written, text):
            target.write(written)
            return
        self.line, self.column, self.whitespace, self.indention, self.open_ended = before
        super().write_double_quoted(text, False)


# a plain text that PyYAML, the YAML 1.1 reader of dbt, takes for a boolean or for a number in
# base 60; ruamel.yaml writes YAML 1.2, where it is text, and so leaves it without quotes
YAML_1_1_VALUE = re.compile(
    r"yes|Yes|YES|no|No|NO|on|On|ON|off|Off|OFF"
    r"|[-+]?[1-9][0-9_]*(?::[0-5]?[0-9])+"
    r"|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*"
)


class ExportEmitter(TextEmitter):
    """Puts a text that ``YAML_1_1_VALUE`` matches in quotes. The quotes are not counted in the
    width of the line, so every line breaks where ``TextEmitter`` breaks it."""

    def write_plain(self, text: Any, split: Any = True) -> None:
        if not YAML_1_1_VALUE.fullmatch(text):
            super().write_plain(text, split)
            return
        target = self.stream
        self.stream = io.StringIO()
        try:
            super().write_plain(text, split)
            written = self.stream.getvalue()
        finally:
            self.stream = target
        # the text has no space, so it stands whole at the end of what was written
        target.write(f"{written.removesuffix(text)}'{text}'")


TIMESTAMP = "tag:yaml.org,2002:timestamp"
_BLOCK = ("|", ">")
# what YAML holds only as an escape, and a text in | or > has none; a raw \r reads as a line end
_ESCAPED = re.compile("[^\t\n\x20-\x7e\x85\xa0-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
TRIES = 5  # times to quote texts next to a place that does not read, before it is left
ROUNDS = 20  # times to read a file again, before all its texts are quoted at once


class _AsWritten(str):
    """A date or time without quotes, as the author wrote it."""


class _KeepingConstructor(RoundTripConstructor):
    def construct_yaml_timestamp(self, node: Any, values: Any = None) -> Any:
        """FactModel reads a date as text, and ruamel.yaml would write some dates in other
        characters."""
        return _AsWritten(node.value)


_KeepingConstructor.add_constructor(TIMESTAMP, _KeepingConstructor.construct_yaml_timestamp)


class _KeepingRepresenter(RoundTripRepresenter):
    def represent_as_written(self, data: _AsWritten) -> ScalarNode:
        node: ScalarNode = self.represent_scalar(TIMESTAMP, str(data))
        return node

    def represent_folded(self, data: FoldedScalarString) -> ScalarNode:
        """A command can put a value with a U+0007 of its own in place of a text in >, and there
        ruamel.yaml takes each U+0007 for a fold."""
        kept: Any = self.represent_literal_scalarstring
        node: ScalarNode = (kept if "\a" in data else self.represent_folded_scalarstring)(data)
        return node

    def ignore_aliases(self, data: Any) -> bool:
        return not isinstance(data, _AsWritten) and bool(super().ignore_aliases(data))


_KeepingRepresenter.add_representer(_AsWritten, _KeepingRepresenter.represent_as_written)
_KeepingRepresenter.add_representer(FoldedScalarString, _KeepingRepresenter.represent_folded)


def _node(event: Event) -> tuple[str, str] | None:
    """What a reader takes from an event: its kind and its text."""
    if isinstance(event, ScalarEvent):
        # ruamel.yaml marks the folds of a text after ">" with U+0007, which no file holds raw
        text = event.value.replace("\a", "") if event.style == ">" else event.value
        # a null is written as nothing or as a word, and only a plain scalar can be one
        empty = not text and event.implicit[0] and not event.implicit[1]
        return "scalar", "null" if empty else text
    if isinstance(event, NodeEvent | CollectionEndEvent):
        return type(event).__name__, ""
    return None


def _nodes(text: str) -> tuple[list[tuple[str, str]], int]:
    """The nodes of a YAML text, up to the character where it does not read, and that place."""
    nodes = []
    try:
        for event in YAML(typ="rt", pure=True).parse(io.StringIO(text)):
            if (node := _node(event)) is not None:
                nodes.append(node)
    except MarkedYAMLError as error:
        mark = error.problem_mark or error.context_mark
        return nodes, mark.index if mark else 0
    except YAMLError:
        return nodes, 0
    return nodes, len(text)


class _InPlaceEmitter(RoundTripEmitter):
    """The emitter of ruamel.yaml, which notes the nodes it gets and writes the texts named in
    ``quoted`` of its ``InPlaceYAML`` in double quotes on one line, and each text in | or > that
    holds a character which YAML has only as an escape."""

    def __init__(self, *arguments: Any, **options: Any) -> None:
        super().__init__(*arguments, **options)
        # of each scalar still to be written: its place among the nodes, whether it is a text, and,
        # where it is to be quoted, the comment beside its | or >
        self.waiting: deque[tuple[int, bool, str | None]] = deque()
        self.beside: str | None = None  # the last of these, of the scalar that is written now
        self.dumper.nodes = []
        self.dumper.starts = {}

    def emit(self, event: Any) -> None:
        node = _node(event)
        if node is not None:
            place = len(self.dumper.nodes)
            self.dumper.nodes.append(node)
            if isinstance(event, ScalarEvent):
                # no number and no null; FactModel reads a date or time as text
                is_text = event.implicit[1] or not event.implicit[0] or event.tag == TIMESTAMP
                # a new value takes the | or > of the text that it replaces
                lost = event.style in _BLOCK and _ESCAPED.search(node[1])
                quote = lost or place in self.dumper.quoted
                beside = self._quote(event, node[1]) if quote else None
                self.waiting.append((place, is_text, beside))
        super().emit(event)

    def _quote(self, event: Any, text: str) -> str:
        beside = ""
        if event.style in _BLOCK and event.comment:
            before = event.comment[1]
            if before and isinstance(before[0], str):
                beside = before[0]
                event.comment = [event.comment[0], None]
            if event.comment[0]:
                beside += "\n"  # the comment after the text keeps its own line
        event.value, event.style = text, '"'
        if event.tag == TIMESTAMP:
            event.implicit = (False, True)  # else ruamel.yaml writes its tag beside the quotes
        return beside

    def process_scalar(self) -> None:
        place, is_text, self.beside = self.waiting.popleft()  # written in the order they came in
        if is_text:
            self.dumper.starts[place] = self.stream.tell()
        super().process_scalar()

    def write_double_quoted(self, text: Any, split: Any = True) -> None:
        beside = self.beside
        super().write_double_quoted(text, split and beside is None)
        if beside:
            self.stream.write(beside.rstrip("\n"))
            self.column += len(beside)
            if beside.endswith("\n"):
                self.write_line_break()

    def write_indicator(self, indicator: Any, *arguments: Any, **options: Any) -> None:
        super().write_indicator(indicator, *arguments, **options)
        if self.dumper.repairs and indicator in ("}", "]"):
            # after an empty {} ruamel.yaml can write the next item on the same line
            self.no_newline = False


class InPlaceYAML(YAML):
    """The reader and writer of a file that a command changes in place (issue #437).

    ruamel.yaml writes some texts in a form that YAML does not read as the text. So the written
    file is read again, node by node. Where every node reads back, the file is what ruamel.yaml
    writes, and a new value in place of a text in | or > keeps that form where the form can hold
    it. Else the texts that read back changed, and those next to a place that does not read,
    are written in double quotes on one line, with escapes, and the file is read again. After
    ``ROUNDS`` readings every text is. A place that quotes do not repair, such as a raw U+0085 in
    a comment, stays as ruamel.yaml writes it, and so can the texts after it."""

    def __init__(self, preserve_quotes: bool) -> None:
        super().__init__(typ="rt", pure=True)
        self.Constructor = _KeepingConstructor
        self.Representer = _KeepingRepresenter
        self.Emitter = _InPlaceEmitter
        self.preserve_quotes = preserve_quotes or None
        self.width = 4096  # keep the author's line breaks; never re-wrap text
        self.quoted: set[int] = set()
        self.repairs = False  # whether the first writing did not read back
        self.nodes: list[tuple[str, str]] = []
        self.starts: dict[int, int] = {}  # place of a text among the nodes: where it is written

    def dump(self, data: Any, stream: Any = None, *, transform: Any = None) -> None:
        def write() -> str:
            buf = io.StringIO()
            super(InPlaceYAML, self).dump(data, buf, transform=transform)
            return buf.getvalue()

        self.quoted, self.repairs = set(), False
        written = write()
        if _nodes(written)[0] != self.nodes:
            self.repairs = True
            written = write()
        best, most, tries, rounds = self.quoted, (False, -1), 0, 0
        while (found := _nodes(written))[0] != self.nodes:
            read, end = found
            pairs = list(zip(self.nodes, read, strict=False))
            right = next((at for at, (a, b) in enumerate(pairs) if a != b), len(pairs))
            whole = [kind for kind, _ in self.nodes] == [kind for kind, _ in read]
            reached = whole, sum(a == b for a, b in pairs) if whole else right
            if reached > most:
                best, most, tries = self.quoted, reached, 0
            tries, rounds = tries + 1, rounds + 1
            wrong = self._wrong(pairs, right, end, whole) if rounds < ROUNDS else set(self.starts)
            wrong -= self.quoted
            if not wrong or tries > TRIES:  # no text is the cause: a comment, for example
                self.quoted = best
                written = write()
                break
            self.quoted = self.quoted | wrong
            written = write()
        stream.write(written)

    def _wrong(self, pairs: list[Any], right: int, end: int, whole: bool) -> set[int]:
        """The places of the texts to write in quotes: each that reads back changed, or, where the
        file did not come back ``whole``, with other nodes after the first ``right``, the nearest
        text on each side of that place and the last one before the character ``end``, where the
        file stopped to read."""
        if whole:
            return {at for at, (a, b) in enumerate(pairs) if a != b and at in self.starts}
        before = [at for at in self.starts if at < right]
        after = [at for at in self.starts if at >= right and at not in self.quoted]
        reached = [at for at, start in self.starts.items() if start < end]
        return {*before[-1:], *after[:1], *reached[-1:]}


def in_place(preserve_quotes: bool = False) -> InPlaceYAML:
    """The reader and writer of a file that a command changes in place; with ``preserve_quotes``
    it keeps the quotes of a text that keeps its form."""
    return InPlaceYAML(preserve_quotes)
