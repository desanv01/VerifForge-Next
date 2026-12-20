# Recorded Workbench on Windows

Double-click **VerifForge-Next.cmd** in a trusted local checkout. The menu is a controller. You can close it after the browser opens. Choose **Stop** when you want to release the local services.

This profile serves previously checked evidence. PostgreSQL and a restricted application reader run locally. There is no job queue, simulator, paid model, EDA service, repair or public deployment. The [development stack](LOCAL_RUNTIME.md) still provides separate execution workflows.

## Prepare once

Use Windows with the Python launcher and Python 3.12 or newer, Docker Desktop with its local desktop-linux engine, a compatible Compose plugin and a browser. The initial build also needs Git, Node.js 24 and npm. Verify the checkout and commit any intended changes first. Windows must allow this user to manage Docker and write their own local application data.

1. Choose **Install**. A new checkout needs the explicit online option for npm, PostgreSQL and locked Python dependencies. The offline option is for an already provisioned workstation with the reviewed cached Linux dependency image, PostgreSQL 16 Alpine and matching web dependencies. An unavailable cache is reported. There is no background installation.
2. Select **Choose folder** to supply a private local directory, or keep the default under the current user's local application data. Select **Create workspace** only for a new empty location. The database lives in a dedicated Docker volume. Copying the folder alone will not back it up.
3. If the approved four-case STATUS packet is available, review and confirm the import. A clean public checkout contains no private engineering data. You can create an empty workspace. Import is a creation-time operation in this profile.
4. Enter the eight-digit code displayed in the controller in the local browser. Keep it private. For automation, JSON mode never prints this code. A reader permits one active pairing at a time. Pairing another browser replaces the previous browser credential.

The equivalent commands from the checkout are shown below. Use the online installation only when dependency downloads are intended.

~~~powershell
.\VerifForge-Next.cmd install --online
$workspace = Join-Path $env:LOCALAPPDATA 'VerifForgeNext\Workspaces\My studies'
.\VerifForge-Next.cmd create --workspace $workspace
~~~

For a reviewed import, use the following **instead of the empty Create**. Supply a directory with the exact approved LOCAL-REVIEW.json and LOCAL-ARTIFACTS.frame files. Operating on another directory, changing files or renaming a different packet cannot approve it.

~~~powershell
.\VerifForge-Next.cmd create --workspace $workspace --packet $approvedPacketDirectory
~~~

## Open and reconnect

Open the menu and press Enter. The launcher remembers the last ordinary workspace. Selecting a verification clone preserves the ordinary default. Open checks the installed reader, owned database and role before starting a new session. If the existing instance matches, Open reuses it. It never seeds or migrates a database.

From **Home**, open the saved firmware replay or choose **STATUS**. The reader validates the saved project, investigation, version, content hash and case. Open **Evidence**, choose the restored replay and select `firmware.bin`. The restored replay has its own artifact row. Its 248 bytes are identical to its corrected parent. Selecting either row downloads that exact attachment.

### Follow an investigation

- Open **Compare** to line up the original and restored cases by operation. The original write at cycle 95 reached DATA. The restored write at cycle 90 reached STATUS. Follow the probe to see the original zero and the restored value. Extra operations on the corrected side have no original counterpart.
- Press **Ctrl K** to search records, cycles, register addresses and filenames. Use the arrow keys and Enter to open a result. For example, search for `0x40000008`. The intended DATA operations and the misdirected write use the same address. Save a structured filter to use it again.
- Open **FIFO** when enrolled. Select cycles 8, 14 and 17 to see a simultaneous request at full capacity, reset and the last read. The line plot represents discrete observations. The stimulus download is the original JSON. No simulation is submitted.
- On narrow screens, use the menu, selection controls and inspector to examine one item at a time. On desktop, resize the explorer and inspector by dragging a divider or using arrow keys on a focused divider.

Wait for **View saved** before closing the page. The local reader stores view settings, tabs, filters, cursors and comparison choices under the physical workspace. A fragment link locates a recorded selection. It never grants access. A replaced or withdrawn session needs fresh pairing. A changed catalog or invalid link requires a deliberate choice. A restored clone has its own settings, even when its recording IDs match the source. A first visit can reuse a validated legacy selection. The legacy file remains available for rollback.

| Action | Effect |
|---|---|
| status | Show current service state, optional tool discovery on PATH and free space on the workspace drive. A missing tool does not remove recorded evidence. |
| reconnect | Find the verified workspace again. If the port or reader changed, open the new URL and pair again. |
| verify | Start the owned database if needed and independently recheck the stored manifest and evidence. |
| restart-api | Replace just the reader and establish a new reviewed lifetime. |
| restart-db | Drain the reader, stop the database, replace both disposable containers and reopen the same cluster. |
| stop | End access and release owned services and socket storage. Keep the database, packet, preferences and backups. |
| withdraw | Invalidate the local session first and withdraw workspace approval. |
| approve | Explicitly recheck and approve the registered workspace and installed release. Then reopen or restart the reader. |
| logs | Show the bounded local action history without requests, SQL, passwords or pairing codes. |
| recover | Reconcile an interrupted operation under the same lock. An ambiguous or missing data volume remains on hold. |

These actions accept an explicit **--workspace** path. Use it when working in several windows. Use **--json** for machine-readable operation results without opening a browser. An interactive approval or clone retirement always needs an explicit target at the command line. The PowerShell wrapper in scripts/veriforge.ps1 exposes the same commands.

## Add the optional historical FIFO recording

The standard application can open an empty workspace or a STATUS-only workspace. The second recording is an optional private, previously checked 18-cycle FIFO run. A public checkout does not contain that data. The controller recognizes one preserved acceptance chain in its designated local evidence directory. It checks the original receipts, all declared artifact bodies, source, contract, checker, environment and stimulus before publishing the recording. It never executes any historical source.

