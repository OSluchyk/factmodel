"""Step 1 of ``docs/adopters/bigquery.md`` names the views that ``fact export-sql`` prints."""

import re
from pathlib import Path

from factmodel.adapters.export import ExportAdapter
from tests.adapters.helpers import source

PAGE = Path(__file__).resolve().parents[2] / "docs" / "adopters" / "bigquery.md"
NUMBERS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
VIEW = re.compile(r"`([A-Z][A-Z_]+)`")
COUNTED = re.compile(r"the (\w+) [\w ]+ \(([^)]*)\)")


def _paragraph() -> str:
    """The paragraph of step 1 that lists the views."""
    found = [
        p
        for p in PAGE.read_text(encoding="utf-8").split("\n\n")
        if p.strip().startswith("The file holds one query per `INFORMATION_SCHEMA` view:")
    ]
    assert len(found) == 1
    return found[0].replace("`INFORMATION_SCHEMA`", "", 1)


def test_the_guide_names_the_views_the_command_prints() -> None:
    src = source(id="sales-bq", adapter="export", engine="bigquery", location="my-project.sales")
    printed = re.findall(r"INFORMATION_SCHEMA\.([A-Z_]+)", ExportAdapter().export_sql(src))
    assert printed
    assert sorted(VIEW.findall(_paragraph())) == sorted(printed)


def test_each_count_of_the_guide_is_the_length_of_its_list() -> None:
    text = _paragraph()
    lists = COUNTED.findall(text)
    # every view stands in a counted list
    assert [v for _, names in lists for v in VIEW.findall(names)] == VIEW.findall(text)
    for number, names in lists:
        assert NUMBERS.index(number) == len(VIEW.findall(names)), names
