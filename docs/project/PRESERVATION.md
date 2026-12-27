# Preservation and populated adoption

This Windows profile rehearses the procedure with newly generated data. It accepts **no external input**. A registered successor backup stays in the recorded reader's logical restore workflow. Neither route establishes custody or adoption of a historical installation.

## Operator path

Use the reviewed release on a local Windows profile with Python 3.12 or later, Docker Desktop in Linux mode, the pinned PostgreSQL and migration images and the locked web dependencies. Start VerifForge-Next.cmd and choose **H**. Installation is separate from opening a run. The controller assigns a random run ID and private folder. Choose 13, 14 or 15 for a new rehearsal, or open a saved run by full ID. Existing workspaces and their defaults stay intact.

Pair only at the printed loopback address. Keep the console open and keep its short-lived codes private. Check the revision, destination, disk and memory, action, expiry and recovery steps. A pairing code grants a session. Each operation still needs its own preview and console code.

1. **Capture** generates an isolated, populated cluster with a separate artifact volume, checks the known records and stops it. The sealed physical archive retains its original database identity.
2. **Restore** creates verification copy A and checks physical files before PostgreSQL starts. A is kept at its starting schema.
3. **Clone** creates B independently from the same archive and verifies its starting state.
4. **Migrate** permits only B at the reviewed 13 or 14, in one transaction with a locked precondition. Revision 15 follows **Verify** without running a migration. Newly added tables start empty.
5. **Recover** saves a custom-format backup of B, restores a fresh logical cluster C and verifies A remains available.
6. **Publish** makes a read-only rehearsal report, member downloads and ZIP available. Check version, parent, size and SHA-256 against the report. These files contain only synthetic evidence. A saved design mismatch or quarantined completion remains unchanged.

Enter `stop` in the console to close the session. Reopen read-only by run ID. After a disconnect check the recorded result before doing anything else. Stop on uncertain termination, unexpected mounts, insufficient space, unknown revisions or a failed comparison. Keep all affected resources for inspection. Start a separate run only after reconciling outstanding work. Never remove another workspace, reuse a partially restored target or run broad Docker cleanup.

### Console commands

From the successor checkout, use the launcher or equivalent commands below. The current workstation uses the reviewed PostgreSQL 16.13 Alpine image and the existing local daily dependency image. The exact local image IDs are fixed in `scripts/preservation/engine.py`. A missing image blocks rehearsal. The separate Linux acceptance workflow builds its client independently and checks the same Python package versions.

```powershell
py -3 -I -B scripts/veriforge.py preservation-install
py -3 -I -B scripts/veriforge.py preservation-new --revision 13
py -3 -I -B scripts/veriforge.py preservation-history --run-id <full-run-id>
```

Choose 14 or 15 in place of 13 for a different starting state. History opens the original installed release for that run. A stopped run is read-only. A fresh rehearsal never resumes a previous write. Keep the entire private `%LOCALAPPDATA%\VerifForgeNext\Preservation` tree and its labeled volumes together. An incomplete operation, lost acknowledgment or missing registration needs local reconciliation. Do not authorize a second migration to find out whether the first committed.

### Reading the checks

Compare the run ID, preview SHA-256, source and destination against the console before each approval. A committed migration and a failed readback can coexist. Check the submission and return receipts before interpreting any later failure. A missing or different retained member blocks publication. The ordinary history route exposes two linked synthetic versions, seven scoped files including an original synthetic export, and two report files. The physical archive and database dumps remain private.

Only two additional exact revision 15 catalog fingerprints are admitted. On upgraded B, revoking the transaction-scoped writer leaves the same owner-only privileges explicit on 27 tables. On logical C, PostgreSQL prints thirteen literal array casts on individual values. These dedicated checks run before comparison with the canonical schema. A source or verification copy cannot use either alternate pin. The historical profiles have no authorized admission route here.

## Scope of assurance

The local operator and Docker administrator are trusted. Work on an exclusive engine without competing administrators or automation. Ownership checks, a controller lease, fresh storage, private socket connections, read-only source mounts, clean shutdown, independently derived expected values and repeated fingerprints protect this disposable route. They cannot certify continuous custody on an unobserved original host. The browser has no SQL, shell, path selection, upload or job endpoint. No model, broker, engineering queue or repair worker participates.

Original source inventory, authority to stop writers, capture, authenticated receipt binding, verification on independent storage, migration and historical acceptance each require separate review. Missing archives or proof remain unresolved. Do not infer historical acceptance from a passing build or rehearsal. Controlled interruption work is separate.
