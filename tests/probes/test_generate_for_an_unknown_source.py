"""``fact probe generate --source`` refuses an ID that names nothing in the model.

It said ``0 probes, 0 written, 0 facts skipped`` and exited 0, so a typing error read as
"nothing to generate".
"""

import shutil
from pathlib import Path

import pytest

from factmodel.cli import app
from tests.gate.test_layers import _edit
from tests.probes.helpers import build_model
from tests.probes.test_join_that_compares_nothing import runner

CHINOOK = Path(__file__).parents[2] / "examples" / "chinook"
NOTHING = "0 probes, 0 written, 0 facts skipped\n"
VERSION = "physical/entities/customer_version.yaml"


def _files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _run(root: Path, *args: str) -> tuple[int, str, str]:
    """The exit code and the two streams of a call that changes no file."""
    before = _files(root)
    result = runner.invoke(app, ["probe", "generate", "--root", str(root), *args])
    assert _files(root) == before
    return result.exit_code, result.stdout, result.stderr


def _refused(shown: str) -> tuple[int, str, str]:
    return 1, "", f"source {shown} is not registered (or its file is invalid)\n"


@pytest.fixture
def chinook(tmp_path: Path) -> Path:
    return Path(shutil.copytree(CHINOOK, tmp_path / "chinook"))


@pytest.mark.parametrize(
    ("args", "shown"),
    [
        (["--source", "nosource"], "'nosource'"),
        (["--source", ""], "''"),
        (["--source", "Chinook-Sqlite"], "'Chinook-Sqlite'"),
        (["--source", "chinook-sqlite "], "'chinook-sqlite '"),
        (["--source", "a'b"], '"a\'b"'),
        (["--set", "volatile", "--source", "nosource"], "'nosource'"),
        (["--source", "chinook-sqlite", "--source", "nosource"], "'nosource'"),
    ],
)
def test_an_id_that_names_nothing_is_refused(chinook: Path, args: list[str], shown: str) -> None:
    assert _run(chinook, *args) == _refused(shown)


def test_no_probe_is_written_where_there_is_none_yet(chinook: Path) -> None:
    shutil.rmtree(chinook / "probes")
    assert _run(chinook, "--source", "nosource") == _refused("'nosource'")


def test_a_source_whose_file_is_gone_and_that_no_entity_names_is_refused(chinook: Path) -> None:
    (chinook / "sources" / "chinook-ddl.yaml").unlink()
    assert _run(chinook, "--source", "chinook-ddl") == _refused("'chinook-ddl'")


def test_an_entity_without_a_source_is_not_one_of_the_empty_id(tmp_path: Path) -> None:
    root = build_model(tmp_path)
    _edit(root, "source: shop\n", "", VERSION)
    assert _run(root, "--source", "") == _refused("''")


def test_a_folder_without_a_model_has_no_source(tmp_path: Path) -> None:
    assert _run(tmp_path, "--source", "shop") == _refused("'shop'")


def test_the_files_of_an_entity_that_is_gone_stay(tmp_path: Path) -> None:
    root = build_model(tmp_path)
    assert runner.invoke(app, ["probe", "generate", "--root", str(root)]).exit_code == 0
    (root / VERSION).unlink()
    old = {x for x in _files(root) if x.endswith("customer-version.yaml")}
    assert len(old) == 3
    assert _run(root, "--source", "nosource") == _refused("'nosource'")
    assert runner.invoke(app, ["probe", "generate", "--root", str(root)]).exit_code == 0
    assert not old & _files(root).keys()


# what is not refused


@pytest.mark.parametrize("before", [[], ["--source", "nosource"]])
def test_a_registered_source_without_an_entity(chinook: Path, before: list[str]) -> None:
    assert _run(chinook, *before, "--source", "chinook-ddl") == (0, NOTHING, "")


def test_a_source_is_registered_in_whatever_folder_its_file_is(chinook: Path) -> None:
    (chinook / "sources" / "chinook-ddl.yaml").rename(chinook / "physical" / "ddl.yaml")
    assert _run(chinook, "--source", "chinook-ddl") == (0, NOTHING, "")


def test_a_source_that_entities_name_and_whose_file_is_gone(chinook: Path) -> None:
    """The command says for each of them what is wrong."""
    (chinook / "sources" / "chinook-sqlite.yaml").unlink()
    code, out, err = _run(chinook, "--source", "chinook-sqlite")
    first, *rest = out.splitlines()
    assert (code, first, err) == (0, "0 probes, 0 written, 11 facts skipped", "")
    assert len(rest) == 11
    assert all(x.endswith(": the entity names no source with a dialect") for x in rest)


def test_one_entity_that_names_a_source_that_is_not_registered(tmp_path: Path) -> None:
    root = build_model(tmp_path)
    _edit(root, "source: shop\n", "source: old-shop\n", VERSION)
    skipped = "  skipped customer_version: the entity names no source with a dialect\n"
    assert _run(root, "--source", "old-shop") == (
        0,
        f"0 probes, 0 written, 1 fact skipped\n{skipped}",
        "",
    )


# the order of the checks


def test_a_wrong_set_is_refused_first(chinook: Path) -> None:
    line = "unknown set 'nosuch'; the only set is volatile\n"
    assert _run(chinook, "--set", "nosuch", "--source", "nosource") == (2, "", line)


def test_a_model_that_does_not_load_stops_before_the_source(chinook: Path) -> None:
    (chinook / "factmodel.yaml").write_text("{ not yaml", encoding="utf-8")
    code, out, err = _run(chinook, "--source", "nosource")
    assert (code, out) == (1, "")
    assert err.startswith("the model file factmodel.yaml does not read: ")
