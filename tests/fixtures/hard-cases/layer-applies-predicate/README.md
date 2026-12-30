# layer-applies-predicate

A layer whose measure names the predicate it applies on top of the default filters of its entity (`applies`, D-071). The predicate leaves out the withheld changes (`N`) and the rows that are no record (`-`); the companion counts the withheld ones only. That is allowed: the gate asks that the companion is a measure at the same entity, not that it counts every row left out.

Plan case: - (D-071). Gate: pass.
