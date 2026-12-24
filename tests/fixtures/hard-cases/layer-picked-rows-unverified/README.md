# layer-picked-rows-unverified

The layer of `layer-rows-picked-by-join`, with a corpus item whose reference writes the join in another form: `areas.valid_from <= employment.year` in place of `employment.year >= areas.valid_from`. The two pick the same rows, and the trace does not compare conditions, so the item keeps its outcome and is `unverified`: the gate passes with a `not checked` line, and `fact status` names the item.

Plan case: - (D-062). Gate: pass.
