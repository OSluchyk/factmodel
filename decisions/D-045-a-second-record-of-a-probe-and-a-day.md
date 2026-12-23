# D-045 A result of another run is written beside the record of its probe and day

Date: 2026-12-23 · Status: accepted
Platform that forced it: the QCEW example (a run on the published rows and a run on the seeded rows with one date)

## Context

`fact probe intake` wrote one record per probe and day: the file `evidence/probes/<probe-id>@<date>.yaml` with the ID `ev-<probe-id>-<date>`. A result with the `ran_on` of an earlier record replaced it, whatever source, pin, data quality and probe fingerprint the two had. No line of the command said so.

That lost records the rules for probe records need:

- On a copy of the QCEW example, one result on the seeded rows dated as the run on the published rows replaced the record of the published rows. The element went from `measured` to `inferred only` and the gate passed. D-039 lets a record on data the model counts speak first, and could not: the record was gone.
- After a change of a probe, the record that names the fingerprint of the probe before the change is what shows the change (D-041 item 4). A second result of that day, made by the probe after the change, replaced it. The record of the published rows, which names no fingerprint, stood again, and the element read `measured` on a result that may be that of another query.

Two ways were open: refuse such a result and ask for another date, or keep both records. A refusal also stops the usual cases: a run on the real rows on the day of a run on a test fixture, and two changes of a probe in one day. The date of a result would then have to be changed by hand to take it in.

## Decision

1. `fact probe intake` never writes a result over the record of another run. Two results of a probe and a day are of the same run when `source`, `pin`, `environment`, `data_quality` and `probe_fingerprint` are equal, a record without a fingerprint and a result without one being equal in that.
2. A result of the same run replaces the record of that run, as before. A second intake of a file changes nothing.
3. A result of another run is written beside the records of its day, numbered as the snapshots of a day are: the file `evidence/probes/<probe-id>@<date>_<n>.yaml` and the ID `ev-<probe-id>-<date>-<n>`, with `<n>` from 2 on, the first number whose file does not exist or holds the record of the same run. The first record of a day keeps its name and ID. An ID over 64 characters is shortened as before and keeps its number.
4. A file of the probe and day that holds more than one record, does not read, or does not hold the record of its ID is not written over: the result takes the next number. So does a result whose ID a record in another file holds.
5. Where the records of a probe are ordered, the order is `read_on`, then the number of the record within its day, then the ID. The number is the whole number an ID ends in after a date, and 1 for any other ID. Before, the IDs were compared as text, which puts the tenth record of a day before the second.
6. Which record speaks is not changed: D-033, D-039 and D-041 decide it over all records of the probe. No record is chosen by hand.
7. The command counts the results it wrote beside a record of another run and names the file of each.

## Consequences

- The reproduction of the first case leaves the record of the published rows as it was, and it speaks (D-039): `measured`, the join table unchanged, the gate passes.
- After a change of a probe, a new result of the same day leaves the record that shows the change, so a record without a fingerprint stays set aside (D-041 item 4).
- More files: one per probe, day and run. A repeat of a run adds none. Old records that no longer affect anything are not removed by any command yet; removing one by hand can bring a record without a fingerprint back (D-041 item 4), so it needs a rule of its own.
- A consumer that built the file name or the ID of a record from the probe and the date finds the first record of the day there, which may not be the newest. The record that speaks is the one `fact status` and the join table read.
- Not changed: a repeat of the same run that no longer confirms still leaves the citation of its record in the fact, and a second run of a day on the same data still replaces the first.
- An evidence ID written by hand that ends in a date and a number (`ev-x-2026-12-22-3`) is ordered by that number among the records of its probe and day. No ID of the examples has this form.
- No schema change and no key: evidence files are read by their `kind`, not by their name. The schema version stays 2.5.0.

## Evidence

- `tests/probes/test_two_records_of_a_day.py`, on copies of the QCEW example: a result of the day of the run on the published rows is written as `..._2.yaml`, the record of the published rows is byte for byte as it was, the element stays `measured` and the gate passes; a second intake changes no file; a repeat of the run replaces its record, the first of the day or the second; each of source, pin, environment and data quality tells two runs apart; a result, a change of the probe and a second result of that day leave both records and the element is not `measured`, and a third version gives a third record; a file of the day that does not read, is empty or holds two records is not written over; an ID held in another file is passed by; a long ID keeps its number within 64 characters; the eleventh record of a day is newer than the second.
- The other tests of `tests/probes` pass unchanged.
- Maintainer decision, 2026-12-23: keep both records.
