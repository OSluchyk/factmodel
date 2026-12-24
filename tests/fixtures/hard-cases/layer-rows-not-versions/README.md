# layer-rows-not-versions

`industries` holds one row per industry: it has no current-row rule and does not state `keys.versions`. The layer says `rows: all_versions` on it, which promises rows that no key of the entity file speaks of. The `layers` stage fails.

Plan case: - (D-063). Gate: fails `layers`.
