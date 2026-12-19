"""Accept the drafts: copy them to physical/entities/, with what was written by hand kept.

    python3 accept.py <drafts> <entities> <kept>

``<kept>`` holds the accepted entities as they were before the run. A placeholder of a draft
(``extensions.draft.placeholders``) that the kept file no longer lists was written by hand: its
text goes into the accepted file, with the evidence records the kept file adds and the places
that cite them. Everything else is the draft's.
"""

import shutil
import sys
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML


def _yaml() -> YAML:
    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    yaml.width = 4096  # keep the line breaks of the file
    return yaml


def _item(doc: Any, path: str) -> tuple[Any, str]:
    """The map that holds the text at ``fields.<name>.meaning``, ``relationships.<key>.meaning``
    or a key of the entity itself, and the key; the map is None when the file has none."""
    group, _, rest = path.partition(".")
    if not rest:
        return doc, path
    name, _, key = rest.rpartition(".")
    called = "key" if group == "relationships" else "name"
    found = (i for i in doc.get(group, []) if name in (i.get("path"), i.get(called)))
    return next(found, None), key


def accept(draft: Any, kept: Any) -> bool:
    """Put the hand-written text of ``kept`` into ``draft``; return whether there was any."""
    open_here = draft["extensions"]["draft"]["placeholders"]
    still_open = ((kept.get("extensions") or {}).get("draft") or {}).get("placeholders") or []
    held = {record["id"] for record in draft["records"]}
    added = [record for record in kept.get("records") or [] if record["id"] not in held]
    ids = {record["id"] for record in added}
    cited = set()
    written = False
    for path in [path for path in open_here if path not in still_open]:
        source, key = _item(kept, path)
        target, _ = _item(draft, path)
        if source is None or key not in source:
            continue  # new in the draft: the placeholder stays
        written = True
        target[key] = source[key]
        for ref in source.get("evidence") or []:
            if ref in ids and ref not in target.setdefault("evidence", []):
                target["evidence"].append(ref)
                cited.add(ref)
        open_here.remove(path)
    draft["records"].extend(record for record in added if record["id"] in cited)
    return written


def main(drafts: Path, entities: Path, kept: Path) -> None:
    for path in sorted(drafts.glob("*.yaml")):
        target, before = entities / path.name, kept / path.name
        shutil.copyfile(path, target)
        if not before.is_file():
            continue
        draft = _yaml().load(path.read_text(encoding="utf-8"))
        if accept(draft, _yaml().load(before.read_text(encoding="utf-8"))):
            with target.open("w", encoding="utf-8") as out:
                _yaml().dump(draft, out)
            print(f"{path.name}: text written by hand kept")


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:4]))
