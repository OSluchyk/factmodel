"""How FactModel writes YAML: the emitter of the files it writes whole, in lines of 80 columns,
and the reader and writer of a file that it changes in place."""

import io
import re
import sys
from collections.abc import Callable
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.constructor import RoundTripConstructor
from ruamel.yaml.emitter import Emitter, RoundTripEmitter
from ruamel.yaml.error import CommentMark, YAMLError
from ruamel.yaml.events import ScalarEvent
from ruamel.yaml.nodes import ScalarNode
from ruamel.yaml.representer import RoundTripRepresenter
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


def _values(source: str) -> list[str] | None:
    """The scalars of a YAML text, None when it does not read."""
    try:
        events = YAML(typ="rt", pure=True).parse(io.StringIO(source))
        return [event.value for event in events if isinstance(event, ScalarEvent)]
    except YAMLError:
        return None


def _no_folds(text: str) -> str:
    """The text without U+0007, with which ruamel.yaml marks the folds of a text after ``>``. No
    YAML file holds that character raw, so it is never one of the text itself."""
    return text.replace("\a", "")


# a text on one line that reads as it is also between brackets
_PLAIN_IN_BRACKETS = re.compile(r"\s*(?:[\"'].*|[A-Za-z0-9_](?:[A-Za-z0-9_ ./@-]*[A-Za-z0-9_])?)")
_BLOCK = ("|", ">")
_BREAKS = ("\u2028", "\u2029")


class KeepingEmitter(RoundTripEmitter):
    """The emitter of ruamel.yaml for a file that is changed in place (issue #437): a text that
    would not read back as it is gets another form, and each other text the form of ruamel.yaml.

    The other form is the same style with no line break of the writer, and where that does not
    read back either, double quotes on one line. A comment after a text in the style ``|`` or
    ``>`` is moved to the left where YAML would read it as a line of the text."""

    after_block: int | None = None  # the column of the block text that was written last

    def _keep(self, write: Callable[..., None], text: str, *rest: Any) -> None:
        # a folded text brings the marks of its folds also where it is written in another style
        plain = _no_folds(text) if self.event.style == ">" else text
        text = text if self.style == ">" else plain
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

        written = attempt(write, text, *rest)
        if not self._reads_back(written, plain):
            self.best_width = sys.maxsize
            try:
                written = attempt(write, text, *rest)
                if not self._reads_back(written, plain):
                    written = attempt(super().write_double_quoted, plain, False)
                    if self.style in _BLOCK:
                        written += rest[0] or ""  # the comment beside the | or >
                        self.column += len(rest[0] or "")
                        if self._comment_follows():
                            written += "\n"
                            self.line, self.column = self.line + 1, 0
            finally:
                self.best_width = width
        target.write(written)
        self.after_block = (self.indent or 0) if self.style in _BLOCK else None

    def _reads_back(self, written: str, text: str) -> bool:
        if self.simple_key_context and "\n" in written.strip(" \n" if self.flow_level else " "):
            return False  # YAML reads no such key of two lines
        if not written.strip(" "):  # an empty value
            return True
        one_line = "\n" not in written and written.isascii()
        if one_line and (not self.flow_level or _PLAIN_IN_BRACKETS.fullmatch(written)):
            return True
        if self.style in _BLOCK:
            comment = self.event.comment[0] if self.event.comment else None
            if comment:
                after = str(comment.value)
                keeps_its_end = text.endswith("\n\n") and after.startswith("\n")
                if keeps_its_end or any(char in written[-1:] + after for char in _BREAKS):
                    # YAML reads the line ends of such a comment as lines of the text
                    column = min(comment.start_mark.column, max((self.indent or 0) - 1, 0))
                    written += after if after.startswith("\n") else " " * column + after
            elif written.endswith(_BREAKS):
                return False  # ruamel.yaml writes the next key beside it
        start = " " * max((self.indent or 0) - 2, 0) + "k: "
        if not self.flow_level:
            values, wanted = _values(start + written), ["k", text]
        elif self.simple_key_context:
            values, wanted = _values(f"{start}{{a: b, {written}: c}}"), ["k", "a", "b", text, "c"]
        elif self.mapping_context:
            values, wanted = _values(f"{start}{{a: {written}}}"), ["k", "a", text]
        else:
            values, wanted = _values(f"{start}[{written}]"), ["k", text]
        if values and self.style == ">":
            values = [_no_folds(value) for value in values]
        return values == wanted

    def _comment_follows(self) -> bool:
        return bool(self.event.comment and self.event.comment[0])

    def write_comment(self, comment: Any, pre: bool = False) -> None:
        """A comment on the line after a block text stands left of the text. It ends the text, so
        the comments after it stay where they are."""
        text_column = self.after_block
        if text_column:
            first, *lines = str(comment.value).split("\n")
            if self.column and first:
                self.write_line_break()
            left = max(text_column - 2, 0)
            ended = "#" in first
            for at, line in enumerate(lines):
                if not ended and len(line) - len(line.lstrip(" ")) >= text_column:
                    words = line.strip()
                    lines[at] = " " * left + words if words else ""
                ended = ended or "#" in line
            column = comment.start_mark.column
            mark = CommentMark(column if column < text_column else left)
            comment = CommentToken("\n".join([first, *lines]), mark, None)
            if ended:
                self.after_block = None
        super().write_comment(comment, pre)

    def write_indicator(self, *arguments: Any, **options: Any) -> None:
        self.after_block = None
        super().write_indicator(*arguments, **options)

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
    """The reader and writer of a file that a command changes in place. The texts read back as they
    were; the layout and the comments are kept as far as ruamel.yaml keeps them, and with
    ``preserve_quotes`` also the quotes of a text that keeps its form."""
    yaml = YAML(typ="rt", pure=True)
    yaml.Constructor = _KeepingConstructor
    yaml.Representer = _KeepingRepresenter
    yaml.Emitter = KeepingEmitter
    yaml.preserve_quotes = preserve_quotes or None
    yaml.width = 4096  # keep the author's line breaks; never re-wrap text
    return yaml
