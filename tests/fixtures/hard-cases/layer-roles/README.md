# layer-roles

`areas` keeps a row for each change of an area. The layer reads it in three roles: `area_in_year`, the version that held in the year of a row of `employment`, which the join picks; `current_area`, the open version, by the current-row rule; and `area_version`, every version. Each join names the role it reaches, each field the role it is read from, and each reference the role of a table by its alias. No join reaches `area_version`: a measure counts its rows.

Plan case: - (D-053, D-063). Gate: pass.
