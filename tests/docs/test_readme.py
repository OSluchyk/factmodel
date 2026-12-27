"""The first screen of ``README.md``, which is also the text PyPI shows and the home page of
the site: every link absolute, every number bound to what gives it, the install line the one
the package answers to."""

import hashlib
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
SITE_URL = "https://osluchyk.github.io/factmodel/"
GITHUB = re.compile(r"https://github\.com/OSluchyk/factmodel/(blob|tree)/([^/]+)/(.+)")
LINK = re.compile(r"\]\(([^)\s]+)\)")
AUTOLINK = re.compile(r"<([a-z]+:[^>\s]+)>")
RAW = re.compile(r"https://raw\.githubusercontent\.com/OSluchyk/factmodel/([0-9a-f]{40})/(.+)")
# the picture as the commit in its address holds it: after a change of the file, name the
# commit that holds the new one in the README, and its digest here
DIAGRAM = "15c06353d29d99f0d415f0db1a56130eb011f7c77cb12540922bd4bfd2aae0f8"
DIAGRAM_COMMIT = "6c95d851cbfd694af326e44ff370ac5370c803d9"


def _text() -> str:
    return README.read_text(encoding="utf-8")


def _prose(text: str) -> str:
    """The text with its fenced blocks taken out."""
    return FENCE.sub("", text)


def _first_screen() -> str:
    """From the introduction through the steps that build, use and maintain a model."""
    text = _text()
    return text[: text.index("\n## Connect a database\n")]


def _links() -> list[str]:
    prose = _prose(_text())
    return LINK.findall(prose) + AUTOLINK.findall(prose)


def _hooks() -> ModuleType:
    spec = importlib.util.spec_from_file_location("site_hooks", ROOT / "docs/_site/hooks.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


def test_every_number_of_the_first_screen_is_bound() -> None:
    """Outside the demo block the first screen names no number."""
    screen = re.sub(r"^[1-3]\. (?=\*\*)", "", _prose(_first_screen()), flags=re.M)
    assert re.findall(r"\d", LINK.sub("", screen)) == []


def test_no_sentence_says_how_often_an_agent_is_wrong() -> None:
    screen = _first_screen().lower()
    for words in ("%", "percent", "how often", "accuracy", "makes it right", "fixes"):
        assert words not in screen


def test_the_text_does_not_address_the_reader() -> None:
    """The tool or the model is the subject of a sentence, a step is an imperative."""
    assert re.findall(r"\b(?:you|your|yours|yourself)\b", _prose(_text()), re.I) == []


def test_the_pypi_text_is_this_file() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["readme"] == "README.md"


def test_the_package_says_what_a_reader_gets() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    summary = project["description"]
    assert summary.startswith("An evidence-backed semantic layer for text-to-SQL and AI agents:")
    assert len(summary) <= 200
    screen = " ".join(_first_screen().split())
    for words in ("measured on your data", "known answers", "in CI"):
        assert words in summary
    # the purpose is the first paragraph, what the tool does the first list
    purpose = _text().split("\n\n")[1]
    for words in ("semantic model of a database", "AI agents", "text-to-SQL", "metric"):
        assert words in purpose
    for words in ("on the data", "known answers", "in CI", "dbt or Apache Ossie"):
        assert words in screen[: screen.index("## Try it")]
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


def test_the_diagram_is_the_file_of_the_commit_it_names() -> None:
    """The test of the links reads github.com only, and a wrong address shows an empty frame."""
    pictures = re.findall(r"!\[[^\]]+\]\(([^)\s]+)\)", _text())
    assert len(pictures) == 1
    found = RAW.fullmatch(pictures[0])
    assert found, f"not a file at a commit: {pictures[0]}"
    commit, path = found.groups()
    assert commit == DIAGRAM_COMMIT
    assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == DIAGRAM


def test_the_diagram_names_the_steps_and_the_databases_of_the_page() -> None:
    picture = (ROOT / "docs" / "assets" / "how-it-works.svg").read_text(encoding="utf-8")
    words = re.findall(r"<text[^>]*>([^<]+)</text>", picture)
    drawn = [words[at + 1] for at, word in enumerate(words) if re.fullmatch(r"\d", word)]
    assert drawn == re.findall(r"^[1-3]\. \*\*(.+?)\.\*\*", _first_screen(), re.M)
    assert len(drawn) == 6
    databases = " ".join(words[words.index("Database") + 1 : words.index("Use case")])
    assert databases.split(", ") == re.findall(r'^\| (\w+) \| `pip install "', _text(), re.M)


def test_the_install_lines_name_the_extras_of_their_database() -> None:
    """An engine extra holds its driver only, so each line names ``sql`` too."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    rows = re.findall(r'^\| (\w+) \| `pip install "factmodel\[([^\]]+)\]"` \|$', _text(), re.M)
    assert rows == [("SQLite", "sql"), ("PostgreSQL", "sql,postgres"), ("DuckDB", "sql,duckdb")]
    for _, extras in rows:
        assert set(extras.split(",")) <= set(project["optional-dependencies"])


def _commands() -> list[str]:
    return re.findall(r"^## (fact .+)$", _hooks().cli_reference(), re.M)


def test_readme_lists_each_cli_command_once() -> None:
    listed = re.findall(r"^\| `(fact [^`]+)` \|", _text(), re.M)
    assert sorted(listed) == sorted(_commands())


def test_every_command_the_text_names_is_one_of_the_cli() -> None:
    named = set(re.findall(r"`(fact [^`]+)`", _prose(_text())))
    assert "fact probe run" in named
    assert named - {"fact --help"} - set(_commands()) == set()
