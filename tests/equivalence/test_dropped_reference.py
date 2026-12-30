"""A reference that may drop rows by a join to an entity it reads no field of (D-034).

The Chinook copy is the example as 0.7.4 had it: the consumer and 11 references join ``track``
and ``genre`` though the request names no genre, and 4 tracks have no genre. Both sides drop
the lines of those tracks, so the layer was proven 31 of 31 (D-031). The harness now gives each
of the 11 items ``error`` in every mode and on both paths, the gate stops a proof made before,
and ``fact migrate`` names the layer.
"""

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from factmodel import migrate
from factmodel.cli import app
from factmodel.core import derived
from factmodel.equivalence import harness
from factmodel.equivalence import trace as tracing
from factmodel.equivalence.corpus import read_corpus
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model
from factmodel.model.types import LayerJoin
from tests.equivalence import test_harness as toy

ROOT = Path(__file__).resolve().parents[2]
LAYER = "customer-purchases"
DAY = "2026-12-22"
DROPS = "the reference may drop rows: track.to-genre: 4 rows of track have no row of genre"
# the references of 0.7.4 that gave other rows once the joins kept every line (D-031)
CHANGED = {
    "revenue-by-country-2024q1",
    "revenue-by-country-2024q2",
    "revenue-by-country-2024q3",
    "revenue-by-country-2024q4",
    "customers-active-by-country-2024",
    "customers-active-country-a-2024q3",
    "tracks-by-country-2024q3",
    "predicate-revenue-country-b-2024",
}
# the same join in a period where no line of a track without a genre falls
UNCHANGED = {
    "customers-active-country-a-2024q1",
    "customers-active-country-a-2024q2",
    "customers-active-country-a-2024q4",
}
GENRES = {
    "l.InvoiceId = i.InvoiceId WHERE": "l.InvoiceId = i.InvoiceId JOIN track AS t ON "
    "t.TrackId = l.TrackId JOIN genre AS g ON g.GenreId = t.GenreId WHERE",
    "invoice.InvoiceId WHERE": "invoice.InvoiceId JOIN track ON invoice_line.TrackId = "
    "track.TrackId JOIN genre ON track.GenreId = genre.GenreId WHERE",
}
runner = CliRunner()


def chinook_0_7_4(tmp_path: Path, where: str = "") -> tuple[Path, str]:
    """A copy of the Chinook example whose consumer and references always join ``track`` and
    ``genre``, and the URL of its seeded SQLite file. ``where`` is a condition over ``genre``
    that both sides add."""
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root, ignore=shutil.ignore_patterns("out"))
    db = tmp_path / "chinook.db"
    subprocess.run(
        [sys.executable, str(root / "seed" / "seed.py"), "sqlite", str(db)],
        check=True,
        capture_output=True,
    )
    compile_py = root / "consumers" / "filter-sql" / "compile.py"
    text = compile_py.read_text(encoding="utf-8")
    needed = 'if "genre" in request or request.get("by") == "genre":'
    assert text.count(needed) == 1
    text = text.replace(needed, "if True:")
    if where:
        returned = "    return where\n"
        assert text.count(returned) == 1
        asked = '"genre" in request or request.get("by") == "genre"'
        text = text.replace(returned, f"    return where if {asked} else [{where!r}, *where]\n")
    compile_py.write_text(text, encoding="utf-8")
    joined = 0
    for path in (root / "semantic" / LAYER / "corpus").glob("*.yaml"):
        item = path.read_text(encoding="utf-8")
        for plain, inner in GENRES.items():
            if plain in item:
                mine = where if " AS g " not in inner else where.replace("genre.", "g.")
                extra = f" {mine} AND" if where else ""
                path.write_text(item.replace(plain, inner + extra), encoding="utf-8")
                joined += 1
    assert joined == 11
    return root, f"sqlite:///{db}"


def _run(root: Path, url: str, corpus: Path | None = None) -> harness.RunResult:
    run = {"url": url, "source": "chinook-sqlite", "dialect": "sqlite", "ran_on": DAY}
    return harness.run(root, load_model(root), LAYER, corpus=corpus, **run)


def _wrong(result: harness.RunResult) -> dict[str, tuple[str, str]]:
    return {i.id: (i.outcome, i.detail) for i in result.items if i.outcome != "pass"}


def _codes(root: Path) -> list[tuple[str, str]]:
    return [(s.name, i.code) for s in run_gate(root).stages for i in s.issues]


