"""The models of the shared set of SQL forms: a case of the kind ``reference`` names one of them.

Four read the visits of persons, whose table ``person`` keeps a row for each version and has a
current-row rule: ``visits``; ``visits-main-schema``, where the table and its rule are written
with the schema; ``visits-two-schemas``, where the tables of ``person`` and ``clinic`` share
their last name; and ``visits-shared-last-name``, where the table of ``person`` is named like
the entity ``clinic``. ``invoices`` is the Chinook example with the total of an invoice, which a
join to the lines of the invoice repeats.

``Built`` is one of them on one engine, with the references as items of its corpus."""

import contextlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.equivalence import compare, harness
from factmodel.equivalence import trace as tracing
from factmodel.gate.runner import run_gate
from factmodel.model.loader import Model, load_model
from factmodel.status import status
from tests import engines
from tests.equivalence.test_repeated_reference import chinook
from tests.gate.test_roles_of_an_entity import _with_roles
from tests.gate.test_rows_picked_by_a_join import PERSON, _change
from tests.sql_forms import findings, sources

DAY = "2026-10-27"
CLINIC = "physical/entities/clinic.yaml"
# the consumer of every model here gives the statement of the request as it is
CONSUMER = 'def compile(request, layer):\n    return request["sql"]\n'


@dataclass(frozen=True)
class SetModel:
    """``files`` writes the model into a folder and gives its root; ``rows`` makes its tables."""

    engines: tuple[str, ...]
    layer: str
    source: str
    consumer: str
    files: Callable[[Path], Path]
    rows: str
    by_rule: bool  # the layer reads an entity by its current-row rule, so fact status names it


# --- the visits --------------------------------------------------------------------------------

RULE = "valid_to IS NULL"


def _visits(person: str = "person", clinic: str = "clinic") -> str:
    return f"""
CREATE TABLE {person} (sk INTEGER, person_id INTEGER, valid_from INTEGER, valid_to INTEGER,
 state TEXT);
CREATE TABLE {clinic} (clinic_id INTEGER, valid_from INTEGER, valid_to INTEGER, name TEXT);
CREATE TABLE visit (id INTEGER, person_id INTEGER, person_sk INTEGER, clinic_id INTEGER,
 day INTEGER, amount INTEGER);
INSERT INTO {person} VALUES (1, 1, 0, 30, 'MA'), (2, 1, 30, NULL, 'TX'), (3, 2, 0, NULL, 'CA');
INSERT INTO {clinic} VALUES (1, 0, 50, 'Old name'), (1, 50, NULL, 'New name');
INSERT INTO visit VALUES (1, 1, 1, 1, 5, 100), (2, 1, 1, 1, 20, 10), (3, 1, 2, 1, 40, 1000),
 (4, 2, 3, 1, 60, 1);
"""


def _two_schemas(person: str, clinic: str) -> str:
    return "CREATE SCHEMA dwh; CREATE SCHEMA raw;" + _visits(person, clinic)


def _by_rule(rule: str) -> dict[str, Any]:
    return {"entity": "person", "current_row_rule": rule}


def _plain(folder: Path) -> Path:
    return _with_roles(folder, _by_rule(RULE), joins=["visit.to-current"])


def _main_schema(folder: Path) -> Path:
    rule = f"main.person.{RULE}"
    root = _with_roles(folder, _by_rule(rule), joins=[])

    def edit(person: dict[str, Any]) -> None:
        person["physical_name"] = "main.person"
        person["keys"]["current_row_rule"] = rule

    _change(root, PERSON, edit)
    return root


def _named(person: str, clinic: str, *listed: dict[str, Any]) -> Callable[[Path], Path]:
    """The visits whose two tables have these names; the layer also lists ``listed``."""

    def files(folder: Path) -> Path:
        root = _with_roles(folder, _by_rule(RULE), *listed, joins=[])
        _change(root, PERSON, lambda entity: entity.update(physical_name=person))
        _change(root, CLINIC, lambda entity: entity.update(physical_name=clinic))
        return root

    return files


def _of_visits(on: tuple[str, ...], files: Callable[[Path], Path], rows: str) -> SetModel:
    consumer = "consumers/visits/compile.py"
    return SetModel(on, "visits", "stats-db", consumer, files, rows, by_rule=True)


# --- the invoices ------------------------------------------------------------------------------

