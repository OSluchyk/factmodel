"""The generated pages of the site change no result of the tests in ``READERS``."""

from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

from tests import test_standards
from tests.docs import test_article_support
from tests.written import GENERATED, written_files

FORBIDDEN = "\n\n".join(
    [
        "# Planted",
        "[page](article-support.md)",
        test_standards.NARROW_JOIN_RULE,
        "https://github.com/apache/ossie/blob/main/core-spec/spec.md",
    ]
)
READERS = [
    (test_article_support, "test_page_is_outside_the_navigation_and_unlinked"),
    (test_standards, "test_no_file_states_the_narrower_dbt_join_rule"),
    (test_standards, "test_the_ossie_draft_is_read_at_a_commit"),
]


def _plant(root: Path, folder: Path) -> None:
    (root / folder).mkdir(parents=True, exist_ok=True)
    (root / folder / "planted.md").write_text(FORBIDDEN, encoding="utf-8")


@pytest.mark.parametrize(("module", "name"), READERS, ids=[name for _, name in READERS])
def test_a_reader_of_the_tree_leaves_out_the_generated_pages(
    module: ModuleType, name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader runs on a tree of its own, so no build of the site meets this test.

    The tree stands in a folder named ``_work``, which one reader leaves out inside the
    repository: a name above the repository leaves nothing out.
    """
    root = tmp_path / "_work" / "repository"
    root.mkdir(parents=True)
    (root / "mkdocs.yml").write_text("nav: []\n", encoding="utf-8")
    monkeypatch.setattr(module, "ROOT", root)
    reader: Callable[[], None] = getattr(module, name)
    _plant(root, GENERATED)
    reader()
    _plant(root, Path("docs"))
    with pytest.raises(AssertionError, match=r"docs/planted\.md"):
        reader()


def test_only_the_generated_pages_are_left_out(tmp_path: Path) -> None:
    kept = ["a.md", "docs/a.md", "docs/_site/hooks.py", "docs/_site/other/a.md", "docs/pages/a.md"]
    for name in [*kept, "docs/_site/pages/a.md", "docs/_site/pages/spec/a.md"]:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("", encoding="utf-8")
    found = [p.relative_to(tmp_path).as_posix() for p in written_files(tmp_path)]
    assert sorted(found) == sorted(kept)
    in_docs = [p.relative_to(tmp_path).as_posix() for p in written_files(tmp_path, "docs")]
    assert sorted(in_docs) == sorted(kept[1:])
