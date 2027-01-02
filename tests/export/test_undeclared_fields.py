"""An export refuses a layer that names a field its entity does not declare (D-083).

Each case is a copy of the Chinook example with one part of its layer changed. The command returns
1, prints one line with the layer, the part and the field, and writes nothing. What it does not
refuse still exports.
"""

import logging
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import Result
from typer.testing import CliRunner

from factmodel.cli import app
from tests.export.test_export import LAYERS, ROOT

LAYER = LAYERS["chinook"]
Files = dict[str, Any]  # the layer under "layer", and each entity file under its ID
Edit = Callable[[Files], None]
both = pytest.mark.parametrize("target", ["dbt", "ossie"])


def _measure(files: Files, name: str = "tracks_bought") -> dict[str, Any]:
    found: dict[str, Any] = next(m for m in files["layer"]["measures"] if m["id"] == name)
    return found


def _item(files: Files, entity: str) -> dict[str, Any]:
    found: dict[str, Any] = next(e for e in files["layer"]["entities"] if e["entity"] == entity)
    return found


def _concept(**form: Any) -> Edit:
    """One more concept, ``odd``, that nothing uses."""
    return lambda files: files["layer"]["concepts"].append({"id": "odd", "meaning": "x"} | form)


def _filter(predicate: str) -> Edit:
    def edit(files: Files) -> None:
        _concept(predicate=predicate)(files)
        _item(files, "invoice_line")["default_filters"] = ["odd"]

    return edit


def _applies(files: Files) -> None:
    _concept(predicate="invoice_line.Nope = invoice_line.UnitPrice")(files)
    _measure(files).update(applies="odd", suppressed="exclude", companion="revenue")


def _field(ref: str) -> Edit:
    """The field of the concept ``genre``."""
    return lambda files: files["layer"]["concepts"][0].update(field=ref)


def _tracks(**changed: Any) -> Edit:
    return lambda files: _measure(files).update(changed)


def _join(text: str, entity: str = "track", key: str = "to-genre") -> Edit:
    def edit(files: Files) -> None:
        next(r for r in files[entity]["relationships"] if r["key"] == key)["join"] = text

    return edit


def _declare(**field: str) -> Edit:
    """One more field of ``invoice_line``."""
    return lambda files: files["invoice_line"]["fields"].append(
        files["invoice_line"]["fields"][-1] | field
    )


def _role(files: Files) -> None:
    """``genre`` is read in the role ``g``."""
    _item(files, "genre")["role"] = "g"
    files["layer"]["joins"][2] = {"join": "track.to-genre", "to": "g"}


def _staff(files: Files) -> None:
    """``employee`` is read in two roles, and one joins the other."""
    files["layer"]["entities"] += [
        {"entity": "customer", "current_row_rule": None},
        {"entity": "employee", "role": "rep", "current_row_rule": None},
        {"entity": "employee", "role": "boss", "current_row_rule": None},
    ]
    files["layer"]["joins"] += [
        "invoice.to-customer",
        {"join": "customer.to-employee", "to": "rep"},
        {"join": "employee.to-employee", "from": "rep", "to": "boss"},
    ]


def _no_genre(files: Files) -> None:
    """The layer keeps the join to ``genre`` and does not list the entity."""
    files["layer"]["entities"].remove(_item(files, "genre"))
    _field("track.Name")(files)


def _all(*edits: Edit) -> Edit:
    def edit(files: Files) -> None:
        for one in edits:
            one(files)

    return edit


ROLLUP = {"hierarchy": "invoice_line.to-invoice"}
NESTED = _declare(name="city", path="address.city")
SLASH = "invoice_line.Quantity/2 = invoice_line.UnitPrice"
PRICES = "SUM(invoice_line.UnitPrice)"

