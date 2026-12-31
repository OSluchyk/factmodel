"""The YAML emitter of the files that FactModel writes in lines of 80 columns, and the reader and
writer of a file that it changes in place."""

import io
import re
import sys
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.constructor import RoundTripConstructor
from ruamel.yaml.emitter import Emitter
from ruamel.yaml.nodes import ScalarNode
from ruamel.yaml.representer import RoundTripRepresenter
from ruamel.yaml.scalarstring import PlainScalarString
from ruamel.yaml.serializer import templated_id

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


class _AsWritten(PlainScalarString):
    """A text without quotes that YAML takes for a date or a time, as the author wrote it."""


class _KeepingConstructor(RoundTripConstructor):
    def construct_as_written(self, node: ScalarNode) -> Any:
        """The text that the strict loader reads, so both take the same two keys for one."""
        text = self.construct_yaml_str(node)
        if node.ctag.handle is not None or node.style:
            return text
        # ruamel.yaml gives such a name, id001, to an anchor of its own, so a date does not keep
        # it: each alias of the date is written as the date
        generated = node.anchor and templated_id(node.anchor)
        return _AsWritten(text, anchor=None if generated else node.anchor)


_KeepingConstructor.add_constructor(TIMESTAMP, _KeepingConstructor.construct_as_written)


class _KeepingRepresenter(RoundTripRepresenter):
    def represent_as_written(self, data: _AsWritten) -> ScalarNode:
        """With the tag that YAML gives it, so that it gets no quotes."""
        node: ScalarNode = self.represent_scalar(
            TIMESTAMP, str(data), anchor=data.yaml_anchor(any=True)
        )
        return node


_KeepingRepresenter.add_representer(_AsWritten, _KeepingRepresenter.represent_as_written)


def in_place(preserve_quotes: bool = False) -> YAML:
    """The reader and writer of a file that a command changes in place; with ``preserve_quotes``
    a text keeps its quotes.

    A date is text here, as for the strict loader (issue #438). ruamel.yaml makes a date object of
    it, which fails for a text such as 2001-99-99 and writes some times in other characters."""
    yaml = YAML(typ="rt")
    yaml.Constructor = _KeepingConstructor
    yaml.Representer = _KeepingRepresenter
    if preserve_quotes:
        yaml.preserve_quotes = True
    yaml.width = 4096  # keep the author's line breaks; never re-wrap text
    return yaml
