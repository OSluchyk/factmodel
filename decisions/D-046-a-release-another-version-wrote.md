# D-046 The derived files of a release are compared only by the version that wrote it

Date: 2026-12-23 · Status: accepted
Platform that forced it: none (releases of the Chinook and QCEW examples written by 0.8.0 and earlier versions)

## Context

`fact check --release <dir>` runs a `release` stage. One of its checks derives each layer's `generated/joins.tsv` with the installed framework and compares the bytes with the file of the release (`derived_leak`).

A release is read long after it was written, and by another version of the framework than the one that wrote it. What a version derives is not fixed across versions: after 0.8.0 the join table got three columns (`source_rows_without_target`, `target_rows_without_source`, `measured_on`). A release that 0.8.0 wrote, and that passes with 0.8.0, then fails with the next version, with nothing in it changed. The fix line (`run fact project`) cannot be followed on a release. The `model-lookup` skill tells a consumer that the check must pass before a release is read.

Three ways were open: derive with the code of the version that wrote the release, which an installed framework does not hold; keep the failure and say that a release is checked by the version that wrote it; or not make the comparison for such a release and say so.

`VERSION` of a release holds `framework_version` and `schema_version` since the first version of `fact release`.

## Decision

1. A release was written by another version when its `VERSION` names a `framework_version` and a `schema_version`, both in the form of a version (`1.2.3`), and one of them is not that of the installed framework.
2. For such a release the `release` stage does not compare a derived file with what the installed framework derives. It prints one `not checked` line for each such file, which names both framework versions and both schema versions. The line fails nothing.
3. A release the installed framework wrote is compared as before, and so is a release whose `VERSION` does not name both versions in that form: a damaged `VERSION` does not switch the comparison off.
4. The other checks of the stage are made for every release: `VERSION` and its keys, the notes, the register IDs of the previous release, and a derived key written in a released file.
5. The schema version is read beside the framework version because code between two releases carries the framework version of the last one. A change of the schemas is then the only sign that another version wrote the release.

## Consequences

- A release of an older version passes the check again when nothing else is wrong, with a line that says what was not compared.
- Damage to a derived file of a release another version wrote is not seen by this check: a changed row, a file that is gone. To check such a file, use the version that wrote the release.
- Code between two releases that changed what is derived and not the schema version still compares, and fails, a release of the last version. The first release after such a change ends it.
- A newer release read by an older framework is treated the same way.
- No schema change, no key and no value. `VERSION` is not changed. The gate of a model repository (`fact check --root`) is not changed: it compares the derived files of the model as before.

## Evidence

- `tests/release/test_release_of_another_version.py`: a release with a join table of the older form, six columns, under the installed version (fails as before), under another framework version, under another schema version, with a `VERSION` that does not read, with a derived key written by hand.
- Releases of the Chinook example written with the code of tag `v0.8.0` (schemas 2.4.0), checked with this change: `PASS release`, one line for `semantic/customer-purchases/generated/joins.tsv`, `gate: pass`. Before: `FAIL release`, `derived_leak`.
- Maintainer decision, 2026-12-23: the third of the three ways.
