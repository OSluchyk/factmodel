"""Probes of an example that no evidence names yet.

Since a ``null_rate`` is generated for every field a layer reads, an example holds probes that
were never run on its data: its committed results and evidence stay as they were. These helpers
keep the committed results compared in full and hold the rest to that one kind.
"""

from typing import Any

from factmodel.model import uses
from factmodel.model.loader import Model


def not_run(model: Model) -> set[str]:
    named = {r.probe for r in model.evidence.values() if r.probe}
    return {pid for pid in model.probes if pid not in named}


def layer_fields(model: Model) -> set[str]:
    return {ref for layer in model.layers.values() for ref in uses.fields(layer, model.entities)}


def committed_part(got: dict[str, Any], model: Model) -> dict[str, Any]:
    """The results of the probes some evidence names; every other probe ran too, and each is
    the ``null_rate`` of a field a layer reads."""
    unrun = not_run(model)
    assert unrun <= set(got)
    fields = layer_fields(model)
    for pid in unrun:
        probe = model.probes[pid]
        assert probe.probe_kind == "null_rate" and probe.fact in fields, pid
    return {k: v for k, v in got.items() if k not in unrun}
