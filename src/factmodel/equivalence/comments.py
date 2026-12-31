"""SQL text without its comments: the one reading that the comparison, the script, the bench and
the trace share. A comment is no part of a query, but the parser keeps it on a node, where it
counts in a comparison, reads one after the last ``;`` as a second statement, and does not read
one inside ``GROUP BY``. So it is taken out of the text before the parser sees it."""

from typing import Any, ClassVar

from sqlglot.errors import TokenError
from sqlglot.tokens import Tokenizer


class _Words(Tokenizer):
    """The neutral tokenizer with no commands: it gives what follows a word such as ``EXPLAIN`` or
    ``FETCH`` token by token, where it would give it as one string whose start is not the true
    one. So nothing but space and comments stands between two tokens."""

    COMMANDS: ClassVar[set[Any]] = set()


def uncommented(text: str) -> str:
    """The text with a space in place of the ``--`` and ``/* */`` comments between two words, and
    none of those at its ends. What stands in a string or a quoted name is no comment, and an
    optimizer hint after ``SELECT`` is kept. A text that does not tokenize, or holds nothing but
    comments, stays as it is."""
    if "--" not in text and "/*" not in text:
        return text
    try:
        tokens = _Words().tokenize(text)
    except TokenError:
        return text
    out, at = [], 0
    for token in tokens:
        between, end = text[at : token.start], token.end + 1
        out.append(" " if between.lstrip().startswith(("--", "/*")) else between)
        out.append(text[token.start : end])
        at = end
    return "".join(out).strip() or text
