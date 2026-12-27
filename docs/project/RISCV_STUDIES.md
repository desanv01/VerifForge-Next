# RISC-V studies

Group 09 tracks the installed four-case application in [issue 6](https://github.com/desanv01/VerifForge-Next/issues/6).
This is the acceptance contract. A successful build, a saved historical report or a passing fixture test alone cannot qualify the application.

## Scope

Use the reviewed RV32I / ILP32 smoke program, PicoRV32, Spike and one machine-mode hart.
The complete job has two fresh compiled cases and two direct children of the control.

| Case | Reference / observed retirements | DUT cycles | Expected finding |
| --- | ---: | ---: | --- |
| Control | 17 / 17 | 68 | Agreement through the passing mailbox store |
| Seeded register fault | 17 / 14 | 59 | First difference at order 1, cycle 14 in x2 |
| Recompiled control | 17 / 17 | 68 | Identical executable and traces after fresh compilation |
| Saved control | 17 / 17 | 68 | Identical executable and traces using the control program without a cross-compiler invocation |

Order and cycle are zero-based. At PC `0x80000004`, instruction `0xef010113` adds −272
to the stack pointer. Spike expects `0x8000fef0` and the deliberately seeded DUT reports
`0x8000fef1`. The intentional fixture is upstream `PICORV32_TESTBUG_002`.
Spike supplies architectural retirement order. DUT cycles are diagnostic.

## Provenance and acceptance

A fresh successor investigation gets its own job, attempts, artifacts, tool receipts and origin.
The [historical four-case record](../evidence/riscv/2026-10-31/README.md) retains its own
producer identity. Original recovery remains open under P06.10. Only the complete original
inventory, both pinned roots and the matching fixed hosted identities may enter that route.
Never combine the three-case packet with a new fourth attempt.

Qualification requires independent raw comparison, exact program and trace identities for both
children, durable publication, version-bound HTTP downloads, browser inspection, a verified
cold restore and preservation of prior workspaces. History access must remain read-only.
No model, external provider, firmware study or repair action participates in this workflow.
