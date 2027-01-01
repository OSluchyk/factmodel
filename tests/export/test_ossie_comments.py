"""The Ossie export of a measure whose expression ends with a line comment or a semicolon: the
text stands inside an aggregate, and neither may cut off its closing parenthesis."""

from pathlib import Path
from typing import Any

import pytest
import sqlglot
import yaml

from factmodel.export import Export, ossie
from tests.export.test_dbt_joins import _copy
from tests.export.test_export import LAYERS

LAYER = LAYERS["chinook"]
QUANTITY, PRICE = "invoice_line.Quantity", "invoice_line.UnitPrice"
VERSIONS = sorted(ossie.SPECS)


def _export(root: Path, text: str, aggregation: str, version: str) -> Export:
    def edit(layer: dict[str, Any]) -> None:
        layer["status"] = "draft"
        layer["measures"][1] |= {"expression": text, "aggregation": aggregation}

    return ossie.export(_copy(root, "chinook", layer=edit), LAYER, version)


def _taken_out(result: Export) -> tuple[str, dict[str, Any]]:
    """The expression of the edited measure, and the document without it."""
    doc = yaml.safe_load(result.files[f"{LAYER}.ossie.yaml"])
    model = doc if "metrics" in doc else doc["semantic_model"][0]
    (entry,) = model["metrics"][1]["expression"]["dialects"]
    return entry.pop("expression"), doc


@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize(
    ("aggregation", "text", "bare", "comments"),
    [
        ("sum", f"{QUANTITY} -- units", f"SUM({QUANTITY})", ["units"]),
        ("sum", f"{QUANTITY} -- a\n* {PRICE} -- b", f"SUM({QUANTITY} * {PRICE})", ["a", "b"]),
        ("sum", f"{QUANTITY} -- it's a) + (1", f"SUM({QUANTITY})", ["it's a) + (1"]),
        ("count_distinct", f"{QUANTITY} -- units", f"COUNT(DISTINCT {QUANTITY})", ["units"]),
        ("sum", f"{QUANTITY};", f"SUM({QUANTITY})", []),
        ("sum", f"{QUANTITY} ;;", f"SUM({QUANTITY})", []),
        ("sum", f"{QUANTITY}; -- a;b", f"SUM({QUANTITY})", ["a;b"]),
        ("sum", f"{QUANTITY} -- a\n; -- b", f"SUM({QUANTITY})", ["a", "b"]),
    ],
)
def test_the_end_of_the_text_does_not_cut_off_the_aggregate(
    tmp_path: Path, aggregation: str, text: str, bare: str, comments: list[str], version: str
) -> None:
    result = _export(tmp_path / "text", text, aggregation, version)
    plain = _export(tmp_path / "plain", QUANTITY, aggregation, version)
    expression, rest = _taken_out(result)
    assert sqlglot.parse_one(expression).sql(comments=False) == bare
    assert [c for c in comments if f"/* {c} */" not in expression] == []
    assert "--" not in expression and "\n" not in expression
    # the parser reads over a semicolon at the end, so it is looked for in the text
    for comment in comments:
        expression = expression.replace(f"/* {comment} */", "")
    assert ";" not in expression
    assert (rest, result.warnings) == (_taken_out(plain)[1], plain.warnings)


@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize(
    ("aggregation", "text", "expected"),
    [
        ("sum", QUANTITY, f"SUM({QUANTITY})"),
        ("sum", f"{QUANTITY} /* a; b */", f"SUM({QUANTITY} /* a; b */)"),
        ("sum", f"{QUANTITY} -- a\n* {PRICE}", f"SUM({QUANTITY} /* a */ * {PRICE})"),
        ("none", f"SUM({QUANTITY}) -- units", f"SUM({QUANTITY}) /* units */"),
        ("none", f"SUM({QUANTITY});", f"SUM({QUANTITY})"),
    ],
)
def test_a_text_that_was_exported_is_written_as_before(
    tmp_path: Path, aggregation: str, text: str, expected: str, version: str
) -> None:
    assert _taken_out(_export(tmp_path, text, aggregation, version))[0] == expected
