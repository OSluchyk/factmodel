"""The YAML emitter of the files that FactModel writes in lines of 80 columns."""

import io
import sys
from typing import Any

from ruamel.yaml.emitter import Emitter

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
