"""`spec/STANDARDS.yaml`, the catalogue of the external standards the framework follows (#30).

Every field is present in every entry, every file an entry names exists, and every version the
catalogue holds is the one the code holds: changing a version in the code without the
catalogue, or the catalogue without the code, fails here. The catalogue's addresses are not
fetched; the suite uses no network.
"""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

from factmodel.export import dbt, ossie
from factmodel.schemas import build
from tests.written import written_files

ROOT = Path(__file__).resolve().parents[1]
CATALOGUE = ROOT / "spec" / "STANDARDS.yaml"
ENTRY = {"id", "name", "maintainer", "licence", "versions", "used_by"}
OPTIONAL = {"note"}
LICENCE = {"name", "source", "read_on"}
VERSION = {"version", "default", "source", "read_on"}
EXAMPLE = {"example", "sources"}
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
NOT_CHECKED = "not checked"


def load(path: Path = CATALOGUE) -> dict[str, Any]:
    data = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def problems(data: dict[str, Any], root: Path = ROOT) -> list[str]:
    """What is missing or wrong in the shape of the catalogue; empty when it is whole."""
    out: list[str] = []
    if set(data) != {"standards", "examples"}:
        out.append(f"top-level keys {sorted(data)}")
    entries = data.get("standards") or []
    if not entries:
        out.append("no standards")
    ids = [e.get("id") for e in entries if isinstance(e, dict)]
    if len(ids) != len(set(ids)):
        out.append(f"an id named twice: {ids}")
    for entry in entries:
        name = entry.get("id", "?")
        if missing := ENTRY - set(entry):
            out.append(f"{name}: missing {sorted(missing)}")
        if extra := set(entry) - ENTRY - OPTIONAL:
            out.append(f"{name}: unknown {sorted(extra)}")
        for key in ENTRY & set(entry):
            if entry[key] in (None, "", [], {}):
                out.append(f"{name}: {key} is empty")
        licence = entry.get("licence") or {}
        if set(licence) != LICENCE:
            out.append(f"{name}: licence keys {sorted(licence)}")
        for key in LICENCE & set(licence):
            if not licence[key]:
                out.append(f"{name}: licence {key} is empty")
        read_on = licence.get("read_on")
        if read_on and read_on != NOT_CHECKED and not DATE.fullmatch(str(read_on)):
            out.append(f"{name}: licence read_on {read_on!r} is not a date")
        versions = entry.get("versions") or []
        for version in versions:
            label = f"{name} {version.get('version', '?')}"
            if missing := VERSION - set(version):
                out.append(f"{label}: missing {sorted(missing)}")
            if extra := set(version) - VERSION - OPTIONAL:
                out.append(f"{label}: unknown {sorted(extra)}")
            for key in VERSION & set(version):
                if version[key] is None or version[key] == "":
                    out.append(f"{label}: {key} is empty")
            if not isinstance(version.get("version", ""), str):
                out.append(f"{label}: version is not a string")
            if not DATE.fullmatch(str(version.get("read_on", ""))):
                out.append(f"{label}: read_on {version.get('read_on')!r} is not a date")
        if versions and sum(1 for v in versions if v.get("default") is True) != 1:
            out.append(f"{name}: not exactly one default version")
        for path in entry.get("used_by") or []:
            if not (root / path).is_file():
                out.append(f"{name}: used_by {path} does not exist")
    for item in data.get("examples") or []:
        if set(item) != EXAMPLE:
            out.append(f"example {item}: keys {sorted(item)}, want {sorted(EXAMPLE)}")
        elif not (root / item["sources"]).is_file():
            out.append(f"example {item['example']}: {item['sources']} does not exist")
        elif not item["sources"].startswith(f"examples/{item['example']}/"):
            out.append(f"example {item['example']}: {item['sources']} is not its own file")
    return out


def entry(data: dict[str, Any], id_: str) -> dict[str, Any]:
    found = [e for e in data["standards"] if e["id"] == id_]
    assert len(found) == 1, id_
    return found[0]


def default(item: dict[str, Any]) -> dict[str, Any]:
    return next(v for v in item["versions"] if v["default"])


def test_the_catalogue_is_whole() -> None:
    assert problems(load()) == []


@pytest.mark.parametrize(
    "path",
    [
        ("standards", 0, "licence"),
        ("standards", 0, "used_by"),
        ("standards", 1, "maintainer"),
        ("standards", 2, "licence", "read_on"),
        ("standards", 0, "versions", 0, "read_on"),
        ("standards", 1, "versions", 0, "source"),
        ("examples", 0, "sources"),
    ],
)
def test_removing_a_field_fails(path: tuple[Any, ...]) -> None:
    data = load()
    parent: Any = data
    for step in path[:-1]:
        parent = parent[step]
    del parent[path[-1]]
    assert problems(data) != []


