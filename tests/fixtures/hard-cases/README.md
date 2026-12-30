# Hard cases

Small model repositories for what public datasets do not show. Each folder holds the model files, `generated/` as committed, `expected/verdict.json` (the stages `fact check` must fail, and whether `fact project` writes or refuses) and `expected/generated/` (what `fact project` must write). `tests/hard_cases/test_hard_cases.py` runs both commands on every case.

| Case | Plan case | Gate |
| --- | --- | --- |
| [`soft-delete`](soft-delete/README.md) | soft-delete | pass |
| [`soft-delete-without-rule`](soft-delete-without-rule/README.md) | soft-delete | projection, scope |
| [`key-not-unique`](key-not-unique/README.md) | key-not-unique | pass |
| [`key-not-unique-unique-basis`](key-not-unique-unique-basis/README.md) | key-not-unique | projection, scope |
| [`polymorphic`](polymorphic/README.md) | polymorphic | pass |
| [`per-tenant-target`](per-tenant-target/README.md) | per-tenant-target | pass |
| [`nullable-fk`](nullable-fk/README.md) | nullable-fk | pass |
| [`reference-chain`](reference-chain/README.md) | reference-chain | projection, scope |
| [`nested-field`](nested-field/README.md) | nested-field | pass |
| [`stale-evidence`](stale-evidence/README.md) | stale-evidence | pass |
| [`retraction`](retraction/README.md) | retraction | pass |
| [`retraction-without-error`](retraction-without-error/README.md) | retraction | schema |
| [`retracted-still-cited`](retracted-still-cited/README.md) | retraction | evidence |
| [`evidence-not-finite`](evidence-not-finite/README.md) | - | evidence |
| [`probe-changed-join`](probe-changed-join/README.md) | - | evidence |
| [`probe-changed-current-row-rule`](probe-changed-current-row-rule/README.md) | - | evidence |
| [`probe-changed-values`](probe-changed-values/README.md) | - | evidence |
| [`deleted-finding`](deleted-finding/README.md) | - | registers |
| [`authored-scope`](authored-scope/README.md) | - | derived-not-authored |
| [`polymorphic-missing-target`](polymorphic-missing-target/README.md) | polymorphic | references |
| [`join-compares-nothing`](join-compares-nothing/README.md) | - (D-067) | references |
| [`duplicate-key`](duplicate-key/README.md) | - | yaml |
| [`stale-generated`](stale-generated/README.md) | nullable-fk | generated-fresh |
| [`trigger-without-follow-up`](trigger-without-follow-up/README.md) | - | triggers |
| [`probe-error-with-row`](probe-error-with-row/README.md) | - | privacy |
| [`no-subject`](no-subject/README.md) | - (D-015) | pass |
| [`expression-join`](expression-join/README.md) | - (D-017) | pass |
| [`subject-profile-without-anchor`](subject-profile-without-anchor/README.md) | - (D-015) | references |
| [`layer-minimal`](layer-minimal/README.md) | - (D-019) | pass |
| [`versions-without-rule`](versions-without-rule/README.md) | - | pass |
| [`versions-outside-vocabulary`](versions-outside-vocabulary/README.md) | - | schema |
| [`layer-free-sql-join`](layer-free-sql-join/README.md) | - (D-019) | schema, references |
| [`layer-missing-hazard`](layer-missing-hazard/README.md) | - (D-019) | layers |
| [`layer-unresolved-join`](layer-unresolved-join/README.md) | - (D-019) | layers |
| [`layer-rows-picked-by-join`](layer-rows-picked-by-join/README.md) | - (D-053) | pass |
| [`layer-rows-not-picked`](layer-rows-not-picked/README.md) | - (D-053) | layers |
| [`layer-picked-rows-without-the-join`](layer-picked-rows-without-the-join/README.md) | - (D-062) | layers |
| [`layer-picked-rows-not-by-each-read`](layer-picked-rows-not-by-each-read/README.md) | - (D-068) | layers |
| [`layer-picked-rows-unverified`](layer-picked-rows-unverified/README.md) | - (D-062) | pass |
| [`layer-picked-rows-kept`](layer-picked-rows-kept/README.md) | - (D-066) | pass |
| [`layer-rows-all-versions`](layer-rows-all-versions/README.md) | - (D-063) | pass |
| [`layer-rows-not-versions`](layer-rows-not-versions/README.md) | - (D-063) | layers |
| [`layer-version-grain`](layer-version-grain/README.md) | - (D-063) | layers |
| [`layer-roles`](layer-roles/README.md) | - (D-053, D-063) | pass |
| [`layer-role-conflict`](layer-role-conflict/README.md) | - (D-053) | layers |
| [`layer-role-unknown`](layer-role-unknown/README.md) | - (D-053) | layers |
| [`layer-role-without-its-rule`](layer-role-without-its-rule/README.md) | - (D-063) | layers |
| [`layer-role-not-named`](layer-role-not-named/README.md) | - (D-063) | layers |
| [`layer-repeat-answered`](layer-repeat-answered/README.md) | - (D-060) | pass |
| [`layer-repeat-unanswered`](layer-repeat-unanswered/README.md) | - (D-060) | layers |
| [`layer-other-grain-answered`](layer-other-grain-answered/README.md) | - (D-064) | pass |
| [`layer-other-grain-unanswered`](layer-other-grain-unanswered/README.md) | - (D-064) | layers |
| [`layer-applies-predicate`](layer-applies-predicate/README.md) | - (D-071) | pass |
| [`layer-applies-unknown`](layer-applies-unknown/README.md) | - (D-071) | layers |
| [`layer-applies-no-predicate`](layer-applies-no-predicate/README.md) | - (D-071) | layers |
| [`layer-applies-another-entity`](layer-applies-another-entity/README.md) | - (D-071) | layers |
| [`layer-accepted-inconsistent`](layer-accepted-inconsistent/README.md) | - (D-021) | layers |
| [`layer-untested`](layer-untested/README.md) | - (D-023) | pass |
| [`layer-untested-unknown`](layer-untested-unknown/README.md) | - (D-023) | layers |
| [`layer-untested-no-coverage`](layer-untested-no-coverage/README.md) | - (D-023) | layers |
| [`layer-untested-missing-reason`](layer-untested-missing-reason/README.md) | - (D-023) | layers |
| [`layer-untested-stale`](layer-untested-stale/README.md) | - (D-023) | layers |
| [`layer-accepted-no-fingerprint`](layer-accepted-no-fingerprint/README.md) | - (D-027) | layers |
| [`layer-accepted-stale`](layer-accepted-stale/README.md) | - (D-027) | layers |
| [`layer-accepted-no-reference-read`](layer-accepted-no-reference-read/README.md) | - (D-043) | layers |