INVOICES = """
CREATE TABLE "Invoice" ("InvoiceId" INTEGER, "CustomerId" INTEGER, "InvoiceDate" TEXT,
 "BillingCountry" TEXT, "Total" DECIMAL(10, 2));
CREATE TABLE "InvoiceLine" ("InvoiceLineId" INTEGER, "InvoiceId" INTEGER, "TrackId" INTEGER,
 "UnitPrice" DECIMAL(10, 2), "Quantity" INTEGER);
INSERT INTO "Invoice" VALUES (1, 1, '2024-01-01', 'A', 50), (2, 2, '2024-01-01', 'A', 50),
 (3, 3, '2024-01-01', 'B', 40), (4, 4, '2024-01-01', 'B', 40);
INSERT INTO "InvoiceLine" VALUES (1, 1, 10, 25, 1), (2, 1, 20, 25, 1), (3, 2, 20, 50, 1);
"""


def _invoices(folder: Path) -> Path:
    root, _ = chinook(folder)
    for kept in (root / "equivalence").glob("*.json"):
        kept.unlink()  # the runs of the example are of another corpus
    return root


BOTH = (engines.SQLITE, engines.DUCKDB)
# SQLite has no schemas in one file
SCHEMAS = (engines.DUCKDB,)
OTHER = {"entity": "clinic", "role": "other", "current_row_rule": None}
MODELS = {
    "visits": _of_visits(BOTH, _plain, _visits()),
    "visits-main-schema": _of_visits(BOTH, _main_schema, _visits()),
    "visits-two-schemas": _of_visits(
        SCHEMAS,
        _named("dwh.dim_person", "raw.dim_person"),
        _two_schemas("dwh.dim_person", "raw.dim_person"),
    ),
    "visits-shared-last-name": _of_visits(
        SCHEMAS,
        _named("dwh.clinic", "raw.clinic", OTHER),
        _two_schemas("dwh.clinic", "raw.clinic"),
    ),
    "invoices": SetModel(
        BOTH,
        "customer-purchases",
        "chinook-sqlite",
        "consumers/filter-sql/compile.py",
        _invoices,
        INVOICES,
        by_rule=False,
    ),
}


# --- a corpus and its run ----------------------------------------------------------------------


def write_item(corpus: Path, item: Mapping[str, Any]) -> None:
    # JSON is YAML but for a character outside the first plane or a control character
    text = json.dumps(item, ensure_ascii=False)
    text = re.sub(r"[^\x20-\x7e]", lambda c: f"\\U{ord(c[0]):08X}", text)
    (corpus / f"{item['id']}.yaml").write_text(text, encoding="utf-8")


def both_ways(
    root: Path,
    model: Model,
    layer: str,
    how: Mapping[str, Any],
    database: tuple[str, dict[str, str]],
) -> tuple[harness.RunResult, harness.RunResult]:
    """The local run of the corpus, and the run from what its script prints. ``how`` names the
    source, the dialect and the day. The current folder is the one the database is named from."""
    url, variables = database
    local = harness.run(root, model, layer, url=url, **how)
    script = Path("script.sh").absolute()
    script.write_text(harness.script(root, model, layer, how["dialect"]), encoding="utf-8")
    env = {**os.environ, **variables}
    env.pop("RUN_SQL", None)  # it names another command than the shell of the engine
    done = subprocess.run(["bash", str(script)], env=env, capture_output=True, check=True)
    results = script.with_name("results.jsonl")
    results.write_bytes(done.stdout)
    return local, harness.from_results(root, model, layer, results, **how)


def _said(result: harness.RunResult, name: str) -> str:
    """The outcome of the item, with its detail when it is no pass."""
    (item,) = [item for item in result.items if item.id == name]
    return item.outcome if item.outcome == "pass" else f"{item.outcome}: {item.detail}"


