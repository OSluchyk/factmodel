- **The trace reads a current-row rule that names its own table by all four parts.** SQL Server writes a table of a linked server with four parts. Where the `physical_name` of an entity is `srv.lake.dwh.dim_person` and its rule is `srv.lake.dwh.dim_person.valid_to IS NULL`, the trace took the field for a path in a column `srv`. So no reference was seen to apply the rule, also not one with `WHERE valid_to IS NULL`, which was reported as unverified. Now the rule is read as `valid_to IS NULL`, as it is with a name of two or three parts. This is for an entity that the layer lists once with no role and reads by its rule (D-075).

  A rule is read as before where it holds a subquery, a path written with points below a field, or a field under any other name of the table, where another entity has a table with the same last part, and where a field of the model, or the column of a nested one, is named like one of the four parts.

  Not changed: a field that a reference itself writes with all four parts is still given to no table, so such a reference is not seen to apply the rule. Write the field there with no name of the table, or with at most three parts. The rule of a role that is written with four parts stays unverified too.

  What changes for a model that exists: such a rule now gives each reference the result of the bare rule. One that applies it, and writes its fields in a way the trace reads, is no longer reported. One that was unverified can become an `error`, because the trace took a name that is also a part of the table for a field of the rule:

  - it leaves the rule out, and has a condition on, a join by, or a `LIMIT` in the order of something with such a name, as in `person.srv > 1`;
  - it applies the rule in a field with all four parts, and the name or the alias of a table in it is also the part before the last, as in `srv.lake.person.person.valid_to IS NULL`. Write the field shorter here.

  A `reviewed` layer whose accepted run counts such an item as passed then fails `fact check` with `missing_current_rule`. Write the rule into the reference, with its fields as said above, or answer the item with a finding, then run and accept again. No schema change.
