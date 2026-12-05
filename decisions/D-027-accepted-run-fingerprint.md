# D-027 An accepted run is tied to what it proved

Date: 2026-11-30 · Status: accepted
Platform that forced it: Chinook

## Context

D-021 says when a consumer proves a layer, and D-023 says what the proof must cover. Both read `equivalence/accepted.json`, and that file held no trace of the files the run read: not the layer, not the consumer, not the corpus. The gate read `proven` and the coverage from it and nothing else, so a layer could change after acceptance and stay `reviewed`, pass the gate and be released. The owner-run path had the same hole: `fact equivalence script` compiles the consumer's SQL into a script, and `fact equivalence run --results` later reads the counts as a run of the model as it is then, even when the layer or the consumer changed in between.

## Decision

This record extends D-021 and D-023, which stay as they are: an accepted run proves the layer, the consumer and the corpus as they were when the run was made.

1. Every run records a **fingerprint** of the files it read: a `scheme` number and four SHA-256 hashes, each over canonical JSON (sorted keys, UTF-8), so a YAML comment, the key order or the layout of a file does not change it, and text files are read with LF line ends.
   - `layer`: the parsed layer file without `status` and `untested`, which are edited after a run by design (D-021, D-023). `extensions` stays in: a consumer is handed the whole layer.
   - `physical`: for each entity of the layer, its id and `physical_name`, and the rows of the layer's join table (relationship, source, target, join, cardinality, status), computed from the model.
   - `consumer`: the parsed `consumer.yaml`, and the content of the interface file and of every other file in its folder and below, by relative path, without dot files and `__pycache__`. When that folder is the model root, the interface file alone.
   - `corpus`: for each item, by id: `id`, `request`, `reference`, `mode`, whether `known_gap` is set, and `finding`. `note` and `tags` do not decide an outcome and are left out.
2. Only hashes are kept, none per corpus item: `accepted.json` is exported in a release, and the hash of one short request could confirm a guessed value. Beside the fingerprint, a run lists the consumer's files (the ones the `consumer` part covers) by relative path with their hashes, so a message can name the file that changed. The verdict reads the four hashes only.
3. The scheme is 1. A change to what a part covers raises it. A fingerprint whose scheme is missing or is not the installed one is read as no fingerprint, never as a change of a part.
4. A corpus kept outside the repository is named by its `pin` in `consumer.yaml`. The pin is in the `consumer` part, so a new pin makes the accepted run stale. For a consumer whose corpus has a pin, a run records the `corpus` hash of the folder it read, and `accept` and the gate leave the `corpus` part out of the comparison: they cannot read that folder. For a corpus without a pin, all four parts are compared. A consumer that names no corpus cannot hold an accepted run.
5. `fact equivalence accept` refuses a last run whose fingerprint is missing, of another scheme, or differs from the files as they are now, and a consumer that names no corpus.
6. The script that `fact equivalence script` writes prints the fingerprint as its first output line; `fact equivalence run --results` refuses results whose fingerprint line is missing, of another scheme, or differs, and writes nothing. Both take `--corpus` for a corpus kept outside the repository: the script holds the fingerprint of that folder, and the results are compared with the files now and that folder in all four parts, since both sides read it.
7. A reviewed layer with an accepted proven run fails the gate's `layers` stage when that run holds no fingerprint of the installed scheme (`no_fingerprint`) or one that differs from the files now (`stale_accepted`, naming the parts that differ; for the consumer the files added, removed or changed, `consumer.yaml` included; for the corpus the item ids added or removed). Every file in the folder of the consumer's interface counts, whether git tracks it or not. While either fires, the checks of D-023 rule 4 are skipped for that layer: the run no longer describes it. Rule 5 still runs. A draft layer is exempt.

There is no warning period: the gate fails at once, as it did for coverage under D-023.

## Consequences

- `last-run.json` and `accepted.json` gain the keys `fingerprint` and `consumer_files`. A reviewed layer accepted before framework 0.4.0 fails the gate until the owner runs and accepts again; its files still validate, and `fact migrate` names it. The schemas do not change.
- A release needs no new path: `fact release` runs the gate.
- The fingerprint covers files only. It does not cover the rows a run read, so a run on other data is not detected, and it does not cover the framework version that ran it, so a change in how the harness compares results is not detected either.
- A corpus outside the repository that changes without a new pin is not detected.
- A scratch file left next to the consumer's interface is part of the proof: removing it, as a clean checkout does, makes the accepted run stale, and the gate names the file.

## Evidence

- Chinook at framework 0.3.2: the measure `revenue` of `customer-purchases` edited from `invoice_line.UnitPrice * invoice_line.Quantity` to `invoice_line.UnitPrice`, the layer still `reviewed`. `fact check` printed `gate: pass`, and `fact release --version 9.9.9` printed `135 exported, 14 projected, 48 refused`. A fresh harness run on the same files gave 30 pass and 1 fail of 31, 1 regression, not proven.
- Maintainer decision, 2026-11-30.
