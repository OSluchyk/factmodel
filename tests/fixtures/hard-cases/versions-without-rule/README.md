# versions-without-rule

Two entities of a layer state `keys.versions`, and neither statement fits its current-row rule: `employment` holds a copy of every thing for each load (`per_snapshot`, the thing named by `version_of`) and has no rule, and `areas` holds one row per thing (`none`) and has a rule. `fact status` lists both under the layer. The gate does not fail on either.

Plan case: -. Gate: pass.
