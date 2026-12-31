"""Step 1 of ``docs/adopters/bigquery.md`` names the views that ``fact export-sql`` prints.

The paragraph is matched whole, so no other view or count can stand in it unseen. Who rewrites
the paragraph changes ``PARAGRAPH`` with it."""

import re
from pathlib import Path

from factmodel.adapters.export import ExportAdapter
from tests.adapters.helpers import source

PAGE = Path(__file__).resolve().parents[2] / "docs" / "adopters" / "bigquery.md"
NUMBERS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
PARAGRAPH = re.compile(
    r"   The file holds one query per `INFORMATION_SCHEMA` view: "
    r"the (\w+) standard views \(([^()]*)\) and the (\w+) BigQuery extras \(([^()]*)\)\. "
    r"They read metadata only, never a data row\."
)


def test_the_guide_names_and_counts_the_views_the_command_prints() -> None:
    src = source(id="sales-bq", adapter="export", engine="bigquery", location="my-project.sales")
    out = ExportAdapter().export_sql(src)
    # after the head, each block is a line that names the file and a query that names the view
    blocks = out.strip().split("\n\n")[1:]
    printed = [block.splitlines()[0].removeprefix("-- ") for block in blocks]
    assert printed == re.findall(r"INFORMATION_SCHEMA\.(\w+)", out)

    paragraphs = PAGE.read_text(encoding="utf-8").split("\n\n")
    found = [match for p in paragraphs if (match := PARAGRAPH.fullmatch(p))]
    assert len(found) == 1, "step 1 has another text: change PARAGRAPH with it"
    standard_count, standard, extra_count, extra = found[0].groups()
    lists = [text.split(", ") for text in (standard, extra)]
    assert sorted(lists[0] + lists[1]) == sorted(f"`{view}`" for view in printed)
    assert [standard_count, extra_count] == [NUMBERS[len(names)] for names in lists]
