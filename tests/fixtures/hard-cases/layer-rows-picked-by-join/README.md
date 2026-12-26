# layer-rows-picked-by-join

`areas` keeps a row for each change of an area and has the current-row rule `valid_to IS NULL`. The layer asks for employment by the title an area had in the year of the row: its join finds the version that held in that year, so the layer says `rows: picked_by_join` and lists no rule (D-053). Applied, the rule would drop the versions the older years need.

Plan case: - (D-053). Gate: pass.
