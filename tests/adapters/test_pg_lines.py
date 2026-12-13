"""PostgreSQL lines that are not SQL: psql commands and COPY rows. Such a line counts only
where it begins outside a string, a quoted name, a dollar-quoted body and a comment. The texts
are built from known pieces, so each case says where every line must end up."""

import random

import pytest

from factmodel.adapters.base import AdapterError
from factmodel.adapters.git import _no_rows, read_ddl

# Lines that read like what a dump holds that is not SQL.
_LOOKALIKES = [
    "COPY public.t (a) FROM stdin;",
    "\\connect other",
    "\\restrict abc123",
    "\\.",
]

# Each quote kind: how it opens and how it closes. What sits between is never touched.
_QUOTES = [
    ("'", "'"),
    ("E'it\\'s ", "'"),
    ("e'a\\\\", "'"),
    ("'it''s ", "'"),
    ('"', '"'),
    ("$$", "$$"),
    ("$body$", "$body$"),
    ("$a1$", "$a1$"),
    ("/*", "*/"),
    ("/* /* nested */ ", "*/"),
    ("U&'", "'"),
]


def _quoted(open_: str, close: str, inside: str) -> str:
    return f"COMMENT ON TABLE t IS {open_}\n{inside}\n{close};\n"


@pytest.mark.parametrize(("open_", "close"), _QUOTES)
@pytest.mark.parametrize("inside", _LOOKALIKES)
def test_a_lookalike_inside_a_quote_is_left_as_it_is(open_: str, close: str, inside: str) -> None:
    text = "\\restrict k\n" + _quoted(open_, close, inside) + "\\unrestrict k\n"
    out = _no_rows(text, "postgres")
    assert len(out) == len(text)
    assert out.splitlines()[2] == inside
    # the real psql lines around it are blank
    assert out.splitlines()[0].strip() == ""
    assert out.splitlines()[-1].strip() == ""


@pytest.mark.parametrize(("open_", "close"), _QUOTES)
def test_a_real_line_after_a_closed_quote_is_passed_over(open_: str, close: str) -> None:
    text = (
        _quoted(open_, close, "x")
        + "COPY t (a) FROM stdin;\nrow\n\\.\n\\connect db\nCREATE TABLE z (id INT);\n"
    )
    out = _no_rows(text, "postgres")
    lines = out.splitlines()
    assert lines[3] == "COPY t (a) FROM stdin;"
    assert lines[4].strip() == "" and lines[5].strip() == "" and lines[6].strip() == ""
    assert lines[7] == "CREATE TABLE z (id INT);"


def test_a_dollar_sign_inside_a_name_opens_no_quote() -> None:
    # a$b$ is one name; the line after it is a psql command
    text = "SELECT a$b$ FROM t;\n\\connect x\n"
    assert _no_rows(text, "postgres").splitlines()[1].strip() == ""


def test_a_word_that_ends_in_e_before_a_string_takes_no_escapes() -> None:
    # date'...\' closes at the quote after the backslash; E'...' would not
    text = "SELECT date'a\\';\n\\connect x\n"
    assert _no_rows(text, "postgres").splitlines()[1].strip() == ""
    text = "SELECT E'a\\';\n\\connect x\n';\n"
    assert _no_rows(text, "postgres").splitlines()[1] == "\\connect x"


def test_a_comment_line_holds_a_lookalike_on_the_next_line_only() -> None:
    text = "-- COPY t (a) FROM stdin;\n\\connect x\n"
    out = _no_rows(text, "postgres").splitlines()
    assert out[0].startswith("-- COPY") and out[1].strip() == ""


@pytest.mark.parametrize("seed", range(20))
def test_pieces_in_any_order_keep_every_place(seed: int) -> None:
    rng = random.Random(seed)
    pieces: list[tuple[str, bool]] = []  # (text, whether its lines are blanked)
    for _ in range(12):
        kind = rng.randrange(4)
        if kind == 0:
            open_, close = rng.choice(_QUOTES)
            pieces.append((_quoted(open_, close, rng.choice(_LOOKALIKES)), False))
        elif kind == 1:
            pieces.append((rng.choice(["\\connect a\n", "\\set x 1\n", "\\restrict q\n"]), True))
        elif kind == 2:
            pieces.append((f"CREATE TABLE t{rng.randrange(99)} (id INT);\n", False))
        else:
            pieces.append(("COPY t (a) FROM stdin;\n", False))
            pieces.append(("1\tCREATE TABLE x;\n\\connect y\n", True))
            pieces.append(("\\.\n", True))
    text = "".join(p for p, _ in pieces)
    want = "".join(
        "".join(" " if c not in "\r\n" else c for c in p) if blank else p for p, blank in pieces
    )
    assert _no_rows(text, "postgres") == want


def test_lines_are_looked_for_in_postgresql_only() -> None:
    text = "\\connect x\nCREATE TABLE t (id INT);\n"
    assert _no_rows(text, "mysql") == text
    objects, _ = read_ddl(text, "postgres", True)
    assert [o["name"] for o in objects] == ["t"]


def test_a_copy_head_inside_a_string_opens_no_block() -> None:
    text = "INSERT INTO t VALUES ('a\nCOPY x (a) FROM stdin;\nb');\nCREATE TABLE z (id INT);\n"
    objects, _ = read_ddl(text, "postgres", True)
    assert [o["name"] for o in objects] == ["z"]


def test_a_copy_block_with_no_end_still_stops() -> None:
    with pytest.raises(AdapterError, match=r"^2:1: COPY"):
        _no_rows("SELECT 1;\nCOPY t (a) FROM stdin;\n1\n", "postgres")


@pytest.mark.parametrize(
    "after",
    ["\\connect shop\n", "COPY a (id, s) FROM stdin;\n1\tit's\n\\.\n"],
    ids=["before a psql line", "before a COPY block"],
)
def test_a_comment_that_holds_a_quote_opens_no_string(after: str) -> None:
    # the quote of "it's" is inside a comment: the line after it is still a line of its own
    ddl = f"CREATE TABLE a (id int, s text);\n-- it's a note\n{after}CREATE TABLE b (id int);\n"
    objects, _ = read_ddl(ddl, "postgres", True)
    assert [o["name"] for o in objects] == ["a", "b"]
