"""`fact status` and `fact draft` on a git source read at a commit: evidence pinned at the
commit the source is at is not stale, and two objects that would get one draft ID stop."""

import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.status import status
from tests.model.helpers import dump

runner = CliRunner()


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


def _commit(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "schema")


def _model(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "schema"
    repo.mkdir()
    _git(repo, "init", "-q")
    _commit(repo, files)
    root = tmp_path / "model"
    assert runner.invoke(app, ["init", str(root), "--profile", "retail"]).exit_code == 0
    doc = {
        "kind": "source",
        "id": "ddl",
        "title": "Schema repository",
        "source_kind": "git",
        "access_mode": "agent_read",
        "adapter": "git",
        "engine": "postgres",
        "location": "../schema",
        "include": ["*.sql"],
    }
    (root / "sources" / "ddl.yaml").write_text(dump(doc), encoding="utf-8")
    return root


def _snapshot(root: Path, date: str) -> None:
    result = runner.invoke(
        app, ["snapshot", "--root", str(root), "--source", "ddl", "--date", date]
    )
    assert result.exit_code == 0, result.output


def _quote(root: Path) -> None:
    args = ["quote", "--root", str(root), "--source", "ddl", "--path", "a.sql", "--line", "1"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    record = yaml.safe_load(result.stdout) | {"id": "ev-orders-ddl"}
    evidence = {"kind": "evidence", "records": [record]}
    (root / "evidence" / "ddl.yaml").write_text(dump(evidence), encoding="utf-8")


def test_evidence_at_the_commit_the_source_is_at_is_not_stale(tmp_path: Path) -> None:
    root = _model(tmp_path, {"a.sql": "CREATE TABLE orders (id INT);\n"})
    _snapshot(root, "2026-12-01")
    _quote(root)
    assert status(root).stale_evidence == []
    result = runner.invoke(app, ["draft", "--root", str(root), "--source", "ddl"])
    assert result.exit_code == 0, result.output
    assert result.stdout == "1 draft, 1 written\n"
    assert status(root).stale_evidence == []
    # a new commit and a new snapshot: the evidence is of the commit before
    _commit(tmp_path / "schema", {"a.sql": "CREATE TABLE orders (id INT, n INT);\n"})
    _snapshot(root, "2026-12-02")
    (stale,) = status(root).stale_evidence
    assert stale.startswith("ev-orders-ddl pinned ddl@")


@pytest.mark.parametrize(
    ("pin", "stale"),
    [
        ("postgres:shop.public@2026-11-20", False),
        ("postgres:shop.public@2026-11-20:orders", True),
        ("postgres:shop.public@2026-11-01", True),
    ],
)
def test_a_warehouse_pin_is_compared_whole(tmp_path: Path, pin: str, stale: bool) -> None:
    root = tmp_path / "model"
    assert runner.invoke(app, ["init", str(root), "--profile", "retail"]).exit_code == 0
    source = {
        "kind": "source",
        "id": "shop-db",
        "title": "Shop database",
        "source_kind": "warehouse",
        "access_mode": "export_file",
        "engine": "postgres",
        "current_pin": "postgres:shop.public@2026-11-20",
    }
    (root / "sources" / "shop-db.yaml").write_text(dump(source), encoding="utf-8")
    record = {
        "id": "ev-shop",
        "source": "shop-db",
        "pin": pin,
        "quote": "catalog read",
        "status": "confirmed",
        "read_on": "2026-11-20",
    }
    evidence = {"kind": "evidence", "records": [record]}
    (root / "evidence" / "shop.yaml").write_text(dump(evidence), encoding="utf-8")
    assert bool(status(root).stale_evidence) is stale


@pytest.mark.parametrize(
    ("ddl", "line"),
    [
        (
            'CREATE TABLE "Orders" (id INT);\nCREATE TABLE orders (id INT);\n',
            "ddl: the objects 'Orders' and 'orders' would get one draft ID (orders); "
            "nothing is written",
        ),
        (
            'CREATE TABLE "Order Items" (id INT);\nCREATE TABLE order_items (id INT);\n',
            "ddl: the objects 'Order Items' and 'order_items' would get one draft ID "
            "(order_items); nothing is written",
        ),
    ],
    ids=["case", "space and underscore"],
)
def test_two_objects_of_one_draft_id_stop_and_nothing_is_written(
    tmp_path: Path, ddl: str, line: str
) -> None:
    root = _model(tmp_path, {"a.sql": ddl})
    _snapshot(root, "2026-12-01")
    before = sorted(p.relative_to(root) for p in root.rglob("*") if p.is_file())
    result = runner.invoke(app, ["draft", "--root", str(root), "--source", "ddl"])
    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert result.stdout == ""
    assert result.stderr.splitlines() == [line]
    assert sorted(p.relative_to(root) for p in root.rglob("*") if p.is_file()) == before


def test_ids_that_differ_in_a_hyphen_are_two_drafts(tmp_path: Path) -> None:
    ddl = 'CREATE TABLE "order-items" (id INT);\nCREATE TABLE order_items (id INT);\n'
    root = _model(tmp_path, {"a.sql": ddl})
    _snapshot(root, "2026-12-01")
    result = runner.invoke(app, ["draft", "--root", str(root), "--source", "ddl"])
    assert result.exit_code == 0, result.output
    assert result.stdout == "2 drafts, 2 written\n"
    written = sorted(p.stem for p in (root / "drafts").rglob("*.yaml"))
    assert "order-items" in written and "order_items" in written


def test_a_count_line_reads_right_for_one() -> None:
    from factmodel.cli import _n

    assert [_n(1, "file"), _n(2, "file"), _n(0, "probe")] == ["1 file", "2 files", "0 probes"]
    assert [_n(1, "query", "queries"), _n(3, "query", "queries")] == ["1 query", "3 queries"]
