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
not finite, or a negative number, is rejected like one with no number at all, and so is one
that holds a count of its probe as a null, a text or a boolean, or that leaves out a count its
bounds read though the query of the probe returns it. A rejected line writes nothing, so the
record of an earlier result stays. Running intake twice on the same file changes nothing.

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

A header value that the evidence schema refuses stops intake before it writes: each record
would hold it.
"""

import hashlib
import io
import json
import math
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.nodes import ScalarNode
from ruamel.yaml.representer import SafeRepresenter
from sqlglot.errors import SqlglotError

from factmodel import vocabulary
from factmodel.io.yaml_strict import loads
from factmodel.model.loader import Model, inspect_model, whole_model
from factmodel.model.types import EvidenceRecord, Probe
from factmodel.probes import fingerprint, metrics, on_counted_data, results_of
from factmodel.probes.build import (
    METRICS,
    ROLLUP_COMPARED,
    ROWS_READ,
    join_contradiction,
    null_rate_contradiction,
    rollup_without_a_value,
    rows_read,
)
from factmodel.schemas.build import pattern

HEADER_KEYS = ("source", "pin", "environment", "data_quality", "ran_on")
# the shared definition whose form a header value has; ``data_quality`` is a vocabulary block
HEADER_FORMS = {"source": "slug", "pin": "pin", "environment": "slug", "ran_on": "date"}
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


def _whole_number(text: str) -> float | int:
    """A whole number of a results file, exact. Python does not read one of more than 4,300
    digits; such a number, of either sign, is an infinity here, as ``1e400`` is, so that only its
    own line is rejected (issue #162)."""
    try:
        return int(text)
    except ValueError:
        return math.inf


def refused(key: str, value: Any) -> str | None:
    """Why the evidence schema refuses the value under a header key, or None when it takes it.
    Each value is a text there: the number 123 is refused, the text "123" is a slug."""
    if not isinstance(value, str):
        return f"{json.dumps(value)} is not a text"
    if key == "data_quality":
        allowed = vocabulary.load()["data_quality"]
        return None if value in allowed else f"{value!r} is not one of {', '.join(allowed)}"
    form = pattern(HEADER_FORMS[key])
    # fullmatch: `$` alone would let a line break through at the end
    if not re.fullmatch(form, value):
        return f"{value!r} does not match {form}"
    # half of a character pair, as in a file name that is not UTF-8: no reader takes it as text
    return f"{value!r} is not Unicode text" if re.search("[\ud800-\udfff]", value) else None


def read_results(path: Path) -> tuple[dict[str, str], list[dict[str, Any]]]:
    # read_text turns CR LF and CR into a line feed. str.splitlines would also end a line at
    # U+0085, U+2028 and others, which JSON takes inside a text or nowhere
    lines = [line for line in path.read_text(encoding="utf-8").split("\n") if line.strip()]
    try:
        rows = [json.loads(line, parse_int=_whole_number) for line in lines]
    except json.JSONDecodeError as error:
        raise IntakeError(f"{path}: line {error.lineno} is not JSON") from error
    if not rows or not all(isinstance(r, dict) for r in rows):
        raise IntakeError(f"{path}: expected JSON objects, one per line")
    header = rows[0]
    missing = [k for k in HEADER_KEYS if header.get(k) in (None, "")]
    if missing:
        raise IntakeError(f"{path}: the header line lacks {missing}")
    too_large = [k for k in HEADER_KEYS if header[k] == math.inf]
    if too_large:
        raise IntakeError(f"{path}: the header line holds a number too large under {too_large}")
    values = {k: header[k] for k in HEADER_KEYS}
    wrong = [f"{k} {why}" for k, v in values.items() if (why := refused(k, v))]
    if wrong:
        raise IntakeError(
            f"{path}: the header line holds what an evidence record cannot: {'; '.join(wrong)}"
        )
    return values, rows[1:]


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


# No table has this many rows. The largest float is a little above it (1.8e308), so the counts
# of a result can be added and divided without leaving the range of a float (issue #162).
LARGEST = 1e300


def unusable_keys(raw: Any) -> list[str]:
    """Keys whose value is a number that is not finite, negative, or above ``LARGEST``. Every
    probe counts rows, so such a value is a broken measurement, never a result (NaN would pass
    every bound). Python compares a whole number of any size with a float exactly."""
    if not isinstance(raw, dict):
        return []
    return sorted(
        str(key)
        for key, value in raw.items()
        if isinstance(value, int | float)
        and not isinstance(value, bool)
        and not 0 <= value <= LARGEST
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


# the rate intake computes for a kind, then the rows and the count it computes it from
RATES = {
    "join_match": ("match_rate", "source_rows", "orphans_left"),
    "null_rate": ("null_rate", "row_count", "non_null"),
}


def _rows_counted(kind: str, measurement: Mapping[str, float | int]) -> float | int | None:
    """The rows the line counts: the rows the probe read (D-032), or the ``row_count`` of a
    ``row_count`` probe, which has no such key."""
    return rows_read(kind, measurement) if kind in ROWS_READ else measurement.get("row_count")


def counts_not_a_number(probe: Probe, raw: Any, measurement: dict[str, float | int]) -> list[str]:
    """The counts of the probe that the line holds with a value that is not a number: a null, a
    string, a boolean (issues #160, #221). ``measurement`` is the line without them, and as a
    result it would replace a good record with one that lacks a count. The counts of a probe
    are the keys its kind returns (``METRICS``) and the metrics its bounds read, but not a rate
    that intake computes; another key is dropped, and a key the line leaves out is not named.

    SQL gives a null for a sum over no row, so a null beside a row count of 0 is the result of
    a probe that read no row (D-032) and is not named. ``fact probe run`` leaves such a null
    out of the line, and both forms are taken in alike."""
    if not isinstance(raw, dict):
        return []
    kind = probe.probe_kind
    kept = derived(kind, measurement)
    rows = _rows_counted(kind, measurement)
    return [
        key
        for key in dict.fromkeys((*METRICS[kind], *(probe.expected or {})))
        if key in raw and key not in kept and not (rows == 0 and raw[key] is None)
    ]


def _returned(probe: Probe) -> frozenset[str] | None:
    """The keys the query of the probe returns; None when its SQL does not name them."""
    try:
        names = frozenset(metrics(probe))
    except (SqlglotError, ValueError):
        return None
    return None if "*" in names else names


def missing_count(probe: Probe, measurement: dict[str, float | int]) -> str | None:
    """A count that the line leaves out though the query of the probe returns it: a part of the
    result is lost. Two are asked for: a metric that a bound of the probe reads, for without it
    the line says neither in range nor out of range (issue #225), and the counts intake computes
    a rate from, when the line counts rows or a bound reads the rate. A rate that the line holds
    itself does not stand for them.

    A probe written by hand whose query does not return the count is not named. Nor is a line
    with a row count of 0: the probe read no row (D-032), and ``fact probe run`` leaves out the
    null that a sum over no row gives."""
    kind = probe.probe_kind
    if _rows_counted(kind, measurement) == 0:
        return None
    held = derived(kind, measurement)
    asked = [metric for metric in probe.expected or {} if metric not in held]
    if kind in RATES:
        rate, rows, count = RATES[kind]
        if rate in (probe.expected or {}) or rows in measurement:
            asked += [rows, count]
    lost = [key for key in asked if key not in held]
    returned = (_returned(probe) or ()) if lost else ()
    return next((key for key in lost if key in returned), None)


def contradiction(
    kind: str, measurement: Mapping[str, float | int], rows_of_source: float | int | None
) -> str | None:
    """Why the counts of a ``join_match`` (D-049) or a ``null_rate`` result (D-070) contradict
    each other, or None. ``rows_of_source`` is the ``row_count`` of the source entity that
    intake takes in from the same results file, when it holds one; only a join is compared
    with it."""
    if kind == "join_match":
        return join_contradiction(measurement, rows_of_source)
    return null_rate_contradiction(measurement) if kind == "null_rate" else None


def derived(kind: str, measurement: dict[str, float | int]) -> dict[str, float | int]:
    """Rates computed from counts, so probes never divide in SQL. A rate whose counts the
    measurement does not hold is not computed."""
    out = dict(measurement)
    if (
        kind == "join_match"
        and measurement.get("source_rows")
        and measurement.get("orphans_left") is not None
    ):
        out["match_rate"] = round(1 - measurement["orphans_left"] / measurement["source_rows"], 6)
    if (
        kind == "null_rate"
        and measurement.get("row_count")
        and measurement.get("non_null") is not None
    ):
        rows = measurement["row_count"]
        out["null_rate"] = round((rows - measurement["non_null"]) / rows, 6)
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


class _Representer(SafeRepresenter):
    """Writes a text that holds U+0085 (next line) in double quotes, as ``\\N``. In
    single quotes ruamel.yaml writes it raw, and YAML reads that as a line break and folds it to
    a space (issue #300)."""


def _text(representer: SafeRepresenter, value: str) -> ScalarNode:
    style = '"' if "\x85" in value else None
    node: ScalarNode = representer.represent_scalar("tag:yaml.org,2002:str", value, style=style)
    return node


_Representer.add_representer(str, _text)


def _dump(doc: Any, yaml: YAML | None = None, wide: bool = False) -> str:
    """``wide`` keeps each text on one line, at any length: a probe fingerprint is one word, and
    where ruamel.yaml breaks a line after an escape in double quotes, the text can read back with
    a space more (issue #319)."""
    if yaml is None:
        yaml = YAML(typ="safe", pure=True)
        yaml.Representer = _Representer
        yaml.default_flow_style = False
        if wide:
            yaml.width = sys.maxsize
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


def _same_counts(probe: Probe, held: Any, counts: Mapping[str, float | int]) -> bool:
    """Whether the measurement of a record of the same run holds the counts of a result
    (issue #173). The rate intake computes from the counts is not compared: a result may hold
    one too, and an older record may hold none. Nor is a key that the query of the probe does
    not return and no bound reads (the time a runner took): it is no count of the probe."""
    if not isinstance(held, dict):
        return False
    rate, *of = RATES.get(probe.probe_kind, ("",))
    returned = _returned(probe)
    counted = None if returned is None else returned | (probe.expected or {}).keys()
    for key in held.keys() | counts.keys():
        if key == rate and all(count in counts for count in of):
            continue
        if counted is not None and key not in counted:
            continue
        if held.get(key) != counts.get(key):
            return False
    return True


def _place(
    root: Path,
    known: Mapping[str, EvidenceRecord],
    record: dict[str, Any],
    probe: Probe,
    day: str,
    counts: Mapping[str, float | int],
) -> tuple[Path, str, bool] | str:
    """Where the record of a result goes (D-045): the first file of the probe and day that
    does not exist, or that holds one record, of the same run. A file that holds the record of
    another run, more than one record, or no record that reads is passed by, and so is an ID
    that a record in another file holds.

    A retracted record is never written over (issue #166): a person said its result is wrong.
    A result of the same run with the counts of that record (``_same_counts``) is that result
    again, and the ID of the record is returned in place of a path. A result of the same run
    with other counts goes to the next file; the third value says that it passed a retracted
    record of its run."""
    folder = root / "evidence" / "probes"
    number = 1
    passed = False
    while True:
        ev_id = evidence_id(probe.id, day, number)
        of_the_day = "" if number == 1 else f"_{number}"
        path = folder / f"{probe.id}@{day}{of_the_day}.yaml"
        if path.exists() or path.is_symlink():
            held = _held(path, ev_id)
            if held and all(held.get(key) == record.get(key) for key in SAME_RUN):
                if held.get("status") != "retracted":
                    return path, ev_id, passed
                if _same_counts(probe, held.get("measurement"), counts):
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


def _usable(probe: Probe, row: Mapping[str, Any], named: set[str]) -> dict[str, float | int] | str:
    """The measurement of a result line of the probe as it is now, or why the line is rejected
    before its counts are compared with anything."""
    broken = unusable_keys(row.get("measurement"))
    if broken:
        return f"not a finite non-negative number under {', '.join(broken)}"
    no_count = row_count_not_a_number(probe.probe_kind, row.get("measurement"))
    if no_count:
        return (
            f"the row count under {no_count} is not a number, so the result does not say "
            "whether the probe read a row"
        )
    measurement = clean_measurement(row.get("measurement"))
    if measurement is None:
        return "no usable measurement"
    no_number = counts_not_a_number(probe, row.get("measurement"), measurement)
    if no_number:
        return f"not a number under {', '.join(no_number)}, so a count of the probe is lost"
    missing = missing_count(probe, measurement)
    if missing:
        return f"the result holds no {missing}, which the query of the probe returns"
    if row.get("probe_fingerprint") is None and probe.id in named:
        return (
            "the result names no probe fingerprint and the model holds one that does; render "
            "or run the probe again with this version"
        )
    return measurement


def _run(header: Mapping[str, Any], probe: Probe, row: Mapping[str, Any]) -> dict[str, Any]:
    """What makes a result the result of one run (``SAME_RUN``)."""
    made_by = row.get("probe_fingerprint")
    return {
        "source": header["source"],
        "pin": header["pin"],
        "environment": header["environment"],
        "data_quality": header["data_quality"],
        "probe_fingerprint": fingerprint(probe) if made_by is not None else None,
    }


def _rows_by_entity(
    root: Path,
    model: Model,
    header: Mapping[str, Any],
    rows: list[dict[str, Any]],
    named: set[str],
) -> dict[str, float | int]:
    """The ``row_count`` each entity has in this results file. Only a line that intake takes
    in is read (issue #173): a line it rejects says nothing, so it bounds nothing."""
    found: dict[str, float | int] = {}
    for row in rows:
        probe = model.probes.get(str(row.get("probe")))
        if probe is None or probe.probe_kind != "row_count" or "error" in row:
            continue
        if row.get("probe_fingerprint") not in (None, fingerprint(probe)):
            continue
        usable = _usable(probe, row, named)
        if isinstance(usable, str) or "row_count" not in usable:
            continue
        day = header["ran_on"]
        placed = _place(root, model.evidence, _run(header, probe, row), probe, day, usable)
        if not isinstance(placed, str):
            found[probe.entity or probe.fact] = usable["row_count"]
    return found


def intake(root: Path, results: Path) -> IntakeResult:
    # decided once, before anything is written: a line may leave a fact without evidence, and the
    # lines after it are taken in all the same (D-073)
    model = whole_model(root, without_evidence=True).model
    header, rows = read_results(results)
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
    rows_by_entity = _rows_by_entity(root, model, header, rows, named)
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
        usable = _usable(probe, row, named)
        if isinstance(usable, str):
            out.rejected.append(f"{probe.id}: {usable}")
            continue
        counts = usable
        contradicts = contradiction(
            probe.probe_kind, counts, rows_by_entity.get(probe.entity or "")
        )
        if contradicts:
            out.rejected.append(
                f"{probe.id}: the counts contradict each other ({contradicts}), so the result "
                "counts nothing"
            )
            continue
        measurement = derived(probe.probe_kind, counts)
        of_the_run = _run(header, probe, row)
        placed = _place(root, model.evidence, of_the_run, probe, day, counts)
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