REFUSED: dict[str, tuple[Edit, str, str]] = {  # the edit, the part and the field of the line
    "filter-plain": (
        _filter("invoice_line.Nope = invoice_line.UnitPrice"),
        "concept odd",
        "Nope",
    ),
    "filter-slash": (_filter(SLASH), "concept odd", "Quantity/2"),
    "filter-expression": (_filter("invoice_line.Nope > 1"), "concept odd", "Nope"),
    "filter-semicolon": (
        _filter("invoice_line.Nope/2 = invoice_line.UnitPrice;"),
        "concept odd",
        "Nope",
    ),
    "filter-line-end": (
        _filter("invoice_line.Quantity = invoice_line.Nope\n"),
        "concept odd",
        "Nope",
    ),
    "concept-unused": (
        _concept(predicate="invoice_line.Nope = invoice_line.UnitPrice"),
        "concept odd",
        "Nope",
    ),
    "applies": (_applies, "concept odd", "Nope"),
    "concept-field": (_field("genre.Nope"), "concept genre", "Nope"),
    "distinct": (_concept(distinct=["genre.Name", "genre.Nope"]), "concept odd", "Nope"),
    "values-table": (
        _concept(values_table={"entity": "genre", "columns": ["Nope"]}),
        "concept odd",
        "Nope",
    ),
    "measure": (_tracks(expression="invoice_line.Nope"), "measure tracks_bought", "Nope"),
    "measure-equality": (
        _tracks(expression="invoice_line.Quantity = invoice_line.Nope"),
        "measure tracks_bought",
        "Nope",
    ),
    "measure-line-end": (
        _tracks(expression="invoice_line.Quantity = invoice_line.Nope\n"),
        "measure tracks_bought",
        "Nope",
    ),
    "measure-product": (
        _tracks(expression="invoice_line.UnitPrice * invoice_line.Nope"),
        "measure tracks_bought",
        "Nope",
    ),
    "formula": (
        _tracks(expression=f"{PRICES} * invoice_line.Nope", aggregation="none"),
        "measure tracks_bought",
        "Nope",
    ),
    "formula-aggregate": (
        _tracks(expression=f"{PRICES} / SUM(invoice_line.Nope)", aggregation="none"),
        "measure tracks_bought",
        "Nope",
    ),
    "grain": (
        _tracks(grain={"entity": "invoice", "fields": ["Nope"]}),
        "measure tracks_bought",
        "Nope",
    ),
    "time": (
        _tracks(time={"field": "invoice.Nope", "granularity": "day"}),
        "measure tracks_bought",
        "Nope",
    ),
    "rollup": (_tracks(rollups=[ROLLUP | {"field": "Nope"}]), "measure tracks_bought", "Nope"),
    "join": (_join("track.Nope = genre.GenreId"), "join track.to-genre", "Nope"),
    "join-other-end-not-listed": (
        _all(_no_genre, _join("track.Nope = genre.GenreId")),
        "join track.to-genre",
        "Nope",
    ),
    "nested-by-its-name": (_all(NESTED, _field("invoice_line.city")), "concept genre", "city"),
    "letters": (
        _tracks(expression="invoice_line.quantity"),
        "measure tracks_bought",
        "quantity",
    ),
    "role": (_all(_role, _field("g.Nope")), "concept genre", "Nope"),
    "role-by-its-entity": (_all(_role, _field("genre.Nope")), "concept genre", "Nope"),
    "role-join": (
        _all(_role, _join("track.GenreId = genre.Nope")),
        "join track.to-genre",
        "Nope",
    ),
    "role-grain": (
        _all(_role, _tracks(grain={"entity": "g", "fields": ["Nope"]})),
        "measure tracks_bought",
        "Nope",
    ),
    "role-values-table": (
        _all(_role, _concept(values_table={"entity": "g", "columns": ["Nope"]})),
        "concept odd",
        "Nope",
    ),
    "two-roles": (_all(_staff, _field("boss.Nope")), "concept genre", "Nope"),
    "two-roles-join": (
        _all(_staff, _join("employee.Nope = employee.EmployeeId", "employee", "to-employee")),
        ".to-employee",
        "Nope",
    ),
}


def _root(tmp_path: Path, edit: Edit | None = None) -> Path:
    root = tmp_path / "model"
    shutil.copytree(ROOT / "examples" / "chinook", root, ignore=shutil.ignore_patterns("out"))
    paths = {p.stem: p for p in (root / "physical" / "entities").glob("*.yaml")}
    paths["layer"] = root / "semantic" / LAYER / "layer.yaml"
    files = {name: yaml.safe_load(p.read_text(encoding="utf-8")) for name, p in paths.items()}
    if edit is not None:
        edit(files)
    for name, path in paths.items():
        path.write_text(yaml.safe_dump(files[name], sort_keys=False), encoding="utf-8")
    return root


def _run(root: Path, target: str, out: Path) -> Result:
    args = ["export", "--target", target, "--layer", LAYER, "--out", str(out), "--root", str(root)]
    return CliRunner().invoke(app, args)


def _written(out: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in out.iterdir()}


def _export(tmp_path: Path, target: str, edit: Edit | None = None) -> dict[str, bytes]:
    done = _run(_root(tmp_path, edit), target, tmp_path / "out")
    assert (done.exit_code, done.exception) == (0, None), done.output
    return _written(tmp_path / "out")


@both
@pytest.mark.parametrize("case", REFUSED)
def test_the_layer_is_refused_and_nothing_is_written(
    case: str, target: str, tmp_path: Path
) -> None:
    edit, part, field = REFUSED[case]
    done = _run(_root(tmp_path, edit), target, tmp_path / "out")
    assert (done.exit_code, done.stdout) == (1, "")
    (line,) = done.stderr.splitlines()
    assert LAYER in line
    assert part in line
    assert f"'{field}'" in line
    assert not (tmp_path / "out").exists()


