"""`fact draft` on a snapshot whose `extensions.read_in_part` is not the list of texts the
built-in adapters write. The schema lets the file hold any value there: one that is no list,
and an entry that is no text, names no object."""

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from tests.model.helpers import dump

runner = CliRunner()

HEAD = "3 drafts, 3 written"
A, B = (f"drafts/shop/entities/{name}.yaml" for name in "ab")
# no draft is named with the list
NONE_LISTED = [HEAD, f"2 drafts hold no field: {A}, {B}"]
A_LISTED = [
    HEAD,
    f"1 draft holds no field (extensions.read_in_part): {A}",
    f"1 draft holds no field: {B}",
]
BOTH_LISTED = [HEAD, f"2 drafts hold no field (extensions.read_in_part): {A}, {B}"]


def _model(tmp_path: Path, extensions: dict[str, Any] | None) -> Path:
    """A model with one snapshot: `artist` holds a field, `a` and `b` hold none."""
    root = tmp_path / "model"
    assert runner.invoke(app, ["init", str(root), "--profile", "retail"]).exit_code == 0
    source = {
        "kind": "source",
        "id": "shop",
        "title": "Shop",
        "source_kind": "warehouse",
        "access_mode": "export_file",
        "adapter": "export",
        "engine": "postgres",
        "location": "s",
    }
    (root / "sources" / "shop.yaml").write_text(dump(source), encoding="utf-8")
    field = {"name": "artist_id", "type": "INTEGER", "type_class": "integer", "nullable": False}
    snapshot = {
        "kind": "snapshot",
        "source": "shop",
        "engine": "postgres",
        "target": "s",
        "taken_on": "2026-01-01",
        "pin": "postgres:s@2026-01-01",
        "objects": [
            {"name": "artist", "object_type": "table", "fields": [field]},
            {"name": "a", "object_type": "table", "fields": []},
            {"name": "b", "object_type": "table", "fields": []},
        ],
    }
    if extensions is not None:
        snapshot["extensions"] = extensions
    path = root / "sources" / "snapshots" / "shop@2026-01-01.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(dump(snapshot), encoding="utf-8")
    return root


def _draft(root: Path) -> list[str]:
    """The lines of the command, which ends with exit code 0 and writes the three drafts."""
    result = runner.invoke(app, ["draft", "--root", str(root), "--source", "shop"])
    assert result.exception is None, repr(result.exception)
    assert result.exit_code == 0
    written = {path.name for path in (root / "drafts" / "shop" / "entities").iterdir()}
    assert written == {"artist.yaml", "a.yaml", "b.yaml"}
    return result.output.splitlines()


@pytest.mark.parametrize("value", [3, 1.5, True, "ab", "a", {"a": 1}], ids=repr)
def test_a_value_that_is_no_list_names_no_draft(tmp_path: Path, value: Any) -> None:
    assert _draft(_model(tmp_path, {"read_in_part": value})) == NONE_LISTED


@pytest.mark.parametrize(
    ("value", "lines"),
    [
        ([{"a": 1}], NONE_LISTED),
        ([["a"]], NONE_LISTED),
        ([{"a": 1}, "a"], A_LISTED),
        ([3, "a"], A_LISTED),
    ],
    ids=repr,
)
def test_an_entry_that_is_no_text_names_no_draft(
    tmp_path: Path, value: list[Any], lines: list[str]
) -> None:
    assert _draft(_model(tmp_path, {"read_in_part": value})) == lines


@pytest.mark.parametrize(
    ("extensions", "lines"),
    [
        (None, NONE_LISTED),
        ({"read_in_part": []}, NONE_LISTED),
        ({"read_in_part": ["a"]}, A_LISTED),
        ({"read_in_part": ["a", "b", "artist.x"]}, BOTH_LISTED),
    ],
    ids=repr,
)
def test_a_list_of_texts_names_its_drafts(
    tmp_path: Path, extensions: dict[str, Any] | None, lines: list[str]
) -> None:
    assert _draft(_model(tmp_path, extensions)) == lines
