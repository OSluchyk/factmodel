"""What an equivalence run proved (D-027): four SHA-256 hashes of the files it read.

``layer`` is the parsed layer file without ``status`` and ``untested`` (both change after a
run by design, D-021 and D-023). ``physical`` is each layer entity's ``physical_name`` and the
rows of the layer's join table, computed from the model. ``consumer`` is the parsed
``consumer.yaml`` and every file in the interface's folder and below. ``corpus`` is what decides
each item's outcome; ``note`` and ``tags`` do not.

Each hash is taken over canonical JSON (sorted keys, UTF-8), so a YAML comment, key order or
layout changes nothing, and text files are read with LF line ends. The function reads files
under the model root only, never an engine. Only hashes are kept: ``accepted.json`` is exported
in a release, and a hash of one short request could confirm a guessed value.

The fingerprint carries ``scheme``: a change to what a part covers raises it, and a fingerprint
of another scheme is read as no fingerprint, never as a change. A run also lists the consumer's
files with their hashes, so a message can name the file that changed; the verdict reads the four
hashes only. A corpus kept outside the repository is named by its ``pin`` in ``consumer.yaml``,
which the ``consumer`` part covers; its ``corpus`` hash is recorded by a run and never compared,
and the gate does not open the corpus.
"""

import contextlib
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from factmodel.core.derived import LAYER_JOIN_COLUMNS, layer_join_rows
from factmodel.equivalence.corpus import read_corpus
from factmodel.model.loader import Model
from factmodel.model.types import Consumer, Layer

SCHEME = 1
PARTS = ("layer", "physical", "consumer", "corpus")
SKIPPED_DIRS = ("__pycache__",)
# keys of a layer that are edited after a run by design (D-021, D-023)
EDITED_AFTER_RUN = ("status", "untested")


def _hash(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _file_hash(path: Path) -> str:
    data = path.read_bytes()
    with contextlib.suppress(UnicodeDecodeError):  # binary: hashed as it is
        data = data.decode("utf-8").replace("\r\n", "\n").encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _data(model: Model, obj: object) -> Any:
    return next((f.document.data for f in model.files if f.obj is obj), None)


def _path(model: Model, obj: object) -> str | None:
    return next((f.path for f in model.files if f.obj is obj), None)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _consumer_files(root: Path, consumer: Consumer | None) -> dict[str, str]:
    """Relative POSIX path to content hash: the interface file and every other file in its
    folder and below, without dot files and ``__pycache__``; the interface file alone when
    its folder is the model root. Nothing outside the model root is read."""
    if consumer is None or consumer.interface is None:
        return {}
    interface = root / consumer.interface.partition(":")[0]
    if not _inside(interface, root):
        return {}
    folder = interface.parent
    if folder.resolve() == root.resolve():
        candidates = [interface]
    else:
        candidates = []
        for here, dirs, files in os.walk(folder):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIPPED_DIRS)
            candidates += [Path(here) / name for name in files if not name.startswith(".")]
    out = {}
    for path in candidates:
        if path.is_file() and _inside(path, root):
            out[path.resolve().relative_to(root.resolve()).as_posix()] = _file_hash(path)
    return out


def consumer_files(root: Path, model: Model, layer_id: str) -> dict[str, str]:
    """The files the ``consumer`` part covers, by relative POSIX path, with their hashes."""
    return _consumer_files(root, model.consumers.get(model.layers[layer_id].consumer))


def _consumer_hash(data: Any, files: dict[str, str]) -> str:
    return _hash({"consumer": data, "files": files})


def pinned(model: Model, layer: Layer) -> bool:
    """Whether the consumer's corpus is kept outside the repository, named by a pin."""
    consumer = model.consumers.get(layer.consumer)
    return consumer is not None and consumer.corpus is not None and consumer.corpus.pin is not None


def names_corpus(model: Model, layer: Layer) -> bool:
    consumer = model.consumers.get(layer.consumer)
    return consumer is not None and consumer.corpus is not None


def corpus_folder(root: Path, model: Model, layer: Layer) -> Path | None:
    """The corpus the consumer names, or None when it names none."""
    consumer = model.consumers.get(layer.consumer)
    path = _path(model, layer)
    if consumer is None or consumer.corpus is None or path is None:
        return None
    return root / Path(path).parent / consumer.corpus.location


def corpus_items(folder: Path | None) -> list[dict[str, Any]]:
    """What decides each item's outcome, by id. A missing folder is an empty corpus; a corpus
    that does not read raises CorpusError."""
    if folder is None or not folder.is_dir():
        return []
    return [
        {
            "id": item.id,
            "request": item.request,
            "reference": item.reference,
            "mode": item.mode,
            "known_gap": item.known_gap is not None,
            "finding": item.finding,
            # only when the item carries it: an item without the key hashes as before (D-043)
            **({"expect": item.expect} if item.expect is not None else {}),
        }
        for item in read_corpus(folder)
    ]