@both
@pytest.mark.parametrize("part", [_filter, lambda text: _tracks(expression=text)])
def test_a_line_end_after_an_equality_is_no_part_of_the_field(
    part: Callable[[str], Edit], target: str, tmp_path: Path
) -> None:
    """A block is refused with the line of the text on one line, and only for the same field."""
    said = set()
    for i, end in enumerate(("", "\n")):
        right = part(f"invoice_line.Quantity = invoice_line.UnitPrice{end}")
        assert {"EXPORT_NOTES.md"} < set(_export(tmp_path / f"right{i}", target, right))
        root = _root(
            tmp_path / f"wrong{i}", part(f"invoice_line.Quantity = invoice_line.Nope{end}")
        )
        out = tmp_path / f"wrong{i}" / "out"
        done = _run(root, target, out)
        assert not out.exists()
        out.mkdir()
        (out / "sentinel").write_bytes(b"kept\r\n")
        again = _run(root, target, out)
        assert _written(out) == {"sentinel": b"kept\r\n"}
        said |= {(r.exit_code, r.stdout, r.stderr) for r in (done, again)}
    ((code, stdout, stderr),) = said
    assert (code, stdout, len(stderr.splitlines())) == (1, "", 1)
    assert "invoice_line" in stderr
    assert "'Nope'" in stderr


@both
def test_a_folder_that_exists_stays_as_it_was(target: str, tmp_path: Path) -> None:
    before = _export(tmp_path / "right", target)
    out = tmp_path / "right" / "out"
    two = _all(_field("genre.Nope"), _tracks(expression="invoice_line.Nada"))
    done = _run(_root(tmp_path, two), target, out)
    assert (done.exit_code, len(done.stderr.splitlines())) == (1, 1)
    assert _written(out) == before


def _unlisted_join(files: Files) -> None:
    files["layer"]["joins"][2] = "track.to-nowhere"


def _unlisted_entity(files: Files) -> None:
    _item(files, "genre")["entity"] = "nowhere"


@both
@pytest.mark.parametrize(
    ("edit", "said"),
    [
        (
            _tracks(expression="Quantity"),
            "measure tracks_bought does not read: column 'Quantity' must be <entity>.<field>",
        ),
        (_unlisted_join, "join track.to-nowhere does not read: the relationship is not in the"),
        (_unlisted_entity, "entity 'nowhere' not found"),
        (lambda files: _item(files, "genre").update(role="album"), "[role_conflict]"),
    ],
    ids=["text", "join", "entity", "role"],
)
def test_what_was_refused_before_comes_first(
    edit: Edit, said: str, target: str, tmp_path: Path
) -> None:
    undeclared = _tracks(time={"field": "invoice.Nope", "granularity": "day"})
    done = _run(_root(tmp_path, _all(undeclared, edit)), target, tmp_path / "out")
    assert done.exit_code == 1
    assert said in done.stderr
    assert "Nope" not in done.stderr


def _rule(rule: str) -> Edit:
    """The current-row rule of ``genre``, in the entity and in the layer."""

    def edit(files: Files) -> None:
        files["genre"]["keys"]["current_row_rule"] = rule
        _item(files, "genre")["current_row_rule"] = rule

    return edit


def _versions(files: Files) -> None:
    files["genre"]["keys"] |= {
        "primary": ["Name"],
        "unique": [["Name"], ["GenreId"]],
        "version_of": ["Name"],
        "versions": "per_change",
    }


def _dialect(folder: Path, name: str) -> None:
    for path in folder.glob("*.yaml"):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) | {"dialect": name}
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


@both
@pytest.mark.parametrize(
    ("more", "read_by_dbt"),
    [(_all(), False), (_rule("genre.Name IS NULL"), True), (_versions, True)],
    ids=["plain", "rule", "versions"],
)
def test_a_dialect_that_is_not_known_comes_first_where_the_export_reads_it(
    more: Edit, read_by_dbt: bool, target: str, tmp_path: Path
) -> None:
    """dbt reads the dialect of a source only for some forms of a model."""
    root = _root(tmp_path, _all(_field("genre.Nope"), more))
    _dialect(root / "sources", "nosuch")
    done = _run(root, target, tmp_path / "out")
    (line,) = done.stderr.splitlines()
    assert done.exit_code == 1
    assert ("dialect 'nosuch'" if read_by_dbt or target == "ossie" else "'Nope'") in line


def _json(field: str, path: str) -> Edit:
    return _tracks(expression=f"JSON_EXTRACT(invoice_line.{field}, '{path}')", aggregation="max")


def _warned(edit: Edit, target: str, dialect: str, folder: Path, log: Any) -> tuple[Result, int]:
    """What the command gives, and how often sqlglot warned."""
    root = _root(folder, edit)
    _dialect(root / "sources", dialect)
    log.clear()
    done = _run(root, target, folder / "out")
    assert {r.name for r in log.records} <= {"sqlglot"}
    assert logging.getLogger("sqlglot").filters == []
    return done, len(log.records)


