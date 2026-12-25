# layer-role-without-its-rule

The layer of `layer-roles`. The reference of `by-title-now` joins `current_area` by the code of the area alone, with no condition on `valid_to`, so it counts a row of employment once for each version of its area. The accepted run, made before the check, counts it as passed. The `layers` stage fails, and `fact status` names the item.

Plan case: - (D-063). Gate: fails `layers`.
