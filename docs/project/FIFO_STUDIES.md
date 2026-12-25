# FIFO studies on Windows

Use **VerifForge-Next.cmd → F** for FIFO studies. The recorded **Firmware studies** workspace keeps its own launcher entry, database, historical FIFO packet, STATUS results, approval and release. It never starts the execution queue.

## First use

Use Docker Desktop with the local Linux engine, Windows Python 3.12 or newer, Git and Node 24. The controller builds committed files and the production Workbench. The offline path needs the approved local reader dependencies, RTL toolchain, PostgreSQL 16 Alpine, Valkey 8.1.4 Alpine and locked web dependencies. For a new host with network access use `VerifForge-Next.cmd fifo-install --online` to provision dependencies. No host FPGA, EDA license, model account or key is required.

1. In the FIFO menu, choose **7** to install the cached release and **8** to create the default workspace once. Skip these steps for an existing installation.
2. Choose **1** to browse saved studies with a SELECT-only database connection or **2** and confirm to enable new runs and exports. Pair with the private eight-digit code displayed by the launcher. Keep the terminal open for the menu. Closing the menu leaves the workspace running.
3. Select **New investigation**. Review the installed variant, contract, source, predicted outputs and stimulus. Edit the rows before saving. A draft alone does no simulation. Start an intentional run with **Run**. The local worker compiles one job at a time.
4. Inspect the first discrepancy, expected and observed samples and exact evidence. Select a saved attempt for **Replay exact stimulus**, then confirm. This creates a new linked attempt. Compare with its source. An ordinary comparison between two variants is distinct from exact reproduction.
5. Select the intended attempt under **Evidence**, prepare a ZIP, wait for completion and download it. Use **Verify local ZIP** to check that saved file against the selected job. Verification sends the file to this paired local process for bounded in-memory inspection. It never imports or runs extracted code. CSV and VCD are separate downloads.
6. Choose **4** after work finishes. If a job must be interrupted use **5** explicitly. Reopen with **1** or **2** and pair again. Access expires in under eight hours. Stop before switching modes. A changed loopback port or browser profile has separate view preferences. The studies remain in the database.

## Meaning of a result

Only the two reviewed 8-bit, depth-four FIFO variants are admitted. The editor requires initial reset, byte values, at most 100 expanded cycles, 120 seconds and 10 MiB of evidence. Data, empty and full are simulator observations. Accepted reads and writes are independent model predictions based on pre-edge occupancy. A full FIFO rejects a concurrent write while allowing a read. An empty FIFO rejects a concurrent read while allowing a write. Reset takes precedence.

The directed case exercises 18 cycles. On the seeded reset defect the first expected discrepancy is the empty flag at cycle 14. A passing check is limited to the submitted input. Compilation, cancellation, infrastructure failure, timeout and missing evidence do not establish functional correctness. Exact replay requires verified original bytes, the reviewed source variant, checker, contract, toolchain, driver and simulator image. The comparison reports whether all measured samples and the failure signature reproduce.

The archive contains `manifest.json`, `experiment.json`, `REPORT.txt` and five files in `artifacts/` named `stimulus.json`, `observed.json`, `contract.json`, `checker.py` and `fifo.sv`. The manifest binds each member to an immutable attempt and identifies the export and replay parent. The external job record holds the digest and length of the final archive. Consistency alone cannot prove where an unregistered file came from.

## Recovery and upgrades

Run commands from the successor checkout. The default folder is under `%LOCALAPPDATA%\VerifForgeNext\Workspaces\FIFO studies`. Supply `--workspace "C:\path\to\a registered study"` to operate on a different one. Use a new folder for create and restore. The folder alone does not contain the database.

- `fifo-status` reports the selected release and owned services. If a launch failed, use `fifo-recover` to reconcile known resources, revoke stale work and stop, or complete an interrupted setup. Inspect any uncertain ownership before retrying. Never delete a volume by guessed name.
- Choose **A** or run `fifo-restart-api` to replace the idle API. Pair again. For a complete database restart choose Stop, then Open. No queued work is silently carried into another generation.
- `fifo-stop` waits for a safe idle boundary by refusing active work. `fifo-cancel-stop` withdraws the session and reconciles unfinished work. Both preserve saved evidence.
- Run `fifo-backup` while stopped. Retain the returned snapshot directory and the controller's registry. Restore with `fifo-restore --snapshot "<snapshot>" --workspace "<new folder>"`. This creates independent storage, verifies registered files, schema and table contents, and does not transfer pairing or execution authority. Open the clone in history mode. Same-disk snapshots are local recovery aids only.
- To upgrade, choose **4 → 6 → 7 → U** to stop, back up, run `fifo-install` and then `fifo-use-installed`. A workspace remains on its selected release until switched. Use `fifo-rollback` with a current backup for a compatible previous release. Changed storage, policy or engine identity requires separate review. Never downgrade a database in place.

## Runtime boundaries

The API is bound to a single loopback port and requires the exact host, same-origin pairing, a per-tab proof and a CSRF token for changes. A launch digest and generation bind admission. PostgreSQL uses peer authentication on a private socket. The compute worker uses JSON-only RQ delivery over a dedicated Valkey socket. The authoritative queue entries, leases, attempts, findings and replay links live in PostgreSQL. Only the worker can create attempt evidence. The API reads a read-only mount. The simulator runs in a separate network-disabled container with a bounded scratch filesystem and a typed socket. It has no database, broker, host control or historical evidence mount. This personal profile assumes a trusted local user and Docker engine.