@pytest.fixture
def without_the_check(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The harness as 0.8.0 had it: no item is an error for a join of its reference."""
    monkeypatch.setattr(harness, "_drops", lambda item, traced: None)
    yield


def _accepted_before(root: Path, url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patched:
        patched.setattr(harness, "_drops", lambda item, traced: None)
        result = _run(root, url)
        assert {i.outcome for i in result.items} == {"pass"}
        harness.write(root, result)
    assert harness.accept(root, LAYER)


# --- the harness -------------------------------------------------------------------------------


def test_the_eleven_references_of_0_7_4_are_errors(tmp_path: Path) -> None:
    root, url = chinook_0_7_4(tmp_path)
    result = _run(root, url)
    assert _wrong(result) == dict.fromkeys(CHANGED | UNCHANGED, ("error", DROPS))
    summary = result.summary()
    assert summary["counts"]["all"] == {"error": 11, "fail": 0, "pass": 20}
    assert summary["counts"]["same_predicate"]["error"] == 1  # in every mode
    assert summary["proven"] is False
    assert "| error | the reference may drop rows: track.to-genre" in harness.report(result)


def test_without_the_check_the_same_copy_is_proven(tmp_path: Path, without_the_check: None) -> None:
    root, url = chinook_0_7_4(tmp_path)
    result = _run(root, url)
    assert {i.outcome for i in result.items} == {"pass"} and result.proven()


def test_in_same_count_too(tmp_path: Path) -> None:
    root, url = chinook_0_7_4(tmp_path)
    corpus = root / "semantic" / LAYER / "corpus"
    item = next(i for i in read_corpus(corpus) if i.id == "tracks-by-country-2024q3")
    doc = {"id": "tracks-count", "request": item.request, "reference": item.reference}
    (corpus / "32-tracks-count.yaml").write_text(
        json.dumps(doc | {"mode": "same_count"}), encoding="utf-8"
    )
    assert _wrong(_run(root, url))["tracks-count"] == ("error", DROPS)


@pytest.mark.skipif(shutil.which("sqlite3") is None, reason="sqlite3 CLI not installed")
def test_and_on_the_path_the_owner_runs(tmp_path: Path) -> None:
    root, url = chinook_0_7_4(tmp_path)
    script = tmp_path / "eq.sh"
    script.write_text(harness.script(root, load_model(root), LAYER, "sqlite"), encoding="utf-8")
    env = {**os.environ, "SQLITE_DB": url.removeprefix("sqlite:///")}
    done = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, check=True
    )
    results = tmp_path / "results.jsonl"
    results.write_text(done.stdout, encoding="utf-8")
    run = {"source": "chinook-sqlite", "dialect": "sqlite", "ran_on": DAY}
    owner = harness.from_results(root, load_model(root), LAYER, results, **run)
    assert _wrong(owner) == dict.fromkeys(CHANGED | UNCHANGED, ("error", DROPS))


@pytest.mark.parametrize(
    "example, layer", [("chinook", LAYER), ("qcew", "employment-wages")], ids=["chinook", "qcew"]
)
def test_the_examples_have_no_such_reference(example: str, layer: str) -> None:
    root = ROOT / "examples" / example
    model = load_model(root)
    items = read_corpus(root / "semantic" / layer / "corpus")
    found = {i.id: tracing.trace(i.reference, model.layers[layer], model).dropped for i in items}
    assert not {k: v for k, v in found.items() if v}


def test_a_join_that_is_measured_to_keep_every_row_is_not_an_error() -> None:
    """Five Chinook references join ``invoice_line`` and read no field of it: every invoice has
    a line, as the ``join_match`` result of the join says, so the join removes no invoice."""
    root = ROOT / "examples" / "chinook"
    model = load_model(root)
    items = read_corpus(root / "semantic" / LAYER / "corpus")
    unread = [
        i.id
        for i in items
        if " JOIN invoice_line AS l " in i.reference
        and "l." not in i.reference.replace("l.InvoiceId = i.InvoiceId", "")
    ]
    assert len(unread) == 5
    assert derived.unmatched(model, "invoice_line.to-invoice").target == 0


def test_a_probe_that_read_no_row_shows_no_join_to_be_safe(tmp_path: Path) -> None:
    """The probes ran where the tables hold no row: every count is 0 (D-032). A count of 0 over
    no rows does not show that every track has a genre, so the join is not measured."""
    root, url = chinook_0_7_4(tmp_path)
    probes = root / "evidence" / "probes"
    match = probes / "join-match-track-to-genre@2026-10-23.yaml"
    text = match.read_text(encoding="utf-8")
    for key, value in (("source_rows", 296), ("target_rows", 8)):
        assert f"{key}: {value}\n" in text
        text = text.replace(f"{key}: {value}\n", f"{key}: 0\n")
    match.write_text(text.replace("status: confirmed", "status: inferred"), encoding="utf-8")
    rows = probes / "row-count-track@2026-10-23.yaml"
    text = rows.read_text(encoding="utf-8")
    assert "row_count: 300\n" in text
    rows.write_text(text.replace("row_count: 300\n", "row_count: 0\n"), encoding="utf-8")
    model = load_model(root)
    counts = derived.unmatched(model, "track.to-genre")
    assert (counts.source, counts.target) == (None, None)
    wrong = _wrong(_run(root, url))
    why = "track.to-genre: rows of track without a row of genre are not measured"
    assert wrong == dict.fromkeys(CHANGED | UNCHANGED, ("error", f"{DROPS.split(': ')[0]}: {why}"))


def test_a_record_without_target_rows_shows_nothing_of_the_target_side(tmp_path: Path) -> None:
    """A ``join_match`` record made before the probe returned ``target_rows``: whether it read
    a row of the target is not known, so the five references that join ``invoice_line`` from
    ``invoice`` and read no field of it are errors until the probe is run again."""
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root, ignore=shutil.ignore_patterns("out"))
    match = root / "evidence" / "probes" / "join-match-invoice-line-to-invoice@2026-10-23.yaml"
    text = match.read_text(encoding="utf-8")
    kept = [line for line in text.splitlines() if "target_rows" not in line]
    assert len(kept) == len(text.splitlines()) - 1
    match.write_text("\n".join(kept) + "\n", encoding="utf-8")
    model = load_model(root)
    items = read_corpus(root / "semantic" / LAYER / "corpus")
    found = [i.id for i in items if tracing.trace(i.reference, model.layers[LAYER], model).dropped]
    assert len(found) == 5 and all(i.startswith("customers-active-") for i in found)


# --- a join no probe measured ------------------------------------------------------------------

INNER = "JOIN areas ON employment.area_code = areas.area_code "
NOT_MEASURED = (
    "the reference may drop rows: employment.in-area: rows of employment without a row of "
    "areas are not measured"
)


def _toy_with_an_inner_join(tmp_path: Path) -> tuple[Path, str]:
    root, url = toy._model(tmp_path)
    for path in (root / "semantic" / "employment" / "corpus").glob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace(f"LEFT {INNER}", INNER), encoding="utf-8")
    return root, url


def test_a_join_that_is_not_measured_is_an_error(tmp_path: Path) -> None:
    root, url = _toy_with_an_inner_join(tmp_path)
    wrong = {i.id: i.detail for i in toy._run(root, url).items if i.outcome == "error"}
    assert wrong == dict.fromkeys(["count-2025", "total-2024", "total-2025"], NOT_MEASURED)


def test_a_left_join_to_the_same_entity_is_not(tmp_path: Path) -> None:
    root, url = toy._model(tmp_path)
    assert set(toy._outcomes(toy._run(root, url)).values()) == {"pass"}


def test_nor_a_join_to_an_entity_the_reference_reads(tmp_path: Path) -> None:
    root, _ = toy._model(tmp_path)
    model = load_model(root)
    layer = model.layers["employment"]
    read = (
        f"SELECT areas.area_title, SUM(employment.employment) FROM employment {INNER}"
        "GROUP BY areas.area_title"
    )
    unread = f"SELECT SUM(employment.employment) FROM employment {INNER}"
    assert tracing.trace(read, layer, model).dropped == ()
    assert tracing.trace(unread, layer, model).dropped == (NOT_MEASURED.split(": ", 1)[1],)


# --- the gate and fact migrate -----------------------------------------------------------------


def test_a_proof_made_before_fails_the_gate_with_dropped_reference_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, url = chinook_0_7_4(tmp_path)
    _accepted_before(root, url, monkeypatch)
    assert _codes(root) == [("layers", "dropped_reference")] * 11
    messages = [i.message for s in run_gate(root).stages for i in s.issues]
    assert {m.split("'")[1] for m in messages} == CHANGED | UNCHANGED
    assert all(m.endswith(DROPS.split("rows: ", 1)[1]) for m in messages)
    assert migrate.report(root).dropped == (LAYER,)
    out = runner.invoke(app, ["migrate", "--root", str(root)]).output
    assert f"correct the corpus (D-034): layer {LAYER} is reviewed" in out
    assert runner.invoke(app, ["check", "--root", str(root)]).exit_code != 0


def test_the_example_as_it_is_passes_and_migrate_names_no_layer() -> None:
    root = ROOT / "examples" / "chinook"
    assert run_gate(root).passed
    assert migrate.report(root).dropped == ()


def test_an_item_that_did_not_pass_is_not_counted(tmp_path: Path) -> None:
    """The eleven items are known gaps, so a first run that holds them as errors is proven, and
    the gate does not count them."""
    root, url = chinook_0_7_4(tmp_path)
    corpus = root / "semantic" / LAYER / "corpus"
    for path in corpus.glob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        if any(inner in text for inner in GENRES.values()):
            path.write_text(text + "known_gap: Joins the genre unasked.\n", encoding="utf-8")
    (root / "equivalence" / "accepted.json").write_text('{"layers": {}}\n', encoding="utf-8")
    result = _run(root, url)
    assert set(_wrong(result)) == CHANGED | UNCHANGED and result.proven()
    harness.write(root, result)
    assert harness.accept(root, LAYER)
    assert "dropped_reference" not in {code for _, code in _codes(root)}
    assert migrate.report(root).dropped == ()


def test_a_corpus_named_by_a_pin_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, url = chinook_0_7_4(tmp_path)
    outside = tmp_path / "outside"
    shutil.move(root / "semantic" / LAYER / "corpus", outside)
    consumer = root / "semantic" / LAYER / "consumer.yaml"
    text = consumer.read_text(encoding="utf-8")
    assert "  location: corpus" in text
    pinned = f"  location: {outside}\n  pin: questions@2026-12-22"
    consumer.write_text(text.replace("  location: corpus", pinned), encoding="utf-8")
    with monkeypatch.context() as patched:
        patched.setattr(harness, "_drops", lambda item, traced: None)
        harness.write(root, _run(root, url, corpus=outside))
    assert harness.accept(root, LAYER)
    assert _codes(root) == []
    consumer.write_text(text.replace("  location: corpus", pinned.split("\n")[0]), "utf-8")
    assert ("layers", "stale_accepted") in _codes(root)  # the consumer file changed


@pytest.mark.parametrize("comment", ["", " -- music", ";", "; -- music", "; /* music */"])
def test_a_comment_on_a_join_with_a_filter_leaves_it_not_measured(comment: str) -> None:
    """The counts of a join do not hold for the target of one that keeps some of its rows alone."""
    model = load_model(ROOT / "examples" / "chinook")
    track = model.entities["track"]
    (link,) = (r for r in track.relationships if r.key == "to-genre")
    links = [r for r in track.relationships if r.key != "to-genre"]
    join = "track.GenreId = genre.GenreId AND genre.Name <> 'Opera'"
    links.append(link.model_copy(update={"join": join + comment}))
    changed = track.model_copy(update={"relationships": links})
    model = replace(model, entities={**model.entities, "track": changed})
    query = f"SELECT COUNT(DISTINCT genre.GenreId) FROM genre JOIN track ON {join}"
    found = tracing.trace(query, model.layers[LAYER], model)
    why = "rows of genre without a row of track are not measured"
    assert found.dropped == (f"track.to-genre: {why}",)


def _with_genre_join(tmp_path: Path, join: str) -> Path:
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    path = root / "physical" / "entities" / "track.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    (link,) = (r for r in doc["relationships"] if r["key"] == "to-genre")
    link["join"] = join
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return root


def _for_a_role(tmp_path: Path, join: str, name: str) -> tracing.Trace:
    """The trace of a reference that joins on the key and ``name``, where the layer reads
    ``genre`` in a role."""
    model = load_model(_with_genre_join(tmp_path, join))
    layer = model.layers[LAYER]
    entities = [
        e.model_copy(update={"role": "style"}) if e.entity == "genre" else e for e in layer.entities
    ]
    joins = [
        LayerJoin.model_validate({"join": j, "to": "style"}) if j == "track.to-genre" else j
        for j in layer.joins or []
    ]
    layer = layer.model_copy(update={"entities": entities, "joins": joins, "concepts": []})
    on = f"track.GenreId = style.GenreId AND {name.replace('genre.', 'style.')}"
    query = f"SELECT COUNT(DISTINCT style.GenreId) FROM genre AS style JOIN track ON {on}"
    return tracing.trace(query, layer, model)


@pytest.mark.parametrize("name", ["genre.GenreId = 1.0", "genre.Name = 'Sci.Fi'"])
def test_a_join_with_a_comment_and_a_filter_is_not_measured_for_a_role(
    tmp_path: Path, name: str
) -> None:
    """Under the name of a role the join is written anew, and with no comment its text has the
    look of the equality form, whose sides would be fields."""
    found = _for_a_role(tmp_path, f"track.GenreId = /* key */ genre.GenreId AND {name}", name)
    why = "rows of style without a row of track are not measured"
    assert found.dropped == (f"track.to-genre: {why}",)


GENRE = "track.GenreId = genre.GenreId AND genre.Name = genre.Name"
ALONE = "genre.Name = genre.Name"
VALUE = "genre.GenreId = 1.0"
NO_TRACK = "track.to-genre: rows of style without a row of track are not measured"
# each join, its condition on the target alone, and whether the reference is flagged
IN_A_ROLE = {
    "equality form": (GENRE, ALONE, False),
    "two spaces": (GENRE.replace("= ", "=  ", 1), ALONE, False),
    "block at the end": (f"{GENRE} /* c */", ALONE, True),
    "block after ;": (f"{GENRE}; /* c */", ALONE, True),
    "block before the key": (GENRE.replace("= ", "= /* key */ ", 1), ALONE, True),
    "two spaces, block at the end": (GENRE.replace("= ", "=  ", 1) + " /* c */", ALONE, True),
    "value, two spaces": (f"track.GenreId =  genre.GenreId AND {VALUE}", VALUE, False),
    "value, block at the end": (f"track.GenreId = genre.GenreId AND {VALUE} /* c */", VALUE, True),
    "value, block after ;": (f"track.GenreId = genre.GenreId AND {VALUE}; /* c */", VALUE, True),
    "value, block before the key": (
        f"track.GenreId = /* key */ genre.GenreId AND {VALUE}",
        VALUE,
        True,
    ),
    "value, two spaces, block at the end": (
        f"track.GenreId =  genre.GenreId AND {VALUE} /* c */",
        VALUE,
        True,
    ),
}


@pytest.mark.parametrize("name", IN_A_ROLE)
def test_a_condition_on_the_target_alone_for_a_role(tmp_path: Path, name: str) -> None:
    """A join with a comment is SQL also after it is written anew for a role. One with no comment
    is left as it was: there the second space goes, and the join is in the equality form."""
    join, condition, flagged = IN_A_ROLE[name]
    found = _for_a_role(tmp_path, join, condition)
    assert (found.joins_as_declared, found.joins_otherwise) == (("track.to-genre",), ())
    assert found.dropped == ((NO_TRACK,) if flagged else ())


@pytest.mark.parametrize(
    ("join", "measured"),
    [
        (GENRE, True),
        (f"{GENRE} /* c */", False),
        (GENRE.replace("= ", "=  ", 1), False),
        (f"{GENRE}; /* c */", False),
        (GENRE.replace("= ", "= /* key */ ", 1), False),
        (f"{GENRE}; /* c */;", False),
        (f"{GENRE};\t; -- c", False),
    ],
    ids=[
        "equality form",
        "block at the end",
        "two spaces",
        "block after ;",
        "block before the key",
        "block between two ;",
        "line comment after two ;",
    ],
)
def test_a_condition_on_the_target_alone_is_seen_in_sql(
    tmp_path: Path, join: str, measured: bool
) -> None:
    """The equality form holds a field against a field and does not say that a condition reads the
    target alone. SQL does, and a join with a comment is SQL."""
    model = load_model(_with_genre_join(tmp_path, join))
    query = f"SELECT COUNT(DISTINCT genre.GenreId) FROM genre JOIN track ON {GENRE}"
    found = tracing.trace(query, model.layers[LAYER], model)
    assert (found.joins_as_declared, found.joins_otherwise) == (("track.to-genre",), ())
    why = "track.to-genre: rows of genre without a row of track are not measured"
    assert found.dropped == (() if measured else (why,))
