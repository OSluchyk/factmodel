# D-073 A command that uses the model stops when a file of it does not load or repeats an ID

Date: 2026-12-28 · Status: accepted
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

## Decision

1. A command that uses the model stops when a file of it does not load, for whatever reason, or repeats an ID or a relationship key. It prints one line per file on standard error, with the path of the file, and returns 1. It does so before it connects to a source, asks an agent or reads a snapshot or a results file, and it writes nothing.
2. `fact check`, `fact project` and `fact migrate` keep their own reports and exit codes: they are how the file is found and mended.
3. Any other finding of the gate, such as a reference to an entity or a source that is not there, stops nothing: every file is in the model then.

## Consequences

- A script that went on with a model that lacked a file, because the command returned 0, now stops there. Run `fact check`, mend the file it names, and run the script again.
- While one file does not load, `fact lookup` and `fact status` do not answer about the others.
- `fact sync --source <a> --against <b>` returns 2 when the comparison cannot run, and it still does for such a file. A file that is not UTF-8 text gives 1 there, as before.
- `fact probe generate` no longer prints that it removed no probe file because a file does not load or repeats an ID: it stops before it writes or removes one.
- `fact release` was refused for such a model already, by the gate. Now it names the file.
- An evidence ID that two files give stays a finding of the gate and stops nothing.
- No schema change, no key and no value.

## Evidence

- `tests/test_a_model_that_lacks_a_file.py`: each command that loads the model, with a YAML error, a schema failure, a repeated ID, an empty file and a relationship key that repeats; the clean example and a source that is not registered, which stop nothing; the reports of the gate, `fact project` and `fact migrate`.
- Maintainer decision, 2026-12-28: the first of the three ways.
