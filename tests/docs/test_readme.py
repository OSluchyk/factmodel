"""The first screen of ``README.md``, which is also the text PyPI shows and the home page of
the site: every link absolute, every number bound to what gives it, the install line the one
the package answers to."""

import importlib.util
import re
import tomllib
from pathlib import Path
from types import ModuleType

import pytest

import factmodel
from tests.docs.blocks import FENCE

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "README.md"
KEPT = ROOT / "tests" / "fixtures" / "demo" / "output.txt"
QCEW = ROOT / "examples" / "qcew"
WAGES = QCEW / "measurements" / "avg-weekly-wage-average-of-rows"
HAZARD = QCEW / "registers" / "hazards" / "H-0002.yaml"
SITE_URL = "https://osluchyk.github.io/factmodel/"
GITHUB = re.compile(r"https://github\.com/OSluchyk/factmodel/(blob|tree)/([^/]+)/(.+)")
LINK = re.compile(r"\]\(([^)\s]+)\)")
AUTOLINK = re.compile(r"<([a-z]+:[^>\s]+)>")


def _text() -> str:
    return README.read_text(encoding="utf-8")


def _prose(text: str) -> str:
    """The text with its fenced blocks taken out."""
    return FENCE.sub("", text)


def _first_screen() -> str:
    """From the top to the section after "What it is not"."""
    text = _text()
    return text[: text.index("\n## Next\n")]


def _links() -> list[str]:
    prose = _prose(_text())
    return LINK.findall(prose) + AUTOLINK.findall(prose)


def _hooks() -> ModuleType:
    spec = importlib.util.spec_from_file_location("site_hooks", ROOT / "docs/_site/hooks.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _wage_rows() -> dict[int, tuple[str, int]]:
    """``n -> (what, avg_weekly_wage)`` of the kept measurement."""
    rows = {}
    for line in (WAGES.with_suffix(".txt")).read_text(encoding="utf-8").splitlines()[2:]:
        n, what, value = (part.strip() for part in line.split("|"))
        rows[int(n)] = (what, int(value))
    return rows


def test_every_link_is_absolute() -> None:
    """PyPI shows the README with no repository around it: a relative link leads nowhere."""
    links = _links()
    assert len(links) > 20
    assert [link for link in links if not link.startswith("https://")] == []


def test_every_github_link_names_this_release_and_a_file_it_holds() -> None:
    version = f"v{factmodel.__version__}"
    for link in _links():
        if not link.startswith("https://github.com/OSluchyk/"):
            continue
        found = GITHUB.fullmatch(link)
        assert found, f"not a file or folder at a tag: {link}"
        kind, tag, path = found.groups()
        assert tag == version, f"{link} names {tag}, not {version}"
        target = ROOT / path
        assert target.is_file() if kind == "blob" else target.is_dir(), link


# writes docs/_site/pages, as test_docs.py does: one worker of pytest-xdist runs both
@pytest.mark.xdist_group("site_pages")
def test_every_site_link_is_a_page_of_the_site() -> None:
    hooks = _hooks()
    hooks.assemble()
    site = [link for link in _links() if link.startswith(SITE_URL)]
    assert len(site) > 10
    assert [link for link in site if hooks.page_of(link) is None] == []


def test_the_install_line_is_the_package() -> None:
    (first, *_) = [body for lang, body in FENCE.findall(_first_screen()) if lang == "bash"]
    assert first.strip().splitlines() == ["pip install factmodel", "fact demo"]
    assert "git+" not in _first_screen()


def test_the_demo_block_is_the_first_question_of_the_kept_text() -> None:
    (shown,) = [body for lang, body in FENCE.findall(_first_screen()) if lang == "text"]
    kept = KEPT.read_text(encoding="utf-8")
    assert shown.rstrip("\n") == kept[: kept.index("\n2. ")].rstrip("\n")


def test_the_two_wages_are_the_measurement_and_the_hazard() -> None:
    rows = _wage_rows()
    published, formula, average = rows[1][1], rows[2][1], rows[3][1]
    (count,) = re.findall(r"over the (\d+) county rows", rows[3][0])
    assert published == formula
    sentence = (
        f"The {count} county rows of Maryland average a weekly wage of {average:,} for private "
        f"employment in the first quarter of 2025. BLS publishes {published:,} for the state. "
        f"The model holds the formula that gives {formula:,}, and the reason an average of the "
        "rows does not"
    )
    assert sentence in " ".join(_first_screen().split())
    hazard = " ".join(HAZARD.read_text(encoding="utf-8").split())
    assert f"the state row says {published:,}" in hazard
    assert f"the plain average of the {count} county values is {average:,}" in hazard
    # the words of the sentence are the filter of the measurement
    sql = WAGES.with_suffix(".sql").read_text(encoding="utf-8")
    for words in ("substr(area_fips, 1, 2) = '24'", "own_code = '5'", "year = '2025'", "qtr = '1'"):
        assert words in sql


def test_every_number_of_the_first_screen_is_bound() -> None:
    """Outside the demo block and the sentence on wages the first screen names no number."""
    screen = _prose(_first_screen())
    wages = screen[screen.index("On published data the gap") :]
    wages = wages[: wages.index("\n\n")]
    rest = screen.replace(wages, "")
    assert re.findall(r"\d", rest) == []


def test_no_sentence_says_how_often_an_agent_is_wrong() -> None:
    screen = _first_screen().lower()
    for words in ("%", "percent", "how often", "accuracy", "makes it right", "fixes"):
        assert words not in screen


def test_the_pypi_text_is_this_file() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["readme"] == "README.md"


def test_the_package_says_what_a_reader_gets() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    summary = project["description"]
    assert summary.startswith("An evidence-backed semantic layer for text-to-SQL and AI agents:")
    assert len(summary) <= 200
    screen = " ".join(_first_screen().split())
    assert "is an evidence-backed semantic layer for text-to-SQL:" in screen
    for words in ("measured on your data", "known answers", "in CI"):
        assert words in summary
    for words in ("probes measure each one on your data", "reproduces known answers", "in CI"):
        assert words in screen
    for words in (
        "semantic layer",
        "semantic model",
        "data modeling",
        "text-to-SQL",
        "AI agents",
        "data quality",
        "dbt",
        "Apache Ossie",
    ):
        assert words in project["keywords"]


def test_the_preview_picture_is_1280_by_640() -> None:
    data = (ROOT / "docs" / "assets" / "social-preview.png").read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    assert (width, height) == (1280, 640)