class Built:
    """A model of the set on one engine, in a folder, with one item for each reference."""

    def __init__(self, name: str, engine: str, folder: Path, references: Mapping[str, str]):
        self.name, self.of, self.engine, self.folder = name, MODELS[name], engine, folder
        self.root = self.of.files(folder)
        self.references = references
        _change(self.root, f"sources/{self.of.source}.yaml", lambda s: s.update(engine=engine))
        (self.root / self.of.consumer).write_text(CONSUMER, encoding="utf-8")
        corpus = self._corpus(self.root)
        shutil.rmtree(corpus)
        corpus.mkdir()
        for item, sql in references.items():
            entry = {"id": item, "request": {"sql": sql}, "reference": sql, "mode": "same_rows"}
            write_item(corpus, entry)
        self.model = load_model(self.root)
        self.how: dict[str, Any] = {"source": self.of.source, "dialect": engine, "ran_on": DAY}

    def _corpus(self, root: Path) -> Path:
        return root / "semantic" / self.of.layer / "corpus"

    @cached_property
    def database(self) -> tuple[str, dict[str, str]]:
        """Made when a check needs it: the trace and ``fact status`` read files only."""
        return engines.database(self.engine, self.folder, self.of.rows)

    def rows(self, item: str) -> engines.Result:
        """What the engine returns for the reference, rendered for the tables of the model."""
        sql = self._rendered(item)
        assert self.database  # the file is there
        return engines.run(self.engine, sql, self.folder)

    def _rendered(self, item: str) -> str:
        """What the engine runs for the reference. One that reads anything but the tables of the
        model and its own CTEs, such as a system table or a file, is no case, and neither is one
        whose CTE is not known to be seen where it is read."""
        tables = harness.setup(self.root, self.model, self.of.layer).tables
        sql = compare.render(compare.bind(self.references[item], tables), self.engine)
        named = {entity.physical_name for entity in self.model.entities.values()}
        found = sources.outside(sql, self.engine, named)
        assert not found, (
            f"{item} reads {', '.join(found)}, not known to be a table of {self.name} or a CTE"
        )
        return sql

    @cached_property
    def _runs(self) -> tuple[harness.RunResult, harness.RunResult]:
        with contextlib.chdir(self.folder):
            return both_ways(self.root, self.model, self.of.layer, self.how, self.database)

    def _compared(self, root: Path, model: Model) -> harness.RunResult:
        """The local run of a version of factmodel without the checks of references: each item is
        what the comparison on the engine gives."""
        with contextlib.chdir(self.folder), pytest.MonkeyPatch.context() as patched:
            patched.setattr(harness, "_unsound", lambda item, traced: None)
            return harness.run(root, model, self.of.layer, url=self.database[0], **self.how)

    @cached_property
    def _comparison(self) -> harness.RunResult:
        return self._compared(self.root, self.model)

    def outcomes(self, item: str) -> tuple[str, str]:
        """What the local run and the script say of the item. Where the trace names a fault, they
        say so before the engine is asked, so the comparison is asked first. A reference that does
        not pass it, such as one that the engine refuses or that reads no row there, is no case."""
        self._rendered(item)
        said = _said(self._comparison, item)
        assert said == "pass", f"{item} is no case on {self.engine}, its comparison gives [{said}]"
        local, script = self._runs
        return _said(local, item), _said(script, item)

    # the places that read the trace

    def says(self, place: str, item: str) -> findings.Lines:
        if place == findings.TRACE:
            layer = self.model.layers[self.of.layer]
            return findings.of_trace(tracing.trace(self.references[item], layer, self.model))
        if place == findings.STATUS:
            return findings.of_status(self._status, self.of.layer, item)
        assert place == findings.CHECK, place
        return self._gate(item)

    @cached_property
    def _status(self) -> list[str]:
        return list(status(self.root).lines())

    def _gate(self, item: str) -> findings.Lines:
        """What the gate says of the reviewed layer when its accepted run counts the item as
        passed. A version of factmodel without the checks of references writes such a run. The
        corpus is this item alone, so no other entry can stop the run or fill a list."""
        self._rendered(item)
        folder = self.folder / f"check-{item}"
        root = folder / "model"
        shutil.copytree(self.root, root)
        for other in self._corpus(root).iterdir():
            if other.name != f"{item}.yaml":
                other.unlink()
        layer = self.of.layer
        model = load_model(root)
        run = self._compared(root, model)
        harness.write(root, run)
        harness.accept(root, layer, model)
        said = _said(run, item)
        assert said == "pass", f"no accepted run counts {item} as passed, it gives [{said}]"
        _change(root, f"semantic/{layer}/layer.yaml", lambda d: d.update(status="reviewed"))
        done = CliRunner().invoke(app, ["project", "--root", str(root)])
        assert done.exit_code == 0, done.output
        report = run_gate(root)
        unread = findings.not_read(report, layer)
        assert not unread, f"the gate does not read the run that counts {item} as passed: {unread}"
        return findings.of_gate(report, item)
