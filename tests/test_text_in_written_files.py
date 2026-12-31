"""A text of the model reads back as it was from each YAML file that FactModel writes in lines of
80 columns, also when it holds a character that YAML writes as an escape (issue #321)."""

import io
import shutil
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.io.yaml_strict import YamlLoadError, load, loads
from factmodel.probes.intake import _dump as intake_dump
from factmodel.repo import dump_export_yaml, dump_yaml
from factmodel.sync import _dump as sync_dump

CHINOOK = Path(__file__).resolve().parents[1] / "examples" / "chinook"
LAYER = "semantic/customer-purchases/layer.yaml"
GENRE = "physical/entities/genre.yaml"
EXPORT = ["export", "--layer", "customer-purchases", "--out", "OUT", "--target"]
RELEASE = ["release", "--version", "9.9.9", "--date", "2026-12-30", "--out", "OUT"]
ESCAPES = {"\\": "\\\\", '"': '\\"', "\t": "\\t", "\x85": "\\N"}
WRITERS: list[Callable[[Any], str]] = [dump_yaml, dump_export_yaml, intake_dump, sync_dump]
CODES = [0x09, 0x00, 0x01, 0x0D, 0x1B, 0x7F, 0x80, 0x85, 0x9F, 0x2028, 0x2029, 0xFEFF, 0xFFFE]
FORMS: dict[str, Callable[[str, int], str]] = {
    "literal": lambda c, n: f"a.Name IN ('United{'x' * n}{c}New States') OR a.Total > 3",
    "words": lambda c, n: (
        f"a.Name = '{'x' * n}' AND{c}b.Total > 3 OR b.Name = 'q' OR b.Other = 'r'"
    ),
    "before-a-space": lambda c, n: (
        f"Money billed {'x' * n} for the lines{c} selected, price times."
    ),
    "two-in-a-row": lambda c, n: (
        f"Money billed {'x' * n} for the lines{c}{c}selected, price times."
    ),
    "several-lines": lambda c, n: (
        f"Money billed\n{'x' * n} for the{c}lines\nselected, price{c}times."
    ),
    "short": lambda c, n: f"{'x' * (n % 8)}{c}selected",
}


def _strings(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)
    elif isinstance(node, str):
        yield node


def _expression(literal: str) -> str:
    return f"CASE WHEN invoice.BillingCountry IN ({literal}) THEN invoice_line.Quantity ELSE 0 END"


# file, line of the model, text around the character, how the key holds it, command, folder, files,
# number of texts that hold it
CASES: dict[str, tuple[Any, ...]] = {
    "ossie-literal": (
        LAYER,
        "expression: invoice_line.Quantity\n",
        ("'United" + "x" * 20, "New States'"),
        _expression,
        [*EXPORT, "ossie"],
        "OUT",
        "*.ossie.yaml",
        1,
    ),
    "dbt-meaning": (
        LAYER,
        "meaning: Track units bought.\n",
        (
            "Track units " + "x" * 36 + " bought in the",
            "selection, each unit of it counted once.",
        ),
        str,
        [*EXPORT, "dbt"],
        "OUT",
        "*.yml",
        2,
    ),
    "probe-table": (
        GENRE,
        "physical_name: Genre\n",
        ("Genre" + "x" * 29, "New Name"),
        str,
        ["probe", "generate"],
        "probes",
        "*-genre*.yaml",
        6,
    ),
    "release-meaning": (
        GENRE,
        "meaning: Music genres used to classify tracks.\n",
        (
            "Music genres " + "x" * 40 + " used to classify",
            "tracks, each genre of it named once.",
        ),
        str,
        RELEASE,
        "OUT",
        "physical/entities/genre.yaml",
        1,
    ),
    "ossie-short-meaning": (
        LAYER,
        "meaning: Track units bought.\n",
        ("Track units", "bought here."),
        str,
        [*EXPORT, "ossie"],
        "OUT",
        "*.ossie.yaml",
        1,
    ),
}


