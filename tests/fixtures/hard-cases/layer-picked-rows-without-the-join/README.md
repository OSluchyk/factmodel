# layer-picked-rows-without-the-join

The layer of `layer-rows-picked-by-join`: `areas` keeps a row for each change of an area, and the join from `employment` finds the version that held in the year of the row (`rows: picked_by_join`). The corpus item `titles` counts the titles of `areas` alone, so its reference reads every version, and the accepted run, made before the check, counts it as passed. The `layers` stage fails, and `fact status` names the item.

Plan case: - (D-062). Gate: fails `layers`.
