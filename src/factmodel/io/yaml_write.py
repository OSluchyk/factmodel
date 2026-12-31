"""How FactModel writes YAML: the emitter of the files it writes whole, in lines of 80 columns,
and the reader and writer of a file that it changes in place."""

import io
import sys
from collections.abc import Callable
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.constructor import RoundTripConstructor
from ruamel.yaml.emitter import Emitter
from ruamel.yaml.error import YAMLError
from ruamel.yaml.events import ScalarEvent
from ruamel.yaml.nodes import ScalarNode
from ruamel.yaml.representer import RoundTripRepresenter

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


TIMESTAMP = "tag:yaml.org,2002:timestamp"


class _AsWritten(str):
    """A date or time without quotes, as the author wrote it."""


class _KeepingConstructor(RoundTripConstructor):
    def construct_yaml_timestamp(self, node: Any, values: Any = None) -> Any:
        """The value of ruamel.yaml, or the text of the file where ruamel.yaml would write that
        value in other characters or takes it for no date: FactModel reads a date as text."""
        text = str(node.value)
        try:
            value = super().construct_yaml_timestamp(node, values)
        except ValueError:
            return _AsWritten(text)
        written = RoundTripRepresenter().represent_data(value)
        return value if written.value == text else _AsWritten(text)


_KeepingConstructor.add_constructor(TIMESTAMP, _KeepingConstructor.construct_yaml_timestamp)


class _KeepingRepresenter(RoundTripRepresenter):
    def represent_as_written(self, data: _AsWritten) -> ScalarNode:
        node: ScalarNode = self.represent_scalar(TIMESTAMP, str(data))
        return node


_KeepingRepresenter.add_representer(_AsWritten, _KeepingRepresenter.represent_as_written)


def _scalar_reads_back(written: str, text: str, parent: int, in_flow: bool) -> bool:
    """Whether YAML reads ``written``, a value under a key at column ``parent``, or in brackets
    there, as ``text``."""
    value = f"[{written}]" if in_flow else written
    try:
        events = YAML(typ="rt", pure=True).parse(io.StringIO(f"{' ' * parent}k: {value}"))
        values = [event.value for event in events if isinstance(event, ScalarEvent)]
    except YAMLError:
        return False
    if written.lstrip().startswith(">"):
        values = [_no_folds(value) for value in values]
    return values[1:] == [text]


def _no_folds(text: str) -> str:
    """The text without U+0007, with which ruamel.yaml marks the folds of a text after ``>``. No
    YAML file holds that character raw, so it is never one of the text itself."""
    return text.replace("\a", "")


class KeepingEmitter(Emitter):
    """The emitter of ruamel.yaml for a file that is changed in place (issue #437): a text that
    would not read back as it is gets another form, and each other text the form of ruamel.yaml.

    The other form is the same style with no line break of the writer, and where that does not
    read back either, double quotes on one line."""

    def _keep(self, write: Callable[..., None], text: str, *rest: Any) -> None:
        plain = _no_folds(text) if self.style == ">" else text
        target, width = self.stream, self.best_width
        names = ("line", "column", "whitespace", "indention", "open_ended", "no_newline")
        before = {name: getattr(self, name) for name in names}

        def attempt(write: Callable[..., None], *arguments: Any) -> str:
            for name, value in before.items():
                setattr(self, name, value)
            self.stream = io.StringIO()
            try:
                write(*arguments)
                return str(self.stream.getvalue())
            finally:
                self.stream = target

        def right(written: str) -> bool:
            if self.simple_key_context and "\n" in written.strip():
                return False  # YAML reads no such key of two lines
            if "\n" not in written and written.isascii() and not self.flow_level:
                return True
            after = self._comment_after() if self.style in ("|", ">") else ""
            if self.style in ("|", ">") and (written + after).endswith(("\u2028", "\u2029")):
                return False  # ruamel.yaml ends the line there and writes the next key beside it
            parent = max((self.indent or 0) - 2, 0)
            return _scalar_reads_back(written + after, plain, parent, bool(self.flow_level))

        written = attempt(write, text, *rest)
        if not right(written):
            self.best_width = sys.maxsize
            try:
                written = attempt(write, text, *rest)
                if not right(written):
                    written = attempt(super().write_double_quoted, plain, False)
            finally:
                self.best_width = width
        target.write(written)

    def _comment_after(self) -> str:
        """The comment that follows a text after ``|`` or ``>``: where it does not stand on a line
        of its own, or is indented as the text, YAML reads it as more of the text."""
        comment = self.event.comment[0] if self.event.comment else None
        if comment is None:
            return ""
        value = str(comment.value)
        if value.startswith("\n"):
            return value
        column = min(int(comment.column), max((self.indent or 0) - 1, 0))
        return " " * column + value

    def write_plain(self, text: Any, split: Any = True) -> None:
        self._keep(super().write_plain, text, split)

    def write_single_quoted(self, text: Any, split: Any = True) -> None:
        self._keep(super().write_single_quoted, text, split)

    def write_double_quoted(self, text: Any, split: Any = True) -> None:
        self._keep(super().write_double_quoted, text, split)

    def write_folded(self, text: Any, comment: Any) -> None:
        self._keep(super().write_folded, text, comment)

    def write_literal(self, text: Any, comment: Any = None) -> None:
        self._keep(super().write_literal, text, comment)


def in_place(preserve_quotes: bool = False) -> YAML:
    """The reader and writer of a file that a command changes in place. It keeps the comments,
    the line breaks and every text of the file, and with ``preserve_quotes`` also the quotes."""
    yaml = YAML(typ="rt", pure=True)
    yaml.Constructor = _KeepingConstructor
    yaml.Representer = _KeepingRepresenter
    yaml.Emitter = KeepingEmitter
    yaml.preserve_quotes = preserve_quotes or None
    yaml.width = 4096  # keep the author's line breaks; never re-wrap text
    return yaml
