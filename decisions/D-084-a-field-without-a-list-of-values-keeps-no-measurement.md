# D-084 A field without a list of values keeps no measurement of its generated `value_set` probe

Date: 2026-12-31 · Status: accepted
Platform that forced it: DuckDB (`examples/qcew`)

## Context

`fact probe generate` writes a `value_set` probe only for a field with a list of `values`. When the list was taken off a field, the field kept the `value_set` records of the list as it was, and the gate passed: with the old probe file on disk the records agreed with it, and after `fact probe generate` the file was gone and nothing was compared (D-033). A field that had failed with `probe_changed` passed once its list was gone too and the probes were generated. D-076 ended this for the join probes of a relationship whose join is skipped as not an equality between its two ends, with the code `probe_gone`, and left every other record as it was.

## Decision

This adds one case to the code `probe_gone` of D-076. D-076 and D-033 stay as they are.

1. The stage `evidence` fails a citation with `probe_gone` when all of this holds:
   1. It stands in the `evidence` list of a field itself, an item of `fields` of an entity.
   2. The record is not `retracted`, and its `probe` is the ID `fact probe generate` gives the `value_set` probe of that field, from the entity and the name of the field, or its `path` when nested.
   3. The model holds no probe file of that ID, in any folder it is read from, that does not begin with the generated header. Such a probe is written by hand and D-033 holds for it.
   4. The field has no key `values`. An empty list, or the key with no value, fails the stage `schema` and is not this case.
2. Nothing else decides it: not whether a generated file is there or what it holds, not whether the record names a fingerprint, not the source or the dialect of the entity, and not another field whose probe has the same ID (`own_code` and `Own_Code` of one entity). A citation is judged by the field it is written on.
3. A citation that fails with `probe_gone` is not named with `probe_changed` too.
4. While a file of the model does not load, or repeats an ID as D-073 means it, the rule is not applied, as in D-076. A dialect that nobody knows stops the rule of D-076, which asks what the command says of a join. It does not stop this one: the field alone says that it has no list.
5. **Origin.** As in D-076, a record whose `probe` is the generated ID counts as made by the generated probe, unless item 1.3 says otherwise. One made by a probe written by hand under that ID whose file was deleted since fails too. So does one on a nested field of a dialect without nested paths, for which the command writes no probe.
6. Every other citation is judged as before: a list of values that changed, a field that keeps its list and gets no probe for another reason, records of `rollup` and `current_row_ties`, and the same record cited anywhere but in the `evidence` of its own field: by a field whose `value_set` probe has another ID, a relationship, a finding, a hazard or a layer.

## Consequences

- This changes what the stage accepts. A model with a citation as in item 1 turns red at its next check. The fix is to take the citation off, or to put the list back if it was taken off by mistake (D-033 then holds for the citation again); the record stays. A field that cites nothing else then has no key `evidence`, since the schema refuses an empty list.
- Taking the list off does not remove the old probe file. While it is there, `fact probe intake` of an in-range result that read rows can put a citation back on the field, and the gate names it. Generate the probes after the list is taken off. The command leaves the files of an entity whose source has no dialect; such a file is deleted by hand.
- A field renamed so that its probe ID changes gets no `probe_gone` for the records it cites under the old ID. D-033 still holds for them. A field without a list whose new name gives the same ID (`own_code` to `OwnCode`) still gets it.
- `fact probe generate` of 0.8.0 and of 0.9.0 writes a `value_set` probe only for a field with a list, as this version does. So a field that these releases measured and that did not lose its list since gets no `probe_gone`. Releases before 0.8.0 were not compared.

## Evidence

- `tests/probes/test_value_set_without_a_list.py`: the rule and what it leaves alone, on copies of QCEW, mostly with no generation, `--set volatile` and a full one; the forms of the ID and the dialects on a small SQLite model.
- The QCEW example of 0.8.0 and of 0.9.0, as released and after `fact migrate --stamp-probe-fingerprints`: no `probe_gone`.
