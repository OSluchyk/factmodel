# layer-rows-not-picked

The same table of versions, joined by the area code alone: the relationship is `many_to_many`, since a row finds every version of its area. The layer says that this join picks the rows (`rows: picked_by_join`) and lists no current-row rule, so a sum by title would count each row once per version. The `layers` stage fails.

Plan case: - (D-053). Gate: fails `layers`.
