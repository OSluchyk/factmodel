"""Step 1 of ``docs/adopters/bigquery.md`` names the views that ``fact export-sql`` prints."""

import re
from pathlib import Path

from factmodel.adapters.export import ExportAdapter
from tests.adapters.helpers import source

PAGE = Path(__file__).resolve().parents[2] / "docs" / "adopters" / "bigquery.md"
NUMBERS = ("two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
VIEW = re.compile(r"\b[A-Z][A-Z_]{3,}\b")
# a number and, when one follows in the sentence, the list in brackets that it counts
COUNT = re.compile(rf"\b({'|'.join(NUMBERS)}|\d+)\b(?:[^().]*\(([^)]*)\))?", re.IGNORECASE)


def _paragraph() -> str:
    """The paragraph of step 1 that lists the views."""
    text = PAGE.read_text(encoding="utf-8")
    found = [p for p in text.split("\n\n") if "The file holds one query per" in p]
    assert len(found) == 1
    return found[0]


def _views(text: str) -> set[str]:
    return set(VIEW.findall(text)) - {"INFORMATION_SCHEMA"}


def test_the_guide_names_the_views_the_command_prints() -> None:
    src = source(id="sales-bq", adapter="export", engine="bigquery", location="my-project.sales")
    out = ExportAdapter().export_sql(src)
    # the line above each query names the file, the query names the view
    files = re.findall(r"^-- (\w+)$", out, re.MULTILINE)
    assert files == re.findall(r"INFORMATION_SCHEMA\.(\w+)", out)
    assert _views(_paragraph()) == set(files)


def test_each_count_of_the_guide_is_the_number_of_views_it_counts() -> None:
    text = _paragraph()
    counts = COUNT.findall(text)
    assert counts
    for number, names in counts:
        value = int(number) if number.isdigit() else NUMBERS.index(number.lower()) + 2
        assert value == len(_views(names or text)), (number, names)
