# layer-role-conflict

The layer reads `areas` in two roles of one name: `area_in_year` is the version a join picks and also the open version. A field `area_in_year.area_title` then does not say which title it means. The `layers` stage fails, and asks nothing else of the layer.

Plan case: - (D-053). Gate: fails `layers`.