@pytest.mark.parametrize("control", [False, True], ids=["case", "control"])
@pytest.mark.parametrize("name", CASES)
def test_a_command_writes_the_text_of_the_model(tmp_path: Path, name: str, control: bool) -> None:
    file, old, (left, right), whole, command, where, pattern, count = CASES[name]
    character = "_" if control else "\x85" if name == "ossie-short-meaning" else "\t"
    wanted = left + character + right
    root, out = tmp_path / "chinook", tmp_path / "out"
    shutil.copytree(CHINOOK, root)
    model = (root / file).read_text(encoding="utf-8")
    assert old in model
    quoted = "".join(ESCAPES.get(c, c) for c in whole(wanted))
    new = f'{old.split(":")[0]}: "{quoted}"\n'
    (root / file).write_text(model.replace(old, new, 1), encoding="utf-8")

    arguments = [str(out) if a == "OUT" else a for a in command]
    done = CliRunner().invoke(app, [*arguments, "--root", str(root)])
    assert done.exit_code == 0, done.output
    folder = out if where == "OUT" else root / where
    texts = [t for p in sorted(folder.glob(pattern)) for t in _strings(load(p).data)]
    held = [t for t in texts if wanted[:8] in t]
    assert len(held) == count
    assert [t for t in held if wanted not in t] == []


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("code", CODES, ids=lambda c: f"U+{c:04X}")
def test_each_writer_keeps_a_text_at_every_place_of_the_break(code: int, form: str) -> None:
    texts = [FORMS[form](chr(code), n) for n in range(80)]
    doc = {
        "top": {f"k{n:02}": text for n, text in enumerate(texts)},
        "nested": [{"b": {"expression": text, "n": [text]}} for text in texts],
        "keys": [{text: "value"} for text in texts],
    }
    written = {writer(doc) for writer in WRITERS}
    assert len(written) == 1  # the writers write the same
    same = loads(written.pop()).data == doc
    assert same


@pytest.mark.parametrize("writer", WRITERS, ids=["repo", "export", "intake", "sync"])
def test_a_key_longer_than_the_line_reads_back(writer: Callable[[Any], str]) -> None:
    for n in range(100):
        key = "a key " + "x" * n + " of several words " + "y" * 9
        doc = {"top": {key: "value"}, "list": [{key: {key: 1}}]}
        assert loads(writer(doc)).data == doc


def _as_before(doc: Any, width: int | None = None) -> str:
    yaml = YAML(typ="safe", pure=True)
    yaml.default_flow_style = False
    yaml.sort_base_mapping_type_on_output = False  # type: ignore[assignment]
    if width is not None:
        yaml.width = width
    buf = io.StringIO()
    yaml.dump(doc, buf)
    return buf.getvalue()


@pytest.mark.parametrize("character", ["\t", "\x01", "\u2028", "\x85", "_", "\n", '"', "\\", "é"])
def test_a_text_that_read_back_right_keeps_its_bytes(character: str) -> None:
    kept = 0
    for form in FORMS.values():
        for n in range(0, 160, 5):
            doc = {"a": [{"k": form(character, n), "next": "a: b"}]}
            before = _as_before(doc)
            try:
                right = loads(before).data == doc
            except YamlLoadError:
                right = False
            if right:
                kept += 1
                assert dump_yaml(doc) == before
    assert kept > 0


@pytest.mark.parametrize("character", ["\t", "\\"])
def test_a_text_that_came_back_changed_is_written_on_one_line(character: str) -> None:
    changed = 0
    for n in range(80):
        # the quotes of the literal put the text in double quotes, also with a backslash alone
        text = f"'{'w ' * 20}{'x' * n}{character}selected here' and the rest"
        doc = {"a": [{"k": text, "next": "a: b"}]}
        written = dump_yaml(doc)
        assert loads(written).data == doc
        before = _as_before(doc)
        if loads(before).data != doc:
            changed += 1
            assert written == _as_before(doc, width=sys.maxsize)
    assert changed > 0
