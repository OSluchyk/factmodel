"""Strict YAML loading.

Duplicate keys fail, dates stay strings (a date is data for the schema to check, not a
Python object), and every node keeps its line and column so errors can point at it.
"""

import re
import warnings
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.constructor import ConstructorError, RoundTripConstructor
from ruamel.yaml.error import MarkedYAMLError, YAMLError, YAMLWarning

# The library warns about texts that YAML allows, such as one with an anchor name used twice. That
# is no finding, and no command prints it. This filter holds for the whole process: it is for the
# readers that load a file with the library itself to write it back. ``loads`` has its own.
warnings.simplefilter("ignore", YAMLWarning)


class _Constructor(RoundTripConstructor):
    """Round-trip constructor that reads timestamps as plain strings."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # first, since the library can hand this object out before it is whole
        self._begun: list[Any] = []
        super().__init__(*args, **kwargs)

    def construct_unknown(self, node: Any) -> Any:
        """The generator of the library for a node whose tag it keeps (one it does not know, or
        one such as ``!!str``), noted so that ``close`` finds it. It is no generator around that
        one, which would take a frame of Python's stack for each level."""
        made = super().construct_unknown(node)
        self._begun.append(made)
        return made

    def close(self) -> None:
        """Close what a load that failed left unfinished. The library's generator answers that
        with an error; without this, Python prints it with a traceback on standard error."""
        for made in self._begun:
            with suppress(ConstructorError):
                made.close()


_Constructor.add_constructor(None, _Constructor.construct_unknown)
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


def _said(message: str) -> str:
    """The text of an error that is not the YAML library's own, on one line and cut."""
    said = _one_line(message)
    return f"{said[:240]}..." if len(said) > 240 else said


# Python refuses to turn a whole number of more than 4,300 decimal digits into text, or such
# text into a number. The shortest run of digits that can hold one is 3,500 hexadecimal digits.
_LONG_NUMBER = re.compile(r"[0-9A-Fa-f_]{3500,}")


def _unreadable_value(text: str, file: str, error: Exception) -> NotReadError:
    """The error for a value the YAML library read and Python refused. A whole number too long
    to turn into text is said as that, at the first long run of digits in the file."""
    if "integer string conversion" not in str(error):
        return NotReadError(
            file,
            1,
            1,
            f"a value cannot be read: {_said(str(error))}",
            "check the file is valid YAML",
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


@contextmanager
def _quiet(yaml: YAML) -> Iterator[None]:
    """For a load with ``yaml``: no warning of the library leaves it, and what it leaves unfinished
    is closed. No function around the load, which would take a frame of Python's stack from it."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", YAMLWarning)
        try:
            yield
        except BaseException:
            yaml.constructor.close()
            raise


def _place_in_the_library(error: Exception) -> list[Any] | None:
    """Where the code of the YAML library ended in ``error``: its class and the calls that led
    there. None for an error that ``loads`` does not take as a failure of that code: one with a
    class of its own, one that ``loads`` names otherwise, a lack of memory, of a file or of a
    module, and one with a call of other code in its traceback, such as a signal handler."""
    if type(error).__module__ != "builtins" or isinstance(
        error, (ValueError, RecursionError, MemoryError, OSError, ImportError)
    ):
        return None
    calls: list[Any] = [type(error)]
    call = error.__traceback__
    while call is not None:
        module = str(call.tb_frame.f_globals.get("__name__"))
        if module != __name__ and module.partition(".")[0] != "ruamel":
            return None
        # the line, since Python may count the instruction in another way once the code is warm
        calls.append((call.tb_frame.f_code, call.tb_lineno))
        call = call.tb_next
    return calls


def _library_failed(text: str, file: str, error: Exception) -> YamlLoadError:
    """The error for a text that the code of the YAML library fails on. Its error carries no mark
    of the place, as a MarkedYAMLError does."""
    if isinstance(error, OverflowError):
        # a number too large for a float, or on Python 3.12 an escape above \U7FFFFFFF, which
        # later versions say as a ValueError
        return _unreadable_value(text, file, error)
    name = type(error).__name__
    cause = f"{name}: {error}" if str(error) else name
    return YamlLoadError(
        file,
        1,
        1,
        f"the file, a value or a key of it cannot be read as YAML ({_said(cause)})",
        "take parts of the file out until it reads, to find the place; often it is a tag such "
        "as !!bool, a key that is not plain text, a text such as +_ without quotes, or a "
        "comment between a key and its value",
    )


def loads(text: str, file: str = "<string>") -> Document:
    """Parse one YAML document from ``text``. A text that does not read raises YamlLoadError,
    also when the YAML library fails on it with an error that is not its own.

    The library has no list of the errors its code can end in on a text. So a text that its code
    fails on is loaded again. An error that comes twice at the same place is taken as said of the
    text, which can be wrong when the library is damaged or changed. One that does not, such as
    a stop that another thread sends, passes through, unless a later load names a fault of the
    text. Taken as said of the text are also a ValueError, a RecursionError
    and a YAMLError, whoever raises them, and what is raised while the library builds a node whose
    tag it keeps, when it puts an error of its own in its place."""
    failures: list[tuple[Exception, list[Any]]] = []
    try:
        while True:  # here and not in a function, so that each load has as much stack
            yaml = _yaml()
            try:
                with _quiet(yaml):
                    tree = yaml.load(text)
            except Exception as error:
                place = _place_in_the_library(error)
                if place is None:
                    raise
                failures.append((error, place))
            else:
                if failures:
                    raise failures[0][0]
                break
            last, place = failures[-1]
            elsewhere = [error for error, other in failures if other != place]
            if len(failures) - len(elsewhere) == 2:
                if elsewhere:
                    raise elsewhere[0]
                raise _library_failed(text, file, last) from last
            if len(failures) == 3:
                raise failures[0][0]
        data = plain(tree)
    except YamlLoadError:
        raise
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
    except ValueError as error:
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