@pytest.mark.parametrize(
    ("target", "path", "join", "warned"),
    [
        ("ossie", "$.a[*]", None, 1),
        ("ossie", "$.a[", None, 2),
        ("dbt", "$.a[", None, 6),
        ("ossie", "$.a", "JSON_EXTRACT(album.ArtistId, '$.a[') = artist.ArtistId", 3),
    ],
    ids=["written", "read-ossie", "read-dbt", "model"],
)
def test_the_warnings_of_sqlglot_stay_out_of_a_refusal(
    target: str,
    path: str,
    join: str | None,
    warned: int,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """It warns when it reads a text, of the layer or of another entity, and when it writes one.
    A layer that is exported, or refused for another reason, gets each warning as before."""
    more = _all() if join is None else _join(join, "album", "to-artist")
    right, wrong = (_all(more, _json(field, path)) for field in ("Quantity", "Nope"))
    done, times = _warned(right, target, "snowflake", tmp_path / "right", caplog)
    assert (done.exit_code, times) == (0, warned)
    done, times = _warned(wrong, target, "snowflake", tmp_path / "wrong", caplog)
    assert (done.exit_code, len(done.stderr.splitlines()), times) == (1, 1, 0)


def test_another_refusal_keeps_the_warnings(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    done, times = _warned(_json("Nope", "$.a["), "ossie", "nosuch", tmp_path, caplog)
    assert (done.exit_code, times) == (1, 1)
    assert "dialect 'nosuch'" in done.stderr


def _picked(files: Files) -> None:
    _item(files, "invoice")["rows"] = "picked_by_join"
    text = "invoice_line.InvoiceId = invoice.InvoiceId AND invoice.InvoiceId >= 0"
    _join(text, "invoice_line", "to-invoice")(files)


@both
@pytest.mark.parametrize(
    ("edit", "probes"),
    [
        (_all(_role, _rule("Name IS NULL"), _join("genre.Name IS NULL AND 1 = 1")), False),
        (_picked, True),
    ],
    ids=["join-of-constants", "probe-of-an-unknown-dialect"],
)
def test_a_layer_on_which_the_export_fails_gets_the_line_too(
    edit: Edit, probes: bool, target: str, tmp_path: Path
) -> None:
    root = _root(tmp_path, _all(edit, _tracks(expression="invoice_line.Nope")))
    if probes:
        _dialect(root / "probes", "nosuch")
    done = _run(root, target, tmp_path / "out")
    assert (done.exit_code, done.stdout) == (1, "")
    (line,) = done.stderr.splitlines()
    assert "measure tracks_bought names 'Nope'" in line
    assert not (tmp_path / "out").exists()


@both
@pytest.mark.parametrize(
    "edit",
    [
        _join("album.Nope = artist.ArtistId", "album", "to-artist"),
        _tracks(rollups=[ROLLUP | {"field": "Quantity"}]),
    ],
    ids=["join-not-in-the-layer", "rollup-over-no-grain-field"],
)
def test_another_finding_of_the_gate_changes_no_export(
    edit: Edit, target: str, tmp_path: Path
) -> None:
    assert _export(tmp_path / "a", target, edit) == _export(tmp_path / "b", target)


KEPT: dict[str, Edit] = {
    "declared-slash": _all(_declare(name="Quantity/2"), _filter(SLASH)),
    "declared-by-its-path": _all(NESTED, _field("invoice_line.address.city")),
    "role": _all(_role, _field("g.Name")),
    "role-values-table": _all(_role, _concept(values_table={"entity": "g", "columns": ["Name"]})),
    "two-roles": _all(_staff, _field("employee.LastName")),
    "star-in-a-formula": _tracks(
        expression=f"{PRICES} / COUNT(invoice_line.*)", aggregation="none"
    ),
    "star-as-a-field": _field("genre.*"),
    "star-in-a-grain": _tracks(grain={"entity": "invoice_line", "fields": ["*"]}),
    "current-row-rule": lambda files: _item(files, "genre").update(
        current_row_rule="genre.Nope IS NULL"
    ),
    "other-entity-in-a-filter": _filter("album.Nope = invoice_line.UnitPrice"),
    "other-entity-in-a-measure": _tracks(expression="album.Nope"),
    "other-entity-in-a-concept": _field("album.Nope"),
    "end-of-a-join-not-listed": _all(_no_genre, _join("track.GenreId = genre.Nope")),
}


@both
@pytest.mark.parametrize("case", KEPT)
def test_what_is_not_refused(case: str, target: str, tmp_path: Path) -> None:
    assert "EXPORT_NOTES.md" in _export(tmp_path, target, KEPT[case])
