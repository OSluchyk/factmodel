"""PyYAML and ruamel.yaml read the same from the files of both exports.

dbt reads its files with PyYAML, as YAML 1.1, where a plain ``yes`` is a boolean and a plain
``1:30`` is the number 90. FactModel reads and writes YAML 1.2, where both are text.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from factmodel.export import dbt, ossie
from factmodel.io.yaml_strict import loads
from factmodel.model.loader import Model
from factmodel.repo import dump_export_yaml, dump_yaml
from tests.export.test_dbt_joins import _copy
from tests.export.test_export import LAYERS, dbt_parse

LAYER = LAYERS["chinook"]
WORDS = ("yes", "Yes", "YES", "no", "No", "NO", "on", "On", "ON", "off", "Off", "OFF")
CLOCKS = ("1:30", "12:30:00", "-1:30", "+1:30", "1_0:30", "1:02.5", "190:20:30")
# more forms of a number in base 60: a short group, a zero in front, a sign, no digit at the end,
# a `_` in the fraction
MORE_CLOCKS = (
    "1:5",
    "9_:1",
    "01:30.5",
    "-1:30.5",
    "+0:5.5",
    "1:30.",
    "1_0:30.5",
    "1:30:00.5",
    "1:30.5_0",
)
PLAIN = (
    "y",
    "N",
    "yEs",
    "oN",
    "yes_",
    "No way",
    "1:60",
    "01:30",
    "12:30:00 UTC",
    "Units",
    "a:b",
)
QUOTED = ("true", "null", "~", "1_000", "0x1F", "2001-01-01", "12", "1.5", "1:30:", "")

Edits = dict[str, Callable[[dict[str, Any]], Any]]


def _field(name: str) -> Callable[[dict[str, Any]], None]:
    def edit(data: dict[str, Any]) -> None:
        data["fields"].append(
            {"name": name, "type": "INTEGER", "nullable": True, "meaning": "A test field."}
        )

    return edit


def _measure(**values: str) -> Callable[[dict[str, Any]], None]:
    def edit(data: dict[str, Any]) -> None:
        data["status"] = "draft"
        data["measures"][1].update(values)

    return edit


def _expression(name: str) -> Edits:
    layer = _measure(expression=f"invoice_line.{name}", aggregation="count_distinct")
    return {"invoice_line": _field(name), "layer": layer}


def _concept(name: str) -> Edits:
    def layer(data: dict[str, Any]) -> None:
        data["status"] = "draft"
        data["concepts"][0]["field"] = f"genre.{name}"

    return {"genre": _field(name), "layer": layer}


def _files(model: Model) -> dict[str, str]:
    results = {
        "dbt": dbt.export(model, LAYER),
        "ossie 0.1.1": ossie.export(model, LAYER),
        "ossie 0.2.0.dev0": ossie.export(model, LAYER, "0.2.0.dev0"),
    }
    return {
        target: text
        for target, result in results.items()
        for name, text in result.files.items()
        if name.endswith((".yml", ".yaml"))
    }


def _leaves(value: Any, path: str = "") -> dict[str, tuple[str, Any]]:
    """Path -> (type, value) of every key and value, so that ``True`` is not ``1``."""
    if isinstance(value, dict):
        found = {}
        for key, item in value.items():
            found.update(_leaves(item, f"{path}.{key!r}"))
        return found
    if isinstance(value, list):
        found = {}
        for n, item in enumerate(value):
            found.update(_leaves(item, f"{path}[{n}]"))
        return found
    return {path: (type(value).__name__, value)}


CASES: list[tuple[str, str, Edits]] = [
    *((f"meaning {t}", t, {"layer": _measure(meaning=t)}) for t in WORDS + CLOCKS),
    *((f"measure {t}", t, {"layer": _measure(id=t)}) for t in ("yes", "no", "on", "off")),
    *((f"expression {t}", t, _expression(t)) for t in ("yes", "no", "on", "off", "Yes", "OFF")),
    *((f"concept {t}", t, _concept(t)) for t in ("yes", "NO", "1:30")),
]


@pytest.mark.parametrize(("text", "edits"), [c[1:] for c in CASES], ids=[c[0] for c in CASES])
def test_both_readers_get_the_text_of_the_model(text: str, edits: Edits, tmp_path: Path) -> None:
    files = _files(_copy(tmp_path, "chinook", **edits))
    assert sorted(files) == ["dbt", "ossie 0.1.1", "ossie 0.2.0.dev0"]
    for target, written in files.items():
        new = _leaves(loads(written, target).data)
        assert _leaves(yaml.safe_load(written)) == new, target
        # the dbt export puts the quotes of SQL around the name of a field that is no plain name
        sql = target == "dbt" and "genre" in edits and text == "1:30"
        assert ("str", f'"{text}"' if sql else text) in new.values(), target
        if sql:
            held = [path for path, leaf in new.items() if text in str(leaf[1])]
            assert held and all(path.endswith(".'expr'") for path in held)


@pytest.mark.parametrize("text", WORDS + CLOCKS + MORE_CLOCKS)
def test_the_quotes_are_all_that_changes(text: str) -> None:
    doc = {text: [text, {"a": text}]}
    quoted = dump_export_yaml(doc)
    assert yaml.safe_load(quoted) == doc
    assert quoted.count(f"'{text}'") == 3
    assert quoted.replace("'", "") == dump_yaml(doc)


@pytest.mark.parametrize("groups", [1, 20, 21, 22, 30, 41, 60])
def test_the_quotes_move_no_line_break(groups: int) -> None:
    """A number that passes the width gets a line of its own, and the text beside a key breaks by
    the width of the key."""
    clock = "1" + ":30" * groups
    doc = {
        "a": [{"description": clock, "n": [clock]}],
        clock: "word " * 40 + "end",
        "yes": "a" * 69 + "  two spaces and more words",
    }
    quoted = dump_export_yaml(doc)
    assert yaml.safe_load(quoted) == loads(quoted, "x").data == doc
    assert quoted.replace("'", "") == dump_yaml(doc)


@pytest.mark.parametrize("text", PLAIN + QUOTED)
def test_another_text_is_written_as_before(text: str) -> None:
    doc = {"a": [text, 1, 1.5, True, None], "b": {"c": text}}
    assert dump_export_yaml(doc) == dump_yaml(doc)
    assert yaml.safe_load(dump_export_yaml(doc)) == doc


def test_a_file_that_factmodel_reads_back_keeps_its_form() -> None:
    """A snapshot is compared with its file byte for byte: other quotes would make a second one."""
    dump_export_yaml({"a": "yes"})
    assert dump_yaml({"a": "yes", "b": "1:30"}) == "a: yes\nb: 1:30\n"


def test_dbt_reads_a_field_named_yes_as_text(tmp_path: Path) -> None:
    model = _copy(tmp_path, "chinook", **_expression("yes"))
    names = [e.entity for e in model.layers[LAYER].entities]
    manifest = dbt_parse(dbt.export(model, LAYER), names, tmp_path)
    (lines,) = [m for m in manifest["semantic_models"] if m["name"] == "invoice_line"]
    assert ["tracks_bought", "yes"] in [[m["name"], m["expr"]] for m in lines["measures"]]


def test_dbt_accepts_a_measure_named_no(tmp_path: Path) -> None:
    model = _copy(tmp_path, "chinook", layer=_measure(id="no"))
    names = [e.entity for e in model.layers[LAYER].entities]
    manifest = dbt_parse(dbt.export(model, LAYER), names, tmp_path)
    assert "no" in [m["name"] for m in manifest["metrics"]]
