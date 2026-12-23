"""Turn probe results into evidence and findings (``fact probe intake``).

A results file is JSON lines: a header ``{source, pin, environment, data_quality, ran_on}``,
then one line per probe, ``{probe, measurement}`` or ``{probe, error}``. Intake keeps numbers
only, drops anything that looks like an email or an identifier, and writes one evidence file
per probe: ``evidence/probes/<probe-id>@<date>.yaml``. A result in its expected range is cited
by the fact it tests; a result out of range opens a finding. Only a result on representative
data is ``confirmed`` and so confirms the fact (D-014); on synthetic or unknown data the record is
``inferred`` and the fact stays ``inferred``, unless the model sets
``treat_synthetic_as_representative``. A probe that read no row confirms nothing (D-032): its
record is ``inferred`` on any data, carries a note that says so, is cited by no fact and opens
no finding, for an empty table is not a violation. A measurement that holds a number that is
not finite, or a negative number, is rejected like one with no number at all. Running intake
twice on the same file changes nothing.

A result never writes over the record of another run (D-045). The record of a probe and a day
is replaced only by a result of the same run: the same source, pin, environment, data quality
and probe fingerprint. Another result of that day is written beside it, numbered as the
snapshots of a day are: ``evidence/probes/<probe-id>@<date>_<n>.yaml`` with the ID
``ev-<probe-id>-<date>-<n>``, from 2 on. The command counts such results.

A result on data the model does not count is taken in beside a record of its probe on data
the model counts and does not speak for the probe (D-039): the command counts such results.
A result that names a fingerprint does not set such a record aside when the record names
none (D-041).

A result line names the version of the probe that made it (``probe_fingerprint``, D-033). A
line whose fingerprint is not the one of the model's probe now was made by another query: it
is rejected and no file is written. A line without one (an older script, a runner written by
hand) is taken in as before, its record holds no fingerprint, and the command counts it;
once the model holds a record of the probe that names a fingerprint, such a line is rejected
too, for it would stand in for a result that says which query made it.
"""

import hashlib
import io
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from factmodel.io.yaml_strict import loads
from factmodel.model.loader import Model, inspect_model
from factmodel.model.types import EvidenceRecord, Probe
from factmodel.probes import fingerprint, on_counted_data, results_of
from factmodel.probes.build import ROLLUP_COMPARED, ROWS_READ, rollup_without_a_value, rows_read
from factmodel.schemas.build import pattern

HEADER_KEYS = ("source", "pin", "environment", "data_quality", "ran_on")
SLUG = re.compile(pattern("slug"))
# the note of a record whose probe read no row (D-032)
READ_NO_ROW = "The probe read no row, so the result confirms nothing (D-032)."


def not_compared_note(without: float | int, counted: float | int) -> str:
    """The note of a rollup record some of whose parents had no value to compare (D-036)."""
    return (
        f"{_whole(without)} of {_whole(counted)} parents with nothing suppressed had no value "
        "on one side and were not compared (D-036)."
    )


def _whole(count: float | int) -> str:
    return str(int(count)) if float(count).is_integer() else str(count)


class IntakeError(ValueError):
    """A results file cannot be read."""


@dataclass
class IntakeResult:
    confirmed: list[str] = field(default_factory=list)
    out_of_range: list[str] = field(default_factory=list)
    read_no_row: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    no_fingerprint: list[str] = field(default_factory=list)
    # rollup probes some of whose parents had no value to compare, with the count (D-036)
    not_compared: list[str] = field(default_factory=list)
    # probes whose result on other data was taken in beside a record on data the model
    # counts that still stands: the result does not speak for the probe (D-039)
    beside: list[str] = field(default_factory=list)
    # probes whose result was written beside a record of the same day made by another run,
    # each with the file it was written to (D-045)
    second: list[str] = field(default_factory=list)
    # results written beside a retracted record of the same run, which is kept (issue #166)
    beside_retracted: list[str] = field(default_factory=list)
    # facts that cited a record this intake wrote again as one that does not confirm, with
    # the ID taken out of the fact; and those of them left with no evidence at all
    uncited: list[str] = field(default_factory=list)
    without_evidence: list[str] = field(default_factory=list)
    written: list[Path] = field(default_factory=list)