def test_a_file_that_does_not_exist_fails() -> None:
    data = load()
    data["standards"][0]["used_by"].append("src/factmodel/export/nothing.py")
    assert any("does not exist" in p for p in problems(data))


def test_the_ossie_versions_are_the_ones_the_code_holds() -> None:
    item = entry(load(), "apache-ossie")
    assert {v["version"] for v in item["versions"]} == set(ossie.SPECS)
    assert default(item)["version"] == ossie.DEFAULT_VERSION
    for version in item["versions"]:
        spec = ossie.SPECS[version["version"]]
        assert (version["source"], version["read_on"]) == (spec.url, spec.read_on)


def test_the_dbt_version_is_the_one_the_code_holds() -> None:
    item = entry(load(), "dbt-semantic-models")
    pinned = default(item)
    version = pinned["version"]
    docstring = " ".join((dbt.__doc__ or "").split())
    assert f"Pinned to dbt-core {version} " in docstring
    assert f"({pinned['source']}, read {pinned['read_on']})" in docstring
    notes = (ROOT / "docs/exporters/round-trip-notes.md").read_text(encoding="utf-8")
    assert re.search(rf"Pinned to dbt-core {re.escape(version)}\.\d+ ", notes)
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(rf'"dbt-core>={re.escape(version)}\.\d+"', pyproject)


# The narrower join rule the dbt exporter and D-029 once stated (#52); the dbt join-logic page
# also blocks a primary- or unique-to-foreign join and allows a join to a unique entity.
NARROW_JOIN_RULE = "joins only from a foreign entity to a primary one"


def test_the_dbt_join_rule_is_the_one_the_page_states() -> None:
    docstring = " ".join((dbt.__doc__ or "").split())
    assert (
        "MetricFlow never joins to a foreign entity: it blocks a primary-, unique- or "
        "foreign-to-foreign join as a fan-out, and joins to a primary or unique entity from any "
        "of the three"
    ) in docstring
    assert NARROW_JOIN_RULE not in docstring


def test_no_file_states_the_narrower_dbt_join_rule() -> None:
    """Only D-029 keeps it, as a record is not rewritten, with a dated correction under it."""
    found = []
    for folder in ("src", "docs", "spec", "decisions", "agent", "examples", "tests"):
        for path in sorted(written_files(ROOT, folder)):
            if path.suffix not in {".py", ".md", ".yaml", ".yml"} or path == Path(__file__):
                continue
            text = " ".join(path.read_text(encoding="utf-8").split())
            for at in re.finditer(re.escape(NARROW_JOIN_RULE), text):
                if not text.startswith(". Corrected on ", at.end()):
                    found.append(str(path.relative_to(ROOT)))
    assert found == []


def test_the_ossie_draft_is_read_at_a_commit() -> None:
    """main moved to 0.3.0.dev0, so the draft's address names the commit it was read at (#52)."""
    draft = next(v for v in entry(load(), "apache-ossie")["versions"] if not v["default"])
    assert re.fullmatch(
        r"https://github\.com/apache/ossie/blob/[0-9a-f]{40}/core-spec/spec\.md", draft["source"]
    )
    on_main = [
        str(path.relative_to(ROOT))
        for folder in ("src", "docs", "spec")
        for path in sorted(written_files(ROOT, folder))
        if path.suffix in {".py", ".md", ".yaml"}
        and "github.com/apache/ossie/blob/main/" in path.read_text(encoding="utf-8")
    ]
    assert on_main == []


def test_the_json_schema_version_is_the_one_the_code_holds() -> None:
    item = entry(load(), "json-schema")
    version = default(item)["version"]
    assert f"https://json-schema.org/draft/{version}/schema" == build.DIALECT
    for path in sorted((ROOT / "schemas").glob("*.schema.json")):
        schema = json.loads(path.read_text(encoding="utf-8"))
        assert schema["$schema"] == build.DIALECT, path.name
    validator = f"Draft{version.replace('-', '')}Validator"
    for path in ("src/factmodel/repo.py", "src/factmodel/model/loader.py"):
        text = (ROOT / path).read_text(encoding="utf-8")
        assert re.findall(r"Draft\d+Validator", text) and set(
            re.findall(r"Draft\d+Validator", text)
        ) == {validator}, path
    for path in ("spec/ROADMAP.md", "schemas/README.md"):
        assert f"Draft {version}" in (ROOT / path).read_text(encoding="utf-8"), path
