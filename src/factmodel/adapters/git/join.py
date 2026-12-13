"""What the statements after a table say, joined to the objects once every file is read.

Two things join an object from another statement, in any file: a key and a description. Everything
else that changes an object after its CREATE is named, not applied. A key the snapshot holds names
only columns its object holds, and one the file switches off is ``enforced: false``.

While a file is read an object and a key carry private entries, dropped here: ``_at``, where an
object's CREATE or a key's statement begins as (path, offset), ``_place`` of a key that has a
statement of its own, as (path, line), and ``_loose`` of a primary key that lets its columns hold
a null.
"""

from collections.abc import Iterable
from typing import Any

from factmodel.adapters.base import AdapterError
from factmodel.adapters.git.words import Said

Place = tuple[str, int]  # a path and a line


class Joined:
    """The objects of a reading with what its statements say joined to them."""

    def __init__(self, objects: list[dict[str, Any]], said: list[Said], enforced: bool) -> None:
        self.objects = {o["name"]: o for o in objects}
        self.said = said
        self.enforced = enforced
        self.unread: list[Place] = []  # statements the snapshot does not hold
        self.in_part: list[str] = []  # tables that lost a key or hold one in part
        self.homeless: list[Said] = []  # keys for a table no file creates
        self._folded: dict[str, str] = {}
        for name in self.objects:
            self._folded.setdefault(name.casefold(), name)
        self._no_primary: set[str] = set()  # tables whose primary key was not held

    # --- names ---------------------------------------------------------------------------

    def _held(self, name: str | None) -> dict[str, Any] | None:
        return self.objects.get(name or "")

    def _other_case(self, name: str | None) -> str | None:
        """The object the snapshot holds only under ``name`` written in another case."""
        return None if name in self.objects else self._folded.get((name or "").casefold())

    @staticmethod
    def _columns(obj: dict[str, Any]) -> set[str]:
        return {f["name"] for f in obj["fields"]}

    @staticmethod
    def _follows(said: Said, at: tuple[str, int]) -> bool:
        """Whether a statement stands after ``at``: in another file it does, for the order of
        the files says nothing."""
        return said.path != at[0] or said.at > at[1]

    def _name_it(self, said: Said) -> None:
        self.unread.append((said.path, said.line))

    # --- the steps -----------------------------------------------------------------------

    def join(self, places: dict[str, str] | None) -> None:
        """Every step, in order. ``places`` gives ``<path>:<line>`` of each object when a
        reference without columns must find the primary key of its target; without it such a
        reference stays open (one text read alone)."""
        for said in self.said:
            if said.what == "unread":
                self._name_it(said)
            elif said.what == "comment":
                self._describe(said)
            elif said.what == "keys":
                self._add(said)
        for obj in self.objects.values():
            self._drop_misnamed(obj)
        for obj in self.objects.values():
            self._resolve(obj, places)
        for what, step in (("off", self._switch_off), ("check", self._checked)):
            for said in self.said:
                if said.what == what:
                    step(said)
        for said in self.said:
            if said.what == "drop":
                self._dropped(said)
            elif said.what == "drop_key":
                self._dropped_key(said)
        self._finish()

    def _describe(self, said: Said) -> None:
        """A description joins its table, view or column. One that misses by case only is
        named; one of something no file creates is passed over."""
        obj = self._held(said.table)
        if obj is None:
            if said.text and self._other_case(said.table) is not None:
                self._name_it(said)
            return
        for item in [obj] if said.column is None else obj["fields"]:
            if said.column is None or item["name"] == said.column:
                if said.text:
                    item["description"] = said.text
                else:  # COMMENT ON ... IS NULL removes one
                    item.pop("description", None)
                return
        if said.text and (said.column or "").casefold() in {
            c.casefold() for c in self._columns(obj)
        }:
            self._name_it(said)

    def _add(self, said: Said) -> None:
        """Keys of ALTER TABLE ... ADD and CREATE UNIQUE INDEX join their table; one the table
        holds already is not added twice, nor is the index of a key of the same name."""
        obj = self._held(said.table)
        if obj is None:
            if self._other_case(said.table) is not None:
                self._name_it(said)
            else:
                self.homeless.append(said)
            return
        held = obj.setdefault("constraints", [])
        seen = {(k["constraint_type"], tuple(k["fields"]), str(k.get("references"))) for k in held}
        named = {(k["name"], tuple(k["fields"])) for k in held}
        for key in said.keys:
            mark = (key["constraint_type"], tuple(key["fields"]), str(key.get("references")))
            if mark in seen or (said.index and (key["name"], tuple(key["fields"])) in named):
                continue
            seen.add(mark)
            key["_at"], key["_place"] = (said.path, said.at), (said.path, said.line)
            held.append(key)
        if said.partly:
            self.in_part.append(obj["name"])

    def _lose(self, obj: dict[str, Any], key: dict[str, Any]) -> None:
        """A key that is not held: its own statement is named, or its table when it was written
        in the CREATE TABLE."""
        if key["constraint_type"] == "primary_key":
            self._no_primary.add(obj["name"])
        obj["constraints"] = [k for k in obj["constraints"] if k is not key]
        place = key.get("_place")
        if place is not None:
            self.unread.append(place)
        else:
            self.in_part.append(obj["name"])

    def _drop_misnamed(self, obj: dict[str, Any]) -> None:
        columns = self._columns(obj)
        for key in list(obj.get("constraints") or []):
            if not set(key["fields"]) <= columns:
                self._lose(obj, key)

    def _resolve(self, obj: dict[str, Any], places: dict[str, str] | None) -> None:
        """The target of each foreign key: a table held in another case only, or a column the
        target does not hold, and the key is not held. ``REFERENCES t`` with no column is the
        primary key of ``t``."""
        for key in list(obj.get("constraints") or []):
            ref = key.get("references")
            if ref is None:
                continue
            target = self._held(ref["object"])
            if target is None and self._other_case(ref["object"]) is not None:
                self._lose(obj, key)
                continue
            if not ref["fields"]:
                primary = next(
                    (
                        k["fields"]
                        for k in (target or {}).get("constraints") or []
                        if k["constraint_type"] == "primary_key"
                    ),
                    None,
                )
                if primary is not None and len(primary) == len(key["fields"]):
                    ref["fields"] = list(primary)
                elif target is not None and target["name"] in {*self._no_primary, *self.in_part}:
                    self._lose(obj, key)  # the target's key was lost, and that is said
                    continue
                elif places is not None:
                    raise AdapterError(
                        f"{places[obj['name']]}: {obj['name']} ({', '.join(key['fields'])}) "
                        f"references {ref['object']} without a column, and the snapshot holds "
                        f"no primary key of {ref['object']} with as many columns; write the "
                        "column in the file"
                    )
            if target is not None and not set(ref["fields"]) <= self._columns(target):
                self._lose(obj, key)

    def _meant(self, said: Said) -> tuple[list[tuple[dict[str, Any], dict[str, Any]]], bool]:
        """The held keys a statement means, each with its object, and whether one is held only
        under a name written in another case."""
        tables: Iterable[dict[str, Any]] = self.objects.values()
        other = False
        if said.table is not None:
            obj = self._held(said.table)
            if obj is None:
                name = self._other_case(said.table)
                obj, other = (None if name is None else self.objects[name]), name is not None
            tables = [] if obj is None else [obj]
        found = []
        missed = False
        for obj in tables:
            for key in obj.get("constraints") or []:
                kind = key["constraint_type"]
                if said.foreign_only and kind != "foreign_key":
                    continue
                if said.every:
                    same = near = True
                elif said.primary:
                    same = near = kind == "primary_key"
                elif said.columns:
                    same = kind == "unique" and tuple(key["fields"]) == said.columns
                    near = kind == "unique" and [c.casefold() for c in key["fields"]] == [
                        c.casefold() for c in said.columns
                    ]
                else:
                    same = key["name"] == said.name
                    near = key["name"].casefold() == (said.name or "").casefold()
                if same and not other:
                    found.append((obj, key))
                elif near:
                    missed = True
        return found, missed and not found

    def _switch_off(self, said: Said) -> None:
        if not self.enforced:
            return
        found, missed = self._meant(said)
        if missed:
            self._name_it(said)
        for obj, key in found:
            key["enforced"] = False
            key["_loose"] = key.get("_loose") or said.loose
            if not said.cascade:
                continue
            for other in self.objects.values():  # the foreign keys that point at this key
                for child in other.get("constraints") or []:
                    ref = child.get("references")
                    if ref and ref["object"] == obj["name"] and ref["fields"] == key["fields"]:
                        child["enforced"] = False

    def _checked(self, said: Said) -> None:
        """A statement that validates a key held as not enforced is named, not applied."""
        if not self.enforced:
            return
        found, missed = self._meant(said)
        if missed or any(not key["enforced"] for _, key in found):
            self._name_it(said)

    def _dropped(self, said: Said) -> None:
        """An object that is dropped or renamed stays, and the statement is named, unless it
        stands before the object's CREATE, as a dump writes it."""
        obj = self._held(said.table)
        if obj is None:
            name = self._other_case(said.table)
            obj = None if name is None else self.objects[name]
        if obj is not None:
            if self._follows(said, obj["_at"]):
                self._name_it(said)
        elif said.name is not None:
            self._dropped_key(said, any_table=True)  # sp_rename of a key

    def _dropped_key(self, said: Said, any_table: bool = False) -> None:
        if any_table:
            said = Said("drop_key", said.at, said.line, said.path, name=said.name)
        found, missed = self._meant(said)
        if missed or any(self._follows(said, key.get("_at") or obj["_at"]) for obj, key in found):
            self._name_it(said)

    def _finish(self) -> None:
        for obj in self.objects.values():
            keys = obj.get("constraints") or []
            primary = {
                column
                for key in keys
                if key["constraint_type"] == "primary_key" and not key.get("_loose")
                for column in key["fields"]
            }
            for item in obj["fields"]:
                if item["name"] in primary:
                    item["nullable"] = False
            for key in keys:
                for private in ("_at", "_place", "_loose"):
                    key.pop(private, None)
            if keys:
                obj["constraints"] = sorted(keys, key=lambda k: (k["constraint_type"], k["name"]))
            else:
                obj.pop("constraints", None)
            obj.pop("_at", None)
        self.unread = list(dict.fromkeys(self.unread))
