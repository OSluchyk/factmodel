"""Why a query failed, without the text of the engine: a code, and for the common codes an
explanation of our own (spec/VOCABULARY.md, section 9). The text of an engine can hold a value of
a table, and that of a driver an address, so no part of either is ever given. A SQLSTATE
is given as it is, also one that a function of the database chose."""

import inspect
import re

SQLSTATE = re.compile(r"[0-9A-Z]{5}")
SQLITE_NAME = re.compile(r"SQLITE_[A-Z0-9_]+")
CLASS_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

NO_TABLE = "no table or view of this name"
NO_COLUMN = "no column of this name"
AMBIGUOUS = "a column name that more than one table of the query has"
NOT_ACCEPTED = "SQL that the engine does not accept as written"

EXPLANATIONS = {
    "SQLSTATE 42883": "no function or operator of this name takes arguments of these types",
    "SQLSTATE 42P01": NO_TABLE,
    "SQLSTATE 42703": NO_COLUMN,
    "SQLSTATE 42702": AMBIGUOUS,
    "SQLSTATE 42601": NOT_ACCEPTED,
    "SQLSTATE 42803": "a column that is neither grouped nor aggregated, or an aggregate where "
    "none is allowed",
    "SQLSTATE 22P02": "a value that cannot be read as the type asked for",
    "SQLSTATE 22012": "a division by zero",
    "SQLSTATE 22003": "a number out of the range of its type",
    "SQLSTATE 21000": "a subquery gave more than one row where one value is asked for",
    "SQLITE_CANTOPEN": "a database file that could not be opened",
    "CatalogException": "no table, view, function, type or schema of this name",
    "BinderException": "the engine read the SQL and cannot resolve a part of it: a name, a type, "
    "a grouping or a position",
    "ParserException": NOT_ACCEPTED,
    "ConversionException": "a value that cannot be converted to the type asked for",
    "IOException": "a file that the engine could not open or read",
    "NoSuchModuleError": "an engine that no installed driver serves",
}
# SQLite has one code for these: how its text begins, and how it ends, tells them apart
SQLITE_ERROR = "SQLITE_ERROR"
SQLITE_TEXTS = (
    ("no such function:", "", "no function of this name"),
    ("no such table:", "", NO_TABLE),
    ("no such column:", "", NO_COLUMN),
    ("ambiguous column name:", "", AMBIGUOUS),
    ("near ", ": syntax error", NOT_ACCEPTED),
)


def _whole(form: re.Pattern[str], value: object) -> str | None:
    """``value`` when it is a text that has the form from its first character to its last."""
    found = form.fullmatch(value) if isinstance(value, str) else None
    return found[0] if found else None


_ABSENT = object()


def _attribute(error: BaseException, name: str) -> object:
    """The attribute, or None when the error has none of this name. Any value but None is taken
    as Python gives it. Without one, an ``AttributeError`` says that the read failed when the
    error or its class declares the attribute, or when it does not name this attribute; if not,
    the attribute counts as absent. What else a read raises is passed on."""
    declared = inspect.getattr_static(error, name, _ABSENT) is not _ABSENT
    try:
        value = getattr(error, name)
    except AttributeError as failed:
        if declared or failed.name != name:
            raise
        return None
    if value is None and declared:
        object.__getattribute__(error, name)  # raises when ``__getattr__`` hid a failed read
    return value


def _code(error: BaseException) -> str:
    if state := _whole(SQLSTATE, _attribute(error, "sqlstate")):
        return f"SQLSTATE {state}"
    return (
        _whole(SQLITE_NAME, _attribute(error, "sqlite_errorname"))
        or _whole(CLASS_NAME, type(error).__name__)
        or "error"
    )


def _explanation(code: str, error: BaseException) -> str | None:
    if code != SQLITE_ERROR:
        return EXPLANATIONS.get(code)
    text = str(error)  # compared, never given
    for start, end, why in SQLITE_TEXTS:
        if text.startswith(start) and text.endswith(end):
            return why
    return None


def cause(raised: BaseException) -> str | None:
    """``<code>`` or ``<code> (<explanation>)`` of the error that SQLAlchemy keeps in ``orig``,
    or of the raised error when it wraps none. None when the error cannot be read."""
    try:
        wrapped = _attribute(raised, "orig")
        error = wrapped if isinstance(wrapped, BaseException) else raised
        code = _code(error)
        why = _explanation(code, error)
    except KeyboardInterrupt:  # of the person at the terminal
        raise
    except BaseException:  # an attribute or a text that raises when it is read, whatever it raises
        return None
    return f"{code} ({why})" if why else code
