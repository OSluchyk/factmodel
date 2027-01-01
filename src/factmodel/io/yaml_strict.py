"""Strict YAML loading.

Duplicate keys fail, dates stay strings (a date is data for the schema to check, not a
Python object), and every node keeps its line and column so errors can point at it.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.constructor import RoundTripConstructor
from ruamel.yaml.error import MarkedYAMLError, YAMLError


class _Constructor(RoundTripConstructor):
    """Round-trip constructor that reads timestamps as plain strings."""


_Constructor.add_constructor("tag:yaml.org,2002:timestamp", _Constructor.construct_yaml_str)


class YamlLoadError(ValueError):
    """A YAML file cannot be read. Carries the file, a 1-based line and column, and a hint."""

    def __init__(self, file: str, line: int, column: int, message: str, hint: str) -> None:
        self.file = file
        self.line = line
        self.column = column
        self.message = message
        self.hint = hint
        super().__init__(f"{file}:{line}:{column}: {message} (fix: {hint})")


class NotReadError(YamlLoadError):
    """A file that never reached the YAML reader's rules: it is not UTF-8 text, or it holds a
    value Python refuses (such as a whole number too long, or an escape that names no character).
    The gate reports it as any YAML error; a command that loads the model without the gate stops
    on it."""


@dataclass(frozen=True)
class Document:
    """One loaded YAML document: plain data plus the positions of its nodes."""

    file: str
    data: Any
    tree: Any

    def position(self, location: Sequence[str | int]) -> tuple[int, int]:
        """Return the 1-based (line, column) of the node at ``location``.

        A missing node resolves to the deepest existing parent, so a "required key
        missing" error points at the object that lacks the key. So does a node that a mapping
        takes over with a YAML merge (``<<: *anchor``) beside keys of its own: it has no
        place there, and the mapping that takes it over is named.
        """
        node = self.tree
        line, column = 1, 1
        for step in location:
            if isinstance(node, CommentedMap) and step in node:
                try:
                    pos = node.lc.key(step)
                except KeyError:  # from a merge
                    break
            elif isinstance(node, CommentedSeq) and isinstance(step, int) and 0 <= step < len(node):
                pos = node.lc.item(step)
            else:
                break
            if pos is not None:
                line, column = pos[0] + 1, pos[1] + 1
            node = node[step]
        return line, column


def _yaml() -> YAML:
    yaml = YAML(typ="rt", pure=True)
    yaml.Constructor = _Constructor
    yaml.allow_duplicate_keys = False
    return yaml


def plain(node: Any) -> Any:
    """Convert ruamel's round-trip types to plain dict, list, str, int, float, bool, None."""
    if isinstance(node, dict):
        return {str(key): plain(value) for key, value in node.items()}
    if isinstance(node, list):
        return [plain(value) for value in node]
    if isinstance(node, bool):
        return bool(node)
    if isinstance(node, int):
        return int(node)
    if isinstance(node, float):
        return float(node)
    if isinstance(node, str):
        return str(node)
    return node


def _one_line(message: str) -> str:
    """The message on one line: the YAML library breaks some of its messages in two."""
    return " ".join(message.split())


# Python refuses to turn a whole number of more than 4,300 decimal digits into text, or such
# text into a number. The shortest run of digits that can hold one is 3,500 hexadecimal digits.
_LONG_NUMBER = re.compile(r"[0-9A-Fa-f_]{3500,}")


def _unreadable_value(text: str, file: str, error: Exception) -> NotReadError:
    """The error for a value the YAML library read and Python refused. A whole number too long
    to turn into text is said as that, at the first long run of digits in the file."""
    if "integer string conversion" not in str(error):
        said = _one_line(str(error))
        if len(said) > 240:
            said = f"{said[:240]}..."
        return NotReadError(
            file, 1, 1, f"a value cannot be read: {said}", "check the file is valid YAML"
        )
    found = _LONG_NUMBER.search(text)
    line, column = 1, 1
    if found is not None:
        line = text.count("\n", 0, found.start()) + 1
        column = found.start() - (text.rfind("\n", 0, found.start()) + 1) + 1
    return NotReadError(
        file,
        line,
        column,
        "a whole number of more than 4,300 digits cannot be read",
        "write the value as text in quotes, or write a shorter number",
    )


def loads(text: str, file: str = "<string>") -> Document:
    """Parse one YAML document from ``text``."""
    try:
        tree = _yaml().load(text)
        data = plain(tree)
    except MarkedYAMLError as error:
        mark = error.problem_mark or error.context_mark
        line, column = (mark.line + 1, mark.column + 1) if mark else (1, 1)
        problem = error.problem or "invalid YAML"
        hint = (
            "remove or rename the repeated key"
            if "duplicate" in problem
            else "check indentation and quoting at this position"
        )
        raise YamlLoadError(file, line, column, _one_line(problem), hint) from error
    except YAMLError as error:
        raise YamlLoadError(
            file, 1, 1, _one_line(str(error)), "check the file is valid YAML"
        ) from error
    except RecursionError as error:
        # the parser and the conversion to plain data call themselves once per level
        raise YamlLoadError(
            file, 1, 1, "the file nests too deep to read", "write it with fewer levels of nesting"
        ) from error
    except (ValueError, OverflowError) as error:
        # the parser (a number, or an escape that names no character) or the conversion of a key
        # to text (any number)
        raise _unreadable_value(text, file, error) from error
    return Document(file=file, data=data, tree=tree)


def load(path: Path) -> Document:
    """Parse one YAML file. A file that is not UTF-8 text raises NotReadError, a YamlLoadError,
    so every reader names the file."""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise NotReadError(
            str(path), 1, 1, "the file is not UTF-8 text", "save the file as UTF-8 text"
        ) from error
    return loads(text, str(path))
