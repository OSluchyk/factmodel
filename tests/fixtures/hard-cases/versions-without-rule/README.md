# versions-without-rule

Two entities of a layer state `keys.versions`. `employment` holds a copy of every thing for each load (`per_snapshot`, the thing named by `version_of`) and has no current-row rule: `fact status` lists it under the layer, and the gate does not fail on it. `areas` holds one row per thing (`none`) and has a rule that leaves rows out: the two fit, and `fact status` does not list it (D-042).

Plan case: -. Gate: pass.
