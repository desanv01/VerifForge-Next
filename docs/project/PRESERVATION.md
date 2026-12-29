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

## Group 11A offline compatibility

The separate successor command below uses the existing locked Python environment.
It accepts no arguments. It has no source selector, database URL, container
operation or authorization step. The installed Preservation workspace continues
to admit only its synthetic revisions 13, 14 and 15.

```powershell
.\.venv\Scripts\python.exe -I -B scripts/preservation_offline
```

### PostgreSQL layout

The PostgreSQL 16.13 Alpine profile in `scripts/preservation/pg_tools.py` binds
the pinned image to `/usr/local/bin/`. This directory contains the expected
paths for `pg_controldata`, `postgres`, `pg_dump`, `pg_restore`, `initdb` and
`psql`. The successor rehearsal uses absolute paths and requires six matching
version lines at preflight. The Debian layout `/usr/lib/postgresql/16/bin/`
is reserved for a different helper. There is no PATH search or fallback.

The offline report lists **expectations**. It cannot attest to installed binaries.
Before relying on this image, independently verify its identity, each executable,
path, version and hash without attaching project storage. The comparison helper
requires independently trusted SHA-256 values. Synthetic test digests carry no
authority. A missing tool, unknown image or mismatched version stops the check.

### Revision 7 rehearsal

1. Verify the eleven successor migration files as a single reviewed set. Compile
   only those verified bytes. A changed file or revision chain stops the run.
2. Render the first three migrations in the PostgreSQL dialect without a server.
   Compare the nine application tables, columns, keys, three explicit indexes
   and adapter alteration with an independent specification. A future catalog
   observation must also show exactly one `7bf054adapter` marker and account for
   every unexpected object. This command does not collect such observations.
3. Create the revision 7 schema in private SQLite memory. Check 22 synthetic
   rows across the nine application tables, two linked evidence sets and one
   ZIP. Mark this starting database read-only. Copy it into new memory.
4. Run the eight existing upgrades through `15edarepairjobs` on that copy in
   one transaction. Compare all original columns, IDs, raw JSON, replay links
   and evidence. Recompute the three experiments and four attempt bindings,
   including an overridden parameter, a reused wire ID and a repeated attempt.
   Verify the new defaults, the idle runtime slot, absence of invented history
   and the pinned SQLite definitions for 27 tables, 61 indexes and 33 triggers.
5. Commit only after the checks pass. Verify a fresh in-memory copy and recheck
   the starting database. A failed check or cancellation rolls back a usable
   connection. A driver interruption can invalidate the private copy. Discard
   that copy without reconnecting or claiming a confirmed rollback.

### What remains open

The command cannot determine the historical revision, certify custody, qualify
a PostgreSQL restore or grant adoption. The existing 13/14 upgrade role cannot
alter the legacy tables or read all rows required by revision 8. Keep its
privileges unchanged. Any future PostgreSQL trial needs a separately reviewed
disposable destination with the necessary ownership, same-transaction checks
of its identity and contents, and independent verification of PostgreSQL types,
roles, triggers and evidence. A supported historical source would also require
its own authenticated inventory and explicit approval. Never run these steps
against the source.

## Scope of assurance

The local operator and Docker administrator are trusted. Work on an exclusive engine without competing administrators or automation. Ownership checks, a controller lease, fresh storage, private socket connections, read-only source mounts, clean shutdown, independently derived expected values and repeated fingerprints protect this disposable route. They cannot certify continuous custody on an unobserved original host. The browser has no SQL, shell, path selection, upload or job endpoint. No model, broker, engineering queue or repair worker participates.

Original source inventory, authority to stop writers, capture, authenticated receipt binding, verification on independent storage, migration and historical acceptance each require separate review. Missing archives or proof remain unresolved. Do not infer historical acceptance from a passing build or rehearsal. Controlled interruption work is separate.