def read_results(path: Path) -> tuple[dict[str, str], list[dict[str, Any]]]:
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    try:
        rows = [json.loads(line) for line in lines]
    except json.JSONDecodeError as error:
        raise IntakeError(f"{path}: line {error.lineno} is not JSON") from error
    if not rows or not all(isinstance(r, dict) for r in rows):
        raise IntakeError(f"{path}: expected JSON objects, one per line")
    header = rows[0]
    missing = [k for k in HEADER_KEYS if not header.get(k)]
    if missing:
        raise IntakeError(f"{path}: the header line lacks {missing}")
    return {k: str(header[k]) for k in HEADER_KEYS}, rows[1:]


def clean_measurement(raw: Any) -> dict[str, float | int] | None:
    """Numbers under slug keys only; None when nothing usable is left."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, float | int] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not SLUG.match(key) or isinstance(value, bool):
            continue
        if isinstance(value, int | float):
            out[key] = value
    return out or None


def unusable_keys(raw: Any) -> list[str]:
    """Keys whose value is a number that is not finite, or negative. Every probe counts rows,
    so such a value is a broken measurement, never a result (NaN would pass every bound)."""
    if not isinstance(raw, dict):
        return []
    return sorted(
        str(key)
        for key, value in raw.items()
        if isinstance(value, int | float)
        and not isinstance(value, bool)
        and (not math.isfinite(value) or value < 0)
    )


def row_count_not_a_number(kind: str, raw: Any) -> str | None:
    """The row count key of the kind (``ROWS_READ``) when the line holds it with a value that
    is not a number: a null, a string, a boolean. ``clean_measurement`` would drop it, and a
    record without its row count is not asked whether it read a row (D-032), so the line is
    rejected. A line without the key is not named: item 5 of D-032 keeps it.

    The row count of a ``rollup`` is read from four counts (D-036), so each of them is asked."""
    key = ROWS_READ.get(kind)
    if key is None or not isinstance(raw, dict):
        return None
    for name in (key, *ROLLUP_COMPARED) if kind == "rollup" else (key,):
        if name not in raw:
            continue
        value = raw[name]
        if isinstance(value, bool) or not isinstance(value, int | float):
            return str(name)
    return None


# the counts of a join_match result, each a number of rows
JOIN_COUNTS = ("source_rows", "orphans_left", "orphans_right", "target_rows")


def _shown(value: float | int) -> str:
    return _whole(value) if value < 10**15 else f"{value:.6g}"


def contradiction(
    kind: str, measurement: Mapping[str, float | int], rows_of_source: float | int | None
) -> str | None:
    """Why the counts of a ``join_match`` result contradict each other, or None (issue #160).
    A count of rows is a whole number; the rows without a partner are among the rows read
    (``orphans_left`` among ``source_rows``, ``orphans_right`` among ``target_rows``); and the
    rows with a key are among the rows of the source, when the same results file holds its
    ``row_count``. The join table of a layer shows no count for such a record (section 6 of
    spec/VOCABULARY.md), so the result is not taken in as one that confirms."""
    if kind != "join_match":
        return None
    for key in JOIN_COUNTS:
        value = measurement.get(key)
        if value is not None and value != int(value):
            return f"{key} is {value}, not a whole number of rows"
    pairs = [
        (
            "orphans_left",
            measurement.get("orphans_left"),
            "source_rows",
            measurement.get("source_rows"),
        ),
        (
            "orphans_right",
            measurement.get("orphans_right"),
            "target_rows",
            measurement.get("target_rows"),
        ),
        (
            "source_rows",
            measurement.get("source_rows"),
            "the row_count of the source",
            rows_of_source,
        ),
    ]
    for part, some, whole, every in pairs:
        if some is not None and every is not None and some > every:
            return f"{part} is {_shown(some)}, above {whole}, {_shown(every)}"
    return None


def _rows_by_entity(
    probes: Mapping[str, Probe], rows: list[dict[str, Any]]
) -> dict[str, float | int]:
    """The ``row_count`` each entity has in this results file, where it is a whole number."""
    found: dict[str, float | int] = {}
    for row in rows:
        probe = probes.get(str(row.get("probe")))
        raw = row.get("measurement")
        if probe is None or probe.probe_kind != "row_count" or not isinstance(raw, dict):
            continue
        value = raw.get("row_count")
        if isinstance(value, bool) or not isinstance(value, int | float):
            continue
        if math.isfinite(value) and value >= 0 and value == int(value):
            found[probe.entity or probe.fact] = value
    return found


def derived(kind: str, measurement: dict[str, float | int]) -> dict[str, float | int]:
    """Rates computed from counts, so probes never divide in SQL."""
    out = dict(measurement)
    if kind == "join_match" and measurement.get("source_rows"):
        out["match_rate"] = round(1 - measurement["orphans_left"] / measurement["source_rows"], 6)
    if kind == "null_rate" and measurement.get("row_count"):
        rows = measurement["row_count"]
        out["null_rate"] = round((rows - measurement.get("non_null", 0)) / rows, 6)
    return out


def in_range(probe: Probe, measurement: dict[str, float | int]) -> bool | None:
    """True or False against the expected ranges; None when nothing is expected."""
    if not probe.expected:
        return None
    for metric, bounds in probe.expected.items():
        value = measurement.get(metric)
        if value is None:
            return False
        if bounds.min is not None and value < bounds.min:
            return False
        if bounds.max is not None and value > bounds.max:
            return False
    return True


def yaml_rt() -> YAML:
    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    yaml.width = 4096  # keep the author's line breaks; never re-wrap text
    return yaml


def _dump(doc: Any, yaml: YAML | None = None, wide: bool = False) -> str:
    """``wide`` keeps a long value on its line: a probe fingerprint is one word."""
    if yaml is None:
        yaml = YAML(typ="safe", pure=True)
        yaml.default_flow_style = False
        if wide:
            yaml.width = 4096
        yaml.sort_base_mapping_type_on_output = False  # type: ignore[assignment]
    buf = io.StringIO()
    yaml.dump(doc, buf)
    return buf.getvalue()


def _write(path: Path, text: str, written: list[Path]) -> None:
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    written.append(path)


def evidence_id(probe_id: str, day: str, number: int = 1) -> str:
    """The ID of the record of a probe and a day; from the second record of the day on it
    ends in the number of the record (D-045)."""
    value = f"ev-{probe_id}-{day}"
    of_the_day = "" if number == 1 else f"-{number}"
    if len(value) + len(of_the_day) <= 64:
        return value + of_the_day
    return f"ev-{hashlib.sha1(value.encode()).hexdigest()[:12]}-{day}{of_the_day}"


# what makes two results of a probe and a day results of one run (D-045)
SAME_RUN = ("source", "pin", "environment", "data_quality", "probe_fingerprint")


def _held(path: Path, ev_id: str) -> dict[str, Any] | None:
    """The record ``ev_id`` as the file holds it; an empty one when the file does not read or
    holds no such record, so that nothing is written over a file that is not understood."""
    try:
        data = loads(path.read_text(encoding="utf-8"), path.name).data
    except (OSError, ValueError):
        return {}
    found = data.get("records") if isinstance(data, dict) else None
    records = found if isinstance(found, list) else []
    for record in records:
        if isinstance(record, dict) and record.get("id") == ev_id:
            return record if len(records) == 1 else {}
    return {}


def _place(
    root: Path,
    known: Mapping[str, EvidenceRecord],
    record: dict[str, Any],
    probe_id: str,
    day: str,
    measurement: Mapping[str, float | int],
) -> tuple[Path, str, bool] | str:
    """Where the record of a result goes (D-045): the first file of the probe and day that
    does not exist, or that holds one record, of the same run. A file that holds the record of
    another run, more than one record, or no record that reads is passed by, and so is an ID
    that a record in another file holds.

    A retracted record is never written over (issue #166): a person said its result is wrong.
    A result of the same run with the counts of that record is that result again, and the ID
    of the record is returned in place of a path. A result of the same run with other counts
    goes to the next file; the third value says that it passed a retracted record of its run."""
    folder = root / "evidence" / "probes"
    number = 1
    passed = False
    while True:
        ev_id = evidence_id(probe_id, day, number)
        of_the_day = "" if number == 1 else f"_{number}"
        path = folder / f"{probe_id}@{day}{of_the_day}.yaml"
        if path.exists() or path.is_symlink():
            held = _held(path, ev_id)
            if held and all(held.get(key) == record.get(key) for key in SAME_RUN):
                if held.get("status") != "retracted":
                    return path, ev_id, passed
                if held.get("measurement") == dict(measurement):
                    return ev_id
                passed = True
        elif ev_id not in known:
            return path, ev_id, passed
        number += 1


def _fact(root: Path, model: Model, probe: Probe) -> tuple[Path, YAML, Any, Any] | None:
    """The file of the entity that holds the fact the probe tests, read with its layout, and
    the node of the fact in it: the entity, one of its relationships or one of its fields."""
    entity_id, _, rest = probe.fact.partition(".")
    path = next(
        (
            root / f.path
            for f in model.files
            if f.kind == "entity" and f.document.data.get("id") == entity_id
        ),
        None,
    )
    if path is None:
        return None
    yaml = yaml_rt()
    doc = yaml.load(path.read_text(encoding="utf-8"))
    target: Any = doc
    if rest and probe.probe_kind in ("join_match", "fan_out", "rollup"):
        target = next((r for r in doc.get("relationships", []) if r.get("key") == rest), None)
    elif rest:
        target = next(
            (f for f in doc.get("fields", []) if (f.get("path") or f.get("name")) == rest), None
        )
    if target is None:
        return None
    return path, yaml, doc, target


def _cite(root: Path, model: Model, probe: Probe, ev_id: str, written: list[Path]) -> None:
    """Add the evidence ID to the fact the probe tests, keeping the file's layout."""
    found = _fact(root, model, probe)
    if found is None:
        return
    path, yaml, doc, target = found
    refs = target.setdefault("evidence", [])
    if ev_id not in refs:
        refs.append(ev_id)
        _write(path, _dump(doc, yaml), written)


def _uncite(root: Path, model: Model, probe: Probe, ev_id: str, written: list[Path]) -> bool | None:
    """Take the evidence ID out of the fact the probe tests, keeping the file's layout: the
    record written under that ID does not confirm the fact (issue #74). Only this ID and only
    in that fact; a finding or another fact that cites the record keeps its citation. None
    when the fact does not cite it; else whether the fact still cites other evidence."""
    found = _fact(root, model, probe)
    if found is None:
        return None
    path, yaml, doc, target = found
    refs = target.get("evidence")
    if not isinstance(refs, list) or ev_id not in refs:
        return None
    while ev_id in refs:
        refs.remove(ev_id)
    _write(path, _dump(doc, yaml), written)
    return bool(refs)


def _finding(
    root: Path,
    model: Model,
    probe: Probe,
    ev_id: str,
    day: str,
    measurement: dict[str, Any],
    written: list[Path],
) -> None:
    for existing in model.findings.values():
        if (
            existing.extensions
            and existing.extensions.get("probe") == probe.id
            and existing.status == "open"
        ):
            return
    numbers = [int(f.id[2:]) for f in model.findings.values()]
    number = max(numbers, default=0) + 1
    expected = {k: v.model_dump(exclude_none=True) for k, v in (probe.expected or {}).items()}
    # `about` holds an entity or a relationship (schema); a field goes to extensions.fact
    about, extensions = probe.fact, {"probe": probe.id}
    if "." in probe.fact and probe.fact not in model.relationships:
        about = probe.fact.partition(".")[0]
        extensions["fact"] = probe.fact
    doc = {
        "kind": "finding",
        "id": f"F-{number:04d}",
        "title": f"Probe {probe.id} out of range",
        "status": "open",
        "opened_on": day,
        "about": [about],
        "description": f"Measured {measurement}; expected {expected}. Evidence {ev_id}.",
        "extensions": extensions,
    }
    _write(root / "registers" / "findings" / f"F-{number:04d}.yaml", _dump(doc), written)


def _no_longer_cited(
    root: Path, model: Model, probe: Probe, ev_id: str, out: "IntakeResult"
) -> None:
    """A record that read no row or is out of range confirms nothing, so the fact its probe
    tests does not cite it. An earlier result of the same run, written under the same ID, may
    have been cited: the citation goes with it."""
    cited = _uncite(root, model, probe, ev_id, out.written)
    if cited is None:
        return
    out.uncited.append(f"{probe.fact}: {ev_id}")
    if not cited:
        out.without_evidence.append(probe.fact)


def intake(root: Path, results: Path) -> IntakeResult:
    header, rows = read_results(results)
    model = inspect_model(root).model
    probes = model.probes
    out = IntakeResult()
    day = header["ran_on"]
    # D-014: only representative data confirms a fact, unless the model says its platform is
    # itself synthetic (an example or test model).
    treat = bool(model.config and model.config.treat_synthetic_as_representative)
    confirms = header["data_quality"] == "representative" or treat
    # D-033: the probes that have a result, not retracted, that names a fingerprint
    named = {
        r.probe
        for r in model.evidence.values()
        if r.probe and r.probe_fingerprint is not None and r.status != "retracted"
    }
    # D-039: the records on data the model counts, by probe, as the model held them before
    on_counted: dict[str, list[str]] = {}
    on_other: list[tuple[str, str]] = []
    for known in probes.values():
        mine = [r for r in model.evidence.values() if r.probe == known.id]
        on_counted[known.id] = [
            r.id for r in results_of(known, mine, treat) if on_counted_data(r, treat)
        ]
    rows_by_entity = _rows_by_entity(probes, rows)
    for row in rows:
        probe = probes.get(str(row.get("probe")))
        if probe is None:
            out.rejected.append(f"unknown probe {row.get('probe')!r}")
            continue
        if "error" in row:
            out.failed.append(probe.id)
            continue
        made_by = row.get("probe_fingerprint")
        current = fingerprint(probe)
        if made_by is not None and made_by != current:
            # D-033: the result of another query says nothing about this probe
            out.rejected.append(
                f"{probe.id}: the probe changed since this result was made; render or run "
                "the probe again"
            )
            continue
        broken = unusable_keys(row.get("measurement"))
        if broken:
            out.rejected.append(
                f"{probe.id}: not a finite non-negative number under {', '.join(broken)}"
            )
            continue
        no_count = row_count_not_a_number(probe.probe_kind, row.get("measurement"))
        if no_count:
            out.rejected.append(
                f"{probe.id}: the row count under {no_count} is not a number, so the result "
                "does not say whether the probe read a row"
            )
            continue
        measurement = clean_measurement(row.get("measurement"))
        if measurement is None:
            out.rejected.append(f"{probe.id}: no usable measurement")
            continue
        contradicts = contradiction(
            probe.probe_kind, measurement, rows_by_entity.get(probe.entity or "")
        )
        if contradicts:
            out.rejected.append(
                f"{probe.id}: the counts contradict each other ({contradicts}), so the result "
                "counts nothing"
            )
            continue
        if made_by is None and probe.id in named:
            out.rejected.append(
                f"{probe.id}: the result names no probe fingerprint and the model holds one "
                "that does; render or run the probe again with this version"
            )
            continue
        measurement = derived(probe.probe_kind, measurement)
        of_the_run = {
            "source": header["source"],
            "pin": header["pin"],
            "environment": header["environment"],
            "data_quality": header["data_quality"],
            "probe_fingerprint": current if made_by is not None else None,
        }
        placed = _place(root, model.evidence, of_the_run, probe.id, day, measurement)
        if isinstance(placed, str):
            out.rejected.append(
                f"{probe.id}: the result holds the counts of the retracted record {placed} of "
                "the same run; the record is kept as it is"
            )
            continue
        path, ev_id, beside_retracted = placed
        if beside_retracted:
            out.beside_retracted.append(f"{probe.id}: {path.relative_to(root).as_posix()}")
        elif ev_id != evidence_id(probe.id, day):
            out.second.append(f"{probe.id}: {path.relative_to(root).as_posix()}")
        # D-032: a check over no row could not have failed, so it confirms nothing
        empty = rows_read(probe.probe_kind, measurement) == 0
        record: dict[str, Any] = {
            "id": ev_id,
            "source": header["source"],
            "pin": header["pin"],
            "measurement": measurement,
            "status": "confirmed" if confirms and not empty else "inferred",
            "read_on": day,
            "probe": probe.id,
            **({"probe_fingerprint": current} if made_by is not None else {}),
            "environment": header["environment"],
            "data_quality": header["data_quality"],
        }
        without = rollup_without_a_value(measurement) if probe.probe_kind == "rollup" else 0
        if empty:
            record["note"] = READ_NO_ROW
        elif without:
            counted = measurement[ROWS_READ["rollup"]]
            record["note"] = not_compared_note(without, counted)
            out.not_compared.append(f"{probe.id}: {_whole(without)} of {_whole(counted)} parents")
        if made_by is None:
            out.no_fingerprint.append(probe.id)
        if not confirms and any(other != ev_id for other in on_counted[probe.id]):
            on_other.append((probe.id, ev_id))
        doc = {"kind": "evidence", "records": [record]}
        _write(path, _dump(doc, wide=True), out.written)
        if empty:
            out.read_no_row.append(probe.id)
            _no_longer_cited(root, inspect_model(root).model, probe, ev_id, out)
            continue
        verdict = in_range(probe, measurement)
        model = inspect_model(root).model
        if verdict is False:
            out.out_of_range.append(probe.id)
            _no_longer_cited(root, model, probe, ev_id, out)
            _finding(root, model, probe, ev_id, day, measurement, out.written)
        else:
            out.confirmed.append(probe.id)
            _cite(root, model, probe, ev_id, out.written)
    # D-039: whether a record on data the model counts still stands beside each such result
    after = inspect_model(root).model if on_other else model
    for probe_id, ev_id in on_other:
        mine = [r for r in after.evidence.values() if r.probe == probe_id]
        stands = [
            r
            for r in results_of(after.probes[probe_id], mine, treat)
            if r.id != ev_id and on_counted_data(r, treat)
        ]
        if stands:
            out.beside.append(probe_id)
    return out
