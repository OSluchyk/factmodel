# D-080 Equal counts say nothing about a join that is not strict

Date: 2026-12-30 · Status: accepted
Platform that forced it: SQLite, two made-up seats and one card

## Context

D-074 holds `one_to_one` against the counts of the `join_match` record, and says when equal counts prove the promise about the source side: "Equal counts prove the promise only when a `fan_out` result on the same data shows at most one target row for each source row". That rests on one thing it does not say: that `source_rows` counts every source row that finds a partner.

`source_rows` leaves out a source row without a value in a field the join compares (D-051). With `seat.holder_id = card.holder_id` such a row finds no partner, so nothing is lost. But the text of a join may give it one:

    seat.holder_id = card.holder_id AND (seat.until IS NULL OR seat.until > card.issued)

Two seats of one holder, one with `until` 50 and one with none, meet one card, issued at 10 with a fee of 10:

| | |
| --- | --- |
| `join_match` | `source_rows` 1, `orphans_left` 0, `target_rows` 1, `orphans_right` 0: 1 and 1 matched |
| `fan_out` | `max_fan_out` 1, `repeated_rows` 0 |
| Seats that meet the card | 2 |
| Fee over the join | 20, where 10 was billed |
| Gate | pass, with no line about the join |

By the sentence above these counts are a proof, and the promise is broken. A default for a missing value (`COALESCE(seat.holder_id, 0) = card.holder_id`), a null-safe equality and an equality inside `OR` give a partner to such a row too, and the gate said nothing about them.

Three ways were open: correct the texts alone; also say where the comparison is not made; or count the rows that are left out in the probe.

## Decision

1. **The sentence of D-074 holds for a strict join only.** Equal counts with a `fan_out` result of at most one target row for each source row prove `one_to_one` only when the join is strict. For any other join they prove nothing. One limit stays for a strict join: `fan_out` groups rows by the values of one end, so when the two ends compare values in different ways, such as a text without regard to case on one end only, it can count apart or together what the join does not. The rest of D-074 stands.
2. **Strict.** The conditions of a join are its parts joined by `AND`. A join is strict when at least one condition reads both ends, and each condition that does is one comparison, by `=`, `<>`, `!=`, `<`, `<=`, `>` or `>=`, of one field of the source with one field of the target, with nothing around a field but parentheses. A condition that reads one end only, or no field, may have any form but those that item 3 names. The parsed text decides, not its spelling. The equality form of D-017 is strict. In a self-reference a condition that the split of D-017 refuses, such as `TRUE` or `IN`, makes the join not strict, and so does a call behind a point with nothing around it, as `main.is_open(seat.until)`, which the split takes for two sides.
3. **Every other join is not strict.** So are a self-reference that states `first_period` (D-026: its probe can leave the rows of the first period, and those without a period, out of `source_rows`, and the join may still give them a partner; a probe that counts them, as that of an equality form that states no `repeated_rows`, is not told apart), a self-reference with a condition that has a field on each side of its top operator and is no such comparison, a join that compares nothing, a join for each target of a set, an unresolved relationship, and a text that does not read. A name with a point that starts with an end, also behind a schema, reads that end, also where the parser takes it for no column: `seat.until > card.pct(90)` is no plain comparison, and `card.pct(90) > 1` is a condition of one end. Where the parser loses such a name, the join is not strict; so is one with a map in braces that has a key other than one text in single quotes or one number that starts with a digit, as `MAP{seat.kind: 1}`: the parser, and the probe with it, takes the key for a plain word. A function with its schema, `main.abs(seat.kind)`, names no end, unless the schema has the name of one; a type whose schema has the name of an end makes the join not strict. An end that is read by no name with a point, as in `card['issued'].abs()`, is not seen, here as in the split of D-017: the condition counts as one of the other end, as it does in the probe generated for it.
4. **Only the text and `first_period` are read.** A field declared `nullable: false`, or a `null_rate` result without a null, does not make a join strict.
5. **Not checked.** Where the counts of a join that is not strict can be compared and do not contradict `one_to_one`, the gate prints a `not checked` line for each `reviewed` layer that reads it, with the relationship and the reason, and `fact status` says `source side not compared` for a relationship a layer reads, of a `draft` too. Nothing fails.
6. **A contradiction still fails**, whatever the form of the join. The rows left out can only add to the matched source rows, so more matched source rows than matched target rows is a contradiction with them or without.
7. Where the counts cannot be compared at all (item 5 of D-074), the reason is the one it was.

## Consequences

- No model that passed fails. A `reviewed` layer over a `one_to_one` join that is not strict gets a `not checked` line, and `fact status` a line, where the counts can be compared and do not contradict the declaration.
- The wrong sum is named and not stopped.
- **A range with an open end is not strict**, `... AND (card.fee IS NULL OR seat.until < card.fee)`, and keeps its line, though a source row without `until` may find no partner there because another condition asks for the value. The same holds for `NOT` of a comparison, `BETWEEN` and arithmetic. The rule reads one condition at a time and knows plain comparisons only; a longer list of forms would be a second reading of SQL that can be wrong.
- Strict is not proven. It says that the two counts are about the same rows, for the ends that item 3 sees and where the engine reads the SQL of the probe as it reads the join (D-017; a map in braces is a struct in the probe); the proof still needs the `fan_out` result.
- No probe, no schema key and no fingerprint changes. No accepted entity file of the three examples declares `one_to_one`, and their output is unchanged.
- **Left out: a count of the rows left out.** A `join_match` probe that also counts source rows without a value that find a partner would turn the case above into a contradiction, 2 and 1. It needs a new measurement key and every such probe run again. It can follow if such joins turn up in real models.

## Evidence

- Maintainer decision, 2026-12-30: name the join and stop nothing; strict is only a conjunction of plain comparisons.
- `tests/gate/test_one_to_one_left_out_rows.py`: the case above and three other forms, each proven and accepted, with the line; two strict joins without it; a third seat, which contradicts the declaration in both forms.
- `tests/model/test_strict_joins.py`: the forms; and the generated probe in SQLite over every pair of one seat and one card with small values, where the counts of a strict join miss no row with a partner, and those of the four forms of the case above do.
