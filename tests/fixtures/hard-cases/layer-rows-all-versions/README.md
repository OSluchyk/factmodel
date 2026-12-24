# layer-rows-all-versions

`areas` keeps a row for each change of an area and has the current-row rule `valid_to IS NULL`. The layer asks about the changes themselves: how many rows the table holds, and how many areas it has ever held. Both need the closed rows, so the layer says `rows: all_versions` and lists no rule (D-063). The grain of each measure names a version, by the key `area_code, valid_from`. `fact status` names the entity as one of which every version is read.

Plan case: - (D-063). Gate: pass.
