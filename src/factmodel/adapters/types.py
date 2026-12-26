"""Map an engine's type text to a neutral type class (D-013).

The mapping works on type names, not engine names, so one table serves every adapter. An
adapter may map a type itself first (for example an engine-specific array notation); anything
unknown is ``other``. The names cover the engines' spellings and every type sqlglot reads
(``sqlglot.expressions.DataType.Type``); the types that are ``other`` on purpose stand in
``OTHER``, each with its reason.
"""

import re

_CLASSES: dict[str, tuple[str, ...]] = {
    "integer": (
        "INT",
        "INTEGER",
        "INT2",
        "INT4",
        "INT8",
        "INT64",
        "SMALLINT",
        "BIGINT",
        "TINYINT",
        "MEDIUMINT",
        "SERIAL",
        "BIGSERIAL",
        "SMALLSERIAL",
        "BYTEINT",
        "INT128",
        "INT256",
        "UINT",
        "UTINYINT",
        "USMALLINT",
        "UMEDIUMINT",
        "UBIGINT",
        "UINT128",
        "UINT256",
        "BIGNUM",
    ),
    "decimal": (
        "NUMERIC",
        "DECIMAL",
        "BIGNUMERIC",
        "BIGDECIMAL",
        "NUMBER",
        "MONEY",
        "SMALLMONEY",
        "DECIMAL32",
        "DECIMAL64",
        "DECIMAL128",
        "DECIMAL256",
        "DECFLOAT",
        "UDECIMAL",
    ),
    "float": ("FLOAT", "FLOAT4", "FLOAT8", "FLOAT64", "REAL", "DOUBLE", "UDOUBLE"),
    "boolean": ("BOOL", "BOOLEAN", "BIT"),
    "text": (
        "STRING",
        "TEXT",
        "VARCHAR",
        "CHAR",
        "CHARACTER",
        "NVARCHAR",
        "NCHAR",
        "CLOB",
        "NCLOB",
        "NTEXT",
        "CITEXT",
        "VARCHAR2",
        "NVARCHAR2",
        "TINYTEXT",
        "MEDIUMTEXT",
        "LONGTEXT",
        "BPCHAR",
        "FIXEDSTRING",
        "NAME",
        "ENUM",
        "ENUM8",
        "ENUM16",
    ),
    "uuid": (
        "UUID",
        "UNIQUEIDENTIFIER",  # the name SQL Server gives it
    ),
    "date": ("DATE", "DATE32"),
    "time": ("TIME", "TIMETZ", "TIME_NS"),
    "timestamp": (
        "TIMESTAMP",
        "TIMESTAMPTZ",
        "TIMESTAMP_NTZ",
        "TIMESTAMP_LTZ",
        "TIMESTAMP_TZ",
        "DATETIME",
        "DATETIME2",
        "DATETIMEOFFSET",
        "SMALLDATETIME",
        "DATETIME64",
        "TIMESTAMPNTZ",
        "TIMESTAMPLTZ",
        "TIMESTAMP_S",
        "TIMESTAMP_MS",
        "TIMESTAMP_NS",
    ),
    "interval": ("INTERVAL",),
    "binary": (
        "BYTES",
        "BYTEA",
        "BLOB",
        "BINARY",
        "VARBINARY",
        "IMAGE",
        "LONGBLOB",
        "RAW",
        "TINYBLOB",
        "MEDIUMBLOB",
        "ROWVERSION",
    ),
    "json": ("JSON", "JSONB", "VARIANT", "OBJECT", "SUPER"),
    "geography": (
        "GEOGRAPHY",
        "GEOMETRY",
        "POINT",
        "POLYGON",
        "GEOGRAPHYPOINT",
        "RING",
        "LINESTRING",
        "MULTILINESTRING",
        "MULTIPOLYGON",
    ),
    "struct": ("STRUCT", "RECORD", "ROW"),
    "array": ("ARRAY", "LIST"),
}
# sqlglot types that are `other` on purpose: no class says what their values are. A type that
# a newer sqlglot adds stands here too, so the class does not depend on the installed release.
OTHER: tuple[str, ...] = (
    "AGGREGATEFUNCTION",  # a partial aggregate state, not a value
    "SIMPLEAGGREGATEFUNCTION",  # the same, for a simple aggregate
    "CHARACTER_SET",  # a character set name, not a column type
    "DATEMULTIRANGE",  # a set of ranges: two bounds per value
    "DATERANGE",  # a range: two bounds per value
    "DYNAMIC",  # any type, decided per value
    "FILE",  # a reference to a staged file
    "HASHTYPE",  # a hash digest with its own type (sqlglot 30.35 and later)
    "HLLSKETCH",  # a sketch for distinct counts, not a value
    "HSTORE",  # key-value pairs without a schema
    "INET",  # a network address
    "INT4MULTIRANGE",  # a set of ranges
    "INT4RANGE",  # a range
    "INT8MULTIRANGE",  # a set of ranges
    "INT8RANGE",  # a range
    "IPADDRESS",  # a network address
    "IPPREFIX",  # a network prefix
    "IPV4",  # a network address
    "IPV6",  # a network address
    "LOWCARDINALITY",  # a storage wrapper around another type
    "MAP",  # key-value pairs
    "NESTED",  # a group of parallel arrays
    "NOTHING",  # a type with no values
    "NULL",  # the type of NULL alone
    "NUMMULTIRANGE",  # a set of ranges
    "NUMRANGE",  # a range
    "RANGE",  # a range
    "REF",  # a reference to a row of another table (sqlglot 30.35 and later)
    "SET",  # a set of labels in one value
    "TDIGEST",  # a sketch for quantiles, not a value
    "TSMULTIRANGE",  # a set of ranges
    "TSRANGE",  # a range
    "TSTZMULTIRANGE",  # a set of ranges
    "TSTZRANGE",  # a range
    "UNION",  # one of several types, decided per value
    "UNKNOWN",  # the type is not known
    "USER-DEFINED",  # a type the engine's user defined
    "VECTOR",  # an embedding: an array of fixed length
    "XML",  # a document
    "YEAR",  # a year: neither a date nor a count
)
_BY_NAME = {name: cls for cls, names in _CLASSES.items() for name in names}


def type_class(type_text: str) -> str:
    """The neutral class of an engine type, from its text."""
    text = type_text.strip().upper()
    if text.endswith("[]") or text.startswith("ARRAY<"):
        return "array"
    if text.startswith("STRUCT<") or text.startswith("ROW("):
        return "struct"
    base = re.split(r"[\s(<]", text, maxsplit=1)[0]
    return _BY_NAME.get(base, "other")


_LIST = re.compile(r"^(.+?)\s*\[\s*\d*\s*\]$", re.DOTALL)


def element(type_text: str) -> str | None:
    """The element type of a list written ``x[]`` or ``x[3]``, as a catalog writes it, or with
    whitespace inside the brackets (``x[ ]``), as a file may write it; None for any other
    text. A snapshot holds a list as its element with ``repeated: true``."""
    match = _LIST.match(type_text.strip())
    return match.group(1) if match else None
