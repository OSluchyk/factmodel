# D-089 Equal counts prove `one_to_one` only for a join of plain comparisons

Date: 2027-01-01 · Status: accepted
Platform that forced it: SQLite

## Context

D-074 holds `one_to_one` against the counts of the `join_match` record, and says when these counts prove the promise about the source side: "Equal counts prove the promise only when a `fan_out` result on the same data shows at most one target row for each source row". That rests on something it does not say: that `source_rows` counts every source row that finds a partner.

`source_rows` leaves out a source row without a value in a field by which the join compares the two ends (D-051); one without a value that only a filter of the source reads is counted when it passes the filter. With `seat.holder_id = card.holder_id` such a row finds no partner, so nothing is lost. But another join may give it one:

    seat.holder_id = card.holder_id AND (seat.until IS NULL OR seat.until > card.issued)

Two seats of one holder, one with `until` 50 and one with none, and one card, issued at 10 with a fee of 10:

| | |
| --- | --- |
| `join_match` | `source_rows` 1, `orphans_left` 0, `target_rows` 1, `orphans_right` 0: 1 and 1 matched |
| `fan_out` | `max_fan_out` 1 |
| Seats that meet the card | 2 |
| Fee over the join | 20, where 10 was billed |
| Gate | pass, with no line about the join |

By the sentence above these counts are a proof, and the promise is broken. A default for a missing value (`COALESCE(seat.holder_id, 0) = card.holder_id`), a null-safe equality and an equality inside `OR` can do the same.

Three ways were open: correct the texts alone; also say where the comparison is not made; or count the rows that are left out in the probe.

To tell a safe condition from an unsafe one in SQL of any form, the gate would have to know which end each name belongs to: a row, a schema, a type, a variable or a key of a map. The text alone does not say that.

## Decision

1. **The sentence of D-074 holds for a strict join only.** Equal counts with a `fan_out` result of at most one target row for each source row prove `one_to_one` only when the join is strict. For any other join they prove nothing. The rest of D-074 stands.
2. **Strict is a closed list.** The tree that FactModel parses from the text of the join decides. A join is strict when it is a text that reads without an error and the whole tree has this shape:
   - It is one comparison, or an `AND` whose two operands are each a comparison or an `AND` again. Parentheses around any of them change nothing.
   - A comparison is one of `=`, `<>`, `!=`, `<`, `<=`, `>` and `>=` (`==` is read as `=`). Each of its two operands, parentheses aside, is exactly a field, a number or a text. A comparison or an `AND` is no operand of a comparison.
   - A field is `<entity>.<field>`: exactly two names, neither in quotes of any kind, the first one the ID of the source or of the target as the model declares it, letter for letter, and the second a plain word: of the ASCII characters it holds only letters, digits, `_` and `$`, and it begins with neither an ASCII digit nor `$`. This leaves out the few words, such as `select`, that the parser takes for no name.
   - A number is a number such as `7`, `7.5`, `.5` or `1e5`, or one minus sign directly before such a number. `1_000`, `0x1F`, `-(7)` and `- -7` are none.
   - A text is written in single quotes. `N'a'` and `'a' 'b'` are none.

   What the parser drops changes nothing: a comment, a plus sign, a space, and a semicolon at the end that a join may have. The IDs of both ends must be plain words to the parser, whatever the join reads: `seat.kind = 7` is not strict where the target is `card-set`.

   The tree decides for a text in the equality form of D-017 too: `COALESCE(seat.holder_id,0) = card.holder_id` is read in that form, and is not strict. That form takes each side as it stands, up to the next space, so a side in which the parser finds a comment makes the join not strict: `card.holder_id--old` names one field there, and `2026--cards.holder_id` a field of the entity `2026--cards`, where SQL sees a comment.
3. **Every other join is not strict**, and one other node anywhere is enough, also in a condition that reads one end only: a function, with or without a schema, a cast, `OR`, `NOT`, `IS NULL`, `IN`, `BETWEEN`, arithmetic, a map, `TRUE`, a name of one or of three parts. So are a join for each target of a target set, a text that does not read, one of several statements, and a self-reference that states `first_period`, whatever its text: its probe can leave the rows of the first period, and those without a period, out of `source_rows` (D-026), and the join may still give them a partner. The gate does not tell apart a self-reference in the equality form, whose generated probe may not read `first_period` at all.
4. **Only the text of the join, the IDs of its two ends and `first_period` are read.** A field declared `nullable: false`, or a `null_rate` result without a null, does not make a join strict. Whether a field is declared is not asked, and the query of the probe is not read.
5. **Not checked.** Where the counts of a join that is not strict can be compared and do not contradict `one_to_one`, the gate prints a `not checked` line for each `reviewed` layer that reads it, with the relationship and the reason, and `fact status` says `source side not compared` for a relationship that a layer reads, of a `draft` too. Nothing fails.
6. **The line means that the form was not read, not that the join is unsafe.** A filter of one end outside the list, such as `abs(seat.kind) = 7`, gets it too.
7. **A contradiction still fails**, whatever the form of the join. The rows left out can only add to the matched source rows.
8. Where the counts cannot be compared at all (item 5 of D-074), the reason is the one it was.

## Consequences

- No model that passed fails. A `reviewed` layer over a `one_to_one` join that is not strict gets a `not checked` line, and `fact status` a line.
- The wrong sum is named and not stopped.
- **A range with an open end keeps its line**, `... AND seat.until >= card.issued AND (card.fee IS NULL OR seat.until < card.fee)`, though there a source row without `until` finds no partner. So do other forms that give such a row none.
- **Some joins keep the line however they are written**: a join of an entity or a field whose name is no plain word to the SQL parser, such as `seat-x`, `2026--cards`, `unit-1` or `select`, since a name in quotes is outside the list too; a join of a nested field; and a join for each target of a target set. For an entity whose ID is another word of SQL, such as `describe`, it can depend on where the word stands in the text. Two kinds of field names do not keep the line by themselves, because the parser reads the join without a part of the name: one that ends in a semicolon, and, in a join that is an expression, one that holds a comment mark.
- Strict is not proven. It says that the two counts are about the same rows; the proof still needs the `fan_out` result. Three limits stay. `fan_out` tells keys apart by the values of one end, so where the two ends compare values in different ways, such as a text without regard to case on one end only, equal counts can mislead for a strict join too. So they can where the engine reads the text in another way than FactModel, such as a comment inside a comment, and for a field that holds a composite value whose parts are all missing: PostgreSQL calls it null and still finds it equal to another.
- No probe, no schema key and no fingerprint changes. No accepted entity file of the three examples declares `one_to_one`, and their output is unchanged.
- **Left out: a count of the rows left out.** A `join_match` probe that also counts source rows without a value that find a partner would turn the case above into a contradiction, 2 and 1. It needs a new measurement key and every such probe run again.

## Evidence

- Maintainer decision, 2026-12-30: name the join and stop nothing; known to be safe is only a join that is nothing but strict comparisons joined by `AND`.
- `tests/gate/test_one_to_one_left_out_rows.py`: the case above, two seats and one card with 1 and 1 matched and a fee of 20 where 10 was billed, and other forms, each proven and accepted, with the line; two strict joins without it; a third seat, which contradicts the declaration in both forms.
- `tests/model/test_joins_of_plain_comparisons.py`: the list, form by form; and the generated probe in SQLite over random small tables, where the counts of random strict joins are those of the rows with a partner, and the counts of other forms miss some.
