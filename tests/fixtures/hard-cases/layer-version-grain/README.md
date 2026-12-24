# layer-version-grain

The layer of `layer-rows-all-versions`, with one change: the measure that counts the rows of `areas` gives its grain as `area_code`. An area has one row for each of its changes, so the grain names an area and the measure counts versions. The `layers` stage fails.

Plan case: - (D-063). Gate: fails `layers`.
