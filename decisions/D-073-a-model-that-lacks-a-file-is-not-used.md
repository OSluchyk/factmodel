# D-073 A command that uses the model stops when a file of it does not load or repeats an ID

Date: 2026-12-29 · Status: accepted
Platform that forced it: none (copies of the Chinook example with one file changed)

## Context

A model file with a YAML error, and one that does not fit its schema, was left out of the model. When two files gave one ID, only the first by its path was in it. `fact check` named the file and failed. The other commands said nothing of it and went on with what was left.

On a copy of the Chinook example with a tab before `id: invoice` in `physical/entities/invoice.yaml`:

- `fact sync` called the table `Invoice` new, wrote into the report that an entity is to be drafted for it, and returned 0;
- `fact probe generate` gave 47 probes of 57 and returned 0;
- `fact status`, `fact draft` and `fact lookup` returned 0 and did not name the file;
- `fact export` and `fact equivalence run` ended in a traceback, `KeyError: 'invoice'`.

A file that is not UTF-8 text already stopped each of these commands, with one line that names it and exit 1.

Three ways were open: every command that uses the model stops; only those that write or compute stop, and `fact status` and `fact lookup` go on and name the file; every command goes on and names the file. In the second and the third, a person or an agent that reads the answer can take a model that lacks a file for a whole one.

One such file is written by a command. When a result read no row or is out of range, `fact probe intake` takes the citation of its record out of the fact. If that was the only evidence, the file keeps `evidence: []`, which does not fit the schema. A later intake of a result that confirms the fact cites the record again. With the rule and no exception, that intake would stop on the file the one before it wrote. Letting every command load an entity with an empty list would change what the schema says of a file, for all of them.

## Decision

1. A command that uses the model stops when a file of it does not load, for whatever reason, or repeats an ID or a relationship key. It prints one line per file on standard error, with the path of the file, and returns 1. It does so before it connects to a source, asks an agent or reads a snapshot or a results file, and it writes nothing.
2. `fact check`, `fact project` and `fact migrate` keep their own reports and exit codes: they are how the file is found and mended.
3. Any other finding of the gate, such as a reference to an entity or a source that is not there, stops nothing: every file is in the model then.
4. `fact probe intake` alone goes on when the only failures of the files are empty `evidence` lists. A file with any other failure, and any other file that does not load, stops it like every other command. Whether it runs is decided once, before it writes: a results file of which an earlier line leaves a fact without evidence is taken in to its end.

## Consequences

- A script that went on with a model that lacked a file, because the command returned 0, now stops there. Run `fact check`, mend the file it names, and run the script again.
- While one file does not load, `fact lookup` and `fact status` do not answer about the others.
- After an intake that leaves a fact without evidence, every other command stops until the fact has evidence again, `fact probe run`, `fact probe render` and `fact quote` among them. So the result that mends it comes from a run made while the model loaded; else cite other evidence by hand. The line `fact probe intake` prints says so.
- `fact sync --source <a> --against <b>` returns 2 when the comparison cannot run, and it still does for such a file. A file that is not UTF-8 text gives 1 there, as before.
- `fact probe generate` no longer prints that it removed no probe file because a file does not load or repeats an ID: it stops before it writes or removes one.
- `fact release` was refused for such a model already, by the gate. Now it names the file.
- An evidence ID that two files give stays a finding of the gate and stops nothing.
- No schema change, no key and no value.

## Evidence

- `tests/test_a_model_that_lacks_a_file.py`: each command that loads the model, with a YAML error, a schema failure, a repeated ID, an empty file, a fact without evidence and a relationship key that repeats; the clean example and a source that is not registered, which stop nothing; the exception of `fact probe intake` and its limits; the reports of the gate, `fact project` and `fact migrate`.
- Maintainer decisions: 2026-12-28, the first of the three ways; 2026-12-29, the exception for `fact probe intake` alone.