With a verified backup and the matching previous installation retained, use the following commands in PowerShell for the selected workspace. Rehearse on a restored clone first. The example assumes `$workspace` already names that target. Install from a clean revision first if the new reader is unavailable. Use `use-installed` only when adopting a different compatible release.

~~~powershell
.\VerifForge-Next.cmd stop --workspace $workspace
.\VerifForge-Next.cmd use-installed --workspace $workspace
.\VerifForge-Next.cmd enroll-fifo --workspace $workspace
.\VerifForge-Next.cmd approve --workspace $workspace
.\VerifForge-Next.cmd verify --workspace $workspace
.\VerifForge-Next.cmd open --workspace $workspace
~~~

The controller stages files outside the reader mount and records the intended move before the folder becomes visible. The installed reader independently validates the enrolled manifest. A changed or missing enrolled file blocks access. Stop the workspace and use **recover** for a pending transition. Otherwise use **withdraw-fifo** on the stopped workspace to set aside the optional recording and keep the same reader. Use **rollback-release** on a stopped upgraded workspace to return to the compatible prior installation. Both actions require the explicit workspace path and fresh approval. Verify and reopen after review. Preserve the private archive and backups until recovery is established. Never add files to the packet by hand.

During staging the controller records a unique destination before creating the directory and binds its identity before writing any evidence. Recovery preserves recognized partial data outside the served packet and requires renewed approval. If the controller cannot establish that identity, including an interruption immediately after directory creation, keep the workspace stopped and preserve both locations for inspection.

Enrollment changes the catalog, never the original PostgreSQL STATUS investigation. The separate FIFO record has historical campaign and run identifiers. These do not authorize access to a live campaign. No upload, execution, repair, export or AI service is enabled by enrollment.

## Access and storage

- Use a trusted single-user workstation. Anyone with control over your Windows account or Docker engine can change local data. Keep workstation and backup permissions private.
- PostgreSQL uses a private Unix socket and peer mapping. The writer loses login and grants after setup. The separate reader verifies the reviewed installation and immutable evidence. The browser receives no database credential or Docker socket.
- The reader serves a loopback port. The browser needs both an HttpOnly cookie and an independent tab proof, plus a separate CSRF value for preferences. A new tab may require pairing. A normal reload keeps the tab proof when session storage is enabled.
- Access expires within eight hours. Confirm the workspace again before a new reader after expiry. Five bad codes lock pairing for that reader. Restart the reader to rotate the code. Withdrawal blocks future protected requests. Copies already downloaded remain yours.
- Local settings, approvals, image identities and bounded diagnostics are under **%LOCALAPPDATA%\VerifForgeNext**. The selected workspace holds a descriptor, reviewed inputs, preferences and an external artifact directory. The Docker volume contains the actual database. Do not edit or remove the registry, volumes or trust files by hand.
- The installation records a specific application image built from Git bytes and a production web build. Normal Open does not pull, build or contact a provider. To adopt a compatible installed reader, stop first, explicitly select **use-installed --workspace** with the target, verify the release and use **approve --workspace**. Engine, PostgreSQL and policy changes need a separate compatibility review.

## Backup and isolated verification

Use **Backup** to save a coherent private database dump, inventory and associated files outside the live volume. This may start the database. The snapshot excludes session credentials. It is bound to the local backup registry. This is a same-installation recovery drill. A copy on one disk is still vulnerable to disk loss.

~~~powershell
.\VerifForge-Next.cmd backup --workspace $workspace
# Assign $snapshot to the returned directory. Use a new directory for verification.
$clone = Join-Path $env:LOCALAPPDATA 'VerifForgeNext\Workspaces\Backup check'
.\VerifForge-Next.cmd restore --workspace $clone --snapshot $snapshot
.\VerifForge-Next.cmd verify --workspace $clone
~~~

The verification restore uses a fresh cluster. The logical data identity stays unchanged. The controller compares the schema, 27 table inventories, authenticated reader output and files. Check the actual restored replay and its downloaded bytes in the clone. Keep the original intact. If verification fails, use the diagnostic state and retain the snapshot and clone for investigation. A failed restore is never an invitation to overwrite a workspace.

After verifying that a test clone is disposable, **retire-clone --workspace** with the clone directory removes its separate database volume and services. The source and snapshot remain intact. This action cannot retire the original workspace. Use **stop** to keep a clone's data instead.

## Troubleshooting

| Symptom | Next step |
|---|---|
| Docker unavailable | Start Docker Desktop with the original local Linux engine and retry Status. Check current-user access. |
| Occupied port | Reopen from the controller. It can select a free loopback port and never terminates a foreign listener. |
| Locked or expired | Confirm the intended workspace and reader. Approve if necessary, then restart the reader. |
| Connection lost | Reconnect after service recovery. On a generation change reload and pair again. No download is repeated automatically. |
| Missing installation or changed image | Restore the matching cache or explicitly install and review a compatible reader. Preserve the data volume. |
| Evidence, migration or storage mismatch | Stop. Confirm the engine, registered location and last verified snapshot. Avoid initialization, pruning or manual migrations. |
| Interrupted setup | Use Recover for the exact target. A completed admission is verified without a second import. Retain uncertain operations for investigation. |

Backups of enrolled workspaces use the v2 manifest and include the approved FIFO inventory. A restore checks the registered snapshot, its original installation and the current engine and policy. It creates a fresh registration for the clone. Keep the installed images and their local installation records for v1 and v2 restores. The backup excludes view preferences and live session credentials.

Historical database capture, new FIFO execution and replay, running job recovery, physical Windows reboot acceptance, installer delivery and public hosting are separate work.
