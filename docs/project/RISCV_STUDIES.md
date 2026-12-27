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

## Windows walkthrough

1. Start Docker Desktop with its local Linux engine. Open `VerifForge-Next.cmd`
   and choose **I** for RISC-V studies. The default folder is
   `%LOCALAPPDATA%\VerifForgeNext\Workspaces\RISC-V studies`.
   First-time setup uses **7** to package the reviewed offline release and **8**
   to create an empty workspace. Setup requires the reviewed local image and
   dependencies. The launcher never downloads an alternative toolchain.
2. Choose **1** to inspect history, or **2** and confirm to enable a session
   that can execute studies. Use the private code in the console to pair
   the local browser. Stop with **4** before changing modes. A fresh session
   needs a fresh code.
3. Open **PicoRV32 · RV32I · Spike**. Check the program, tool identities,
   seeded fault and case order. Select **Review four cases** to preview the
   exact study. **Approve four cases** creates one durable job. Refresh history
   after a lost connection before considering another approval.
4. Watch the four case states. Open **First divergence** on the seeded case.
   Compare x2 at order 1 against the corresponding instruction in **Program**.
   The seeded case ends at its own failure mailbox, so it has three fewer
   observed retirements. A timeout or missing trace cannot establish this result.
5. Inspect both children in **Replays**. **Evidence** provides saved report
   and artifact downloads. Check the archive digest and the member digests
   against the saved version. Opening the job again does not run the tools.
6. Use **4** to stop when idle or **5** to revoke unfinished work and stop.
   Use **R** to recover an interrupted session. Check **3** for the selected
   release, available resources and stopped roles. If startup reports low
   memory, missing tools or damaged evidence, preserve the workspace and
   inspect history before retrying.

### Cold recovery and upgrades

With the workspace stopped, **6** creates a registered database and artifact
snapshot. Use **T** with that snapshot and a separate empty destination.
Open the restored workspace in history mode and compare both report and ZIP
digests with the original. Restored RISC-V workspaces stay read-only.
Use **9** to select the original again. After a current backup, **U** selects
a compatible installed release and **K** switches back to the previous one.
The controller refuses a different producer or validator. A workspace folder
alone omits the database and is insufficient for recovery.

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
