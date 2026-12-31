"""SQL text without its comments: the one reading that the comparison, the script, the bench and
the trace share. A comment is no part of a query, but the parser keeps it on a node, where it
counts in a comparison, reads one after the last ``;`` as a second statement, and does not read
one inside ``GROUP BY``. So it is taken out of the text before the parser sees it."""

from sqlglot.errors import TokenError
from sqlglot.tokens import Tokenizer


def uncommented(text: str) -> str:
    """The text with a space in place of each ``--`` and ``/* */`` comment, and none at its ends.
    What stands in a string or a quoted name is no comment. A text that does not tokenize, holds
    nothing but comments, or starts a command that sqlglot does not read, stays as it is."""
    if "--" not in text and "/*" not in text:
        return text
    try:
        tokens = Tokenizer().tokenize(text)
    except TokenError:
        return text
    out, at = [], 0
    for token in tokens:
        between, end = text[at : token.start], token.end + 1
        if between.lstrip().startswith(("--", "/*")):
            # the rest of a command, as EXPLAIN, is one token that says a wrong start
            if Tokenizer().tokenize(between):
                return text
            between = " "
        out.append(between)
        out.append(text[token.start : end])
        at = end
    return "".join(out).strip() or text
