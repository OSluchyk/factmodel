# layer-picked-rows-not-by-each-read

The layer of `layer-rows-picked-by-join`, with two corpus items that read `areas` without the condition by years. `by-title-of-the-code` joins `areas` by its code alone, so a row of employment counts once for each version of its area. `per-area` holds the join as the layer declares it, and divides by a count of `areas` read alone, which counts versions. The accepted run, made before the check, counts both as passed. The `layers` stage fails, and `fact status` names both items.

Plan case: - (D-068). Gate: fails `layers`.
