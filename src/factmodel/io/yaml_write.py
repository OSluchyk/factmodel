"""How FactModel writes YAML: the emitter of the files it writes whole, in lines of 80 columns,
and the reader and writer of a file that it changes in place."""

import io
import re
import sys
from bisect import bisect_left
from collections import deque
from collections.abc import Callable, Iterable
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.constructor import RoundTripConstructor
from ruamel.yaml.emitter import Emitter, RoundTripEmitter
from ruamel.yaml.error import YAMLError
from ruamel.yaml.events import CollectionEndEvent, Event, NodeEvent, ScalarEvent
from ruamel.yaml.nodes import ScalarNode
from ruamel.yaml.representer import RoundTripRepresenter
from ruamel.yaml.scalarstring import FoldedScalarString
from ruamel.yaml.tokens import CommentToken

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
NULL = "tag:yaml.org,2002:null"
_BLOCK = ("|", ">")
# what YAML holds only as an escape, and a text in | or > has none; a raw \r reads as a line end
_ESCAPED = re.compile("[^\t\n\x20-\x7e\x85\xa0-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
ROUNDS = 30  # times to look for the texts to quote, before all from the last place on are quoted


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
        # a null is written as nothing, as a word or, in a set, with its tag
        empty = not text and event.implicit[0] and not event.implicit[1]
        return "scalar", "null" if empty or event.tag == NULL else text
    if isinstance(event, NodeEvent | CollectionEndEvent):
        return type(event).__name__, ""
    return None


def _nodes(text: str) -> list[tuple[str, str]]:
    """The nodes of a YAML text, up to the place where it does not read."""
    nodes = []
    try:
        for event in YAML(typ="rt", pure=True).parse(io.StringIO(text)):
            if (node := _node(event)) is not None:
                nodes.append(node)
    except (YAMLError, NotImplementedError):  # the second for some comments, before 0.18.11
        pass
    return nodes


def _kinds(nodes: list[tuple[str, str]]) -> list[str]:
    return [kind for kind, _ in nodes]


def _right(read: list[tuple[str, str]], best: list[tuple[str, str]]) -> int:
    """How many nodes are right before the first that is not."""
    pairs = enumerate(zip(read, best, strict=False))
    return next((at for at, (a, b) in pairs if a != b), min(len(read), len(best)))


class _InPlaceEmitter(RoundTripEmitter):
    """The emitter of ruamel.yaml, which notes the nodes it gets and writes the texts named in
    ``quoted`` of its ``InPlaceYAML`` in double quotes on one line, and each text in | or > that
    holds a character which YAML has only as an escape."""

    def __init__(self, *arguments: Any, **options: Any) -> None:
        super().__init__(*arguments, **options)
        # of each scalar still to be written, if it gets quotes: the comment beside its | or >
        self.waiting: deque[str | None] = deque()
        self.beside: str | None = None  # the last of these, of the scalar that is written now
        self.dumper.nodes = []
        self.dumper.texts = []

    def emit(self, event: Any) -> None:
        node = _node(event)
        if node is not None:
            place = len(self.dumper.nodes)
            self.dumper.nodes.append(node)
            if isinstance(event, ScalarEvent):
                # no number and no null; FactModel reads a date or time as text
                if event.implicit[1] or not event.implicit[0] or event.tag == TIMESTAMP:
                    self.dumper.texts.append(place)
                # a new value takes the | or > of the text that it replaces
                lost = event.style in _BLOCK and _ESCAPED.search(node[1])
                quote = lost or place in self.dumper.quoted
                self.waiting.append(self._quote(event, node[1]) if quote else None)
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
        event.value = text
        if event.style != "?":  # ruamel.yaml marks an item of a set so, and writes its ? by that
            event.style = '"'
        if event.tag == TIMESTAMP:
            event.implicit = (
                False,
                True,
                True,
            )  # else ruamel.yaml writes its tag beside the quotes
        return beside

    def process_scalar(self) -> None:
        self.beside = self.waiting.popleft()  # written in the order they came in
        if self.beside is not None:
            self.style = '"'
        super().process_scalar()

    def write_pre_comment(self, event: Any) -> bool:
        written = bool(super().write_pre_comment(event))
        if event.comment and event.comment[1]:
            self.dumper.comments += event.comment[1]
        return written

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
    it. Else the texts that do not read back are written in double quotes on one line, with
    escapes. The file with all its texts in quotes shows what quotes can repair, and ``_repair``
    looks for the texts that need them. A place that quotes do not repair, such as a raw U+0085 in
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
        self.texts: list[int] = []  # the places of the texts among the nodes
        self.comments: list[Any] = []  # those written before a node

    def dump(self, data: Any, stream: Any = None, *, transform: Any = None) -> None:
        def write(quoted: Iterable[int]) -> str:
            self.quoted = set(quoted)
            buf = io.StringIO()
            super(InPlaceYAML, self).dump(data, buf, transform=transform)
            while self.comments:  # ruamel.yaml marks some as written, and leaves them out next time
                if isinstance(comment := self.comments.pop(), CommentToken):
                    comment.reset()
            return buf.getvalue()

        self.repairs = False
        written = write(())
        if _nodes(written) != self.nodes:
            self.repairs = True
            repaired = self._repair(write)
            if self._reads(repaired) > self._reads(written):
                written = repaired
        stream.write(written)

    def _reads(self, written: str) -> tuple[bool, int]:
        """How well a file reads: whether all its nodes are there, and how many are right, or are
        right before the first that is not."""
        read = _nodes(written)
        if _kinds(read) == _kinds(self.nodes):
            return True, sum(a == b for a, b in zip(read, self.nodes, strict=True))
        return False, _right(read, self.nodes)

    def _repair(self, write: Callable[[Iterable[int]], str]) -> str:
        """The file with quotes on the texts that need them, so that it reads as with quotes on
        every text. A text that reads back changed gets quotes. Where the file has other nodes
        from some place on, the cause is the first text whose quotes, together with those of the
        texts between the place and it, let the file read right further than that place."""
        best = _nodes(write(self.texts))  # as ``self.nodes``, if quotes repair every place
        aligned = _kinds(best) == _kinds(self.nodes[: len(best)])
        needed: set[int] = set()
        read, rounds, start = _nodes(write(needed)), 0, 0
        while read != best and rounds < ROUNDS:
            if aligned and _kinds(read) == _kinds(best):
                needed.update(
                    at for at, (a, b) in enumerate(zip(read, best, strict=True)) if a != b
                )
                read, rounds = _nodes(write(needed)), rounds + 1
                continue
            right = _right(read, best)
            start = max(bisect_left(self.texts, right) - 1, 0)
            near = self.texts[start:]
            if near[0] < right:  # the text before the place is the less likely cause
                near[:2] = reversed(near[:2])
            near = [at for at in near if at not in needed]
            low, high, size = 0, len(near) + 1, 1  # the cause is in near[low:high]
            while high - low > 1 and size <= len(near) and rounds < ROUNDS:
                tried = _nodes(write(needed.union(near[:size])))
                rounds += 1
                if tried == best or _right(tried, best) > right:
                    high, read = size, tried
                else:
                    low = size
                size = (low + high) // 2 if high <= len(near) else min(2 * size, len(near))
                if size == low:
                    break
            if high > len(near):
                break
            needed.add(near[high - 1])
            if high > 1:
                read, rounds = _nodes(write(needed)), rounds + 1
        written = write(needed if read == best else needed.union(self.texts[start:]))
        return written if _nodes(written) == best else write(self.texts)


def in_place(preserve_quotes: bool = False) -> InPlaceYAML:
    """The reader and writer of a file that a command changes in place; with ``preserve_quotes``
    it keeps the quotes of a text that keeps its form."""
    return InPlaceYAML(preserve_quotes)
