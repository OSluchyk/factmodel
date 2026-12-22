# layer-bad-non-additive

`non_additive_over` names `quarter`, which is not a field of the measure's grain, so a consumer could not hold it to one value. The `layers` stage fails (`bad_non_additive`).

Plan case: - (D-038). Gate: fails `layers`.
