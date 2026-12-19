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

Select **Open restored STATUS replay** on the first visit. On subsequent visits the reader validates the saved project, investigation, version, content hash and case. Inspect the transfer table and **Exact case evidence**. Choose **Download firmware binary**. The restored replay has its own artifact row. Its 248 bytes are identical to its corrected parent.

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

The scoped evidence covers the successor STATUS cohort. Historical database capture, running job recovery, physical Windows reboot acceptance, installer delivery and public hosting are separate work.