def fingerprint(
    root: Path, model: Model, layer_id: str, corpus: Path | None = None, read: bool = True
) -> dict[str, Any]:
    """The scheme and the four hashes of a layer as the files hold it now. ``corpus`` is the
    folder a run read; by default the one the consumer names. With ``read`` false no corpus is
    opened and its hash is None: the gate's way with a corpus named by a pin."""
    layer = model.layers[layer_id]
    data = _data(model, layer)
    layer_data = (
        {k: v for k, v in data.items() if k not in EDITED_AFTER_RUN}
        if isinstance(data, dict)
        else data
    )
    physical = {
        "entities": [
            {
                "id": e.entity,
                "physical_name": (
                    model.entities[e.entity].physical_name if e.entity in model.entities else None
                ),
            }
            for e in layer.entities
        ],
        "joins": [
            dict(zip(LAYER_JOIN_COLUMNS, row, strict=True)) for row in layer_join_rows(model, layer)
        ],
    }
    consumer = model.consumers.get(layer.consumer)
    consumer_data = _data(model, consumer) if consumer is not None else None
    folder = corpus if corpus is not None else corpus_folder(root, model, layer)
    return {
        "scheme": SCHEME,
        "layer": _hash(layer_data),
        "physical": _hash(physical),
        "consumer": _consumer_hash(consumer_data, _consumer_files(root, consumer)),
        "corpus": _hash(corpus_items(folder)) if read else None,
    }


def unusable(recorded: object) -> str | None:
    """Why a recorded fingerprint cannot be compared, or None when it can: there is none, or
    another scheme made it."""
    if not isinstance(recorded, dict):
        return "holds no fingerprint"
    if recorded.get("scheme") != SCHEME:
        made = recorded.get("scheme")
        by = f"scheme {made}" if made is not None else "a scheme without a number"
        return f"holds a fingerprint made by {by}, not scheme {SCHEME}"
    return None


def differing(
    recorded: dict[str, Any], current: dict[str, Any], skip: tuple[str, ...] = ()
) -> list[str]:
    """The parts whose hash differs, in the order of PARTS, leaving out ``skip``."""
    return [p for p in PARTS if p not in skip and recorded.get(p) != current[p]]


def skipped(model: Model, layer_id: str) -> tuple[str, ...]:
    """The parts that are not compared: the corpus, when a pin names it."""
    return ("corpus",) if pinned(model, model.layers[layer_id]) else ()


def item_ids(folder: Path | None) -> set[str]:
    return {item["id"] for item in corpus_items(folder)}


def _changed_files(
    before: dict[str, str], now: dict[str, str], also_changed: list[str]
) -> list[str]:
    changed = {p for p in set(now) & set(before) if now[p] != before[p]} | set(also_changed)
    return [
        f"{what} {', '.join(sorted(paths))}"
        for what, paths in (
            ("added", set(now) - set(before)),
            ("removed", set(before) - set(now)),
            ("changed", changed),
        )
        if paths
    ]


def named(root: Path, model: Model, layer_id: str, run: dict[str, Any], parts: list[str]) -> str:
    """The parts that differ, each with what changed when the run says enough to tell: the
    consumer's files added, removed or changed, or its ``consumer.yaml``; the corpus item ids
    added or removed."""
    layer = model.layers[layer_id]
    out = []
    for part in parts:
        details: list[str] = []
        if part == "consumer" and isinstance(run.get("consumer_files"), dict):
            before = {str(k): str(v) for k, v in run["consumer_files"].items()}
            consumer = model.consumers.get(layer.consumer)
            data = _data(model, consumer) if consumer is not None else None
            recorded = run.get("fingerprint") or {}
            path = _path(model, consumer) if consumer is not None else None
            # the hash with the recorded files tells whether consumer.yaml itself changed
            yaml = (
                [path or "consumer.yaml"]
                if _consumer_hash(data, before) != recorded.get("consumer")
                else []
            )
            details = _changed_files(before, consumer_files(root, model, layer_id), yaml)
        elif part == "corpus":
            items = run.get("items")
            before_ids = set(items) if isinstance(items, dict) else set()
            now = item_ids(corpus_folder(root, model, layer))
            details = [
                f"{what} {', '.join(sorted(ids))}"
                for what, ids in (("added", now - before_ids), ("removed", before_ids - now))
                if ids
            ]
        out.append(f"{part} ({'; '.join(details)})" if details else part)
    return ", ".join(out)
