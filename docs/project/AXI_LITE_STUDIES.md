# AXI-Lite studies on Windows

Open **VerifForge-Next.cmd → X**. This local workspace supports one reviewed 32-bit register device at byte addresses 0, 4, 8 and 12. It uses deterministic inputs and a protocol checker. No model key, external board or uploaded code is needed.

## Open or install

Use Docker Desktop with its Linux engine, Git, Windows Python 3.12 or newer and Node 24. The cached installer expects the approved application and simulator bases, PostgreSQL 16 Alpine, Valkey 8.1.4 Alpine and locked web dependencies. For an installation that needs downloads, use `VerifForge-Next.cmd axi_lite-install --online` from a clean checkout.

1. For first use choose **7** to install and **8** to create. Existing workspaces skip both steps. **9** selects another folder. The default is `%LOCALAPPDATA%\VerifForgeNext\Workspaces\AXI-Lite studies`.
2. Use **3** to check release, free space, versions and service status. Choose **1** for saved history or **2** and confirm for execution. Stop before changing mode.
3. Pair with the private eight-digit code in the launcher. A new pairing invalidates the previous tab. Keep the code local. History allows inspecting saved work, downloading files and verifying a selected ZIP. Creating an export, submitting work and recording a decision require execution mode.

## Read the discrepancy

Choose **Ignored byte strobes**, inspect the contract, nine input rows and RTL, then **Save draft** and **Run original**. Return to history if a response is lost. Check the saved campaign before starting new work.

The display counts from zero and samples before rising edges. A channel transfers when VALID and READY are both high. AW carries the write address, W carries data and strobes, and B returns the response. AR requests a read and R returns its value and response. Address and write data can arrive in either order.

| Edge | Transfer | What to inspect |
|---|---|---|
| 0–1 | Reset and release | Clear storage and pending work |
| 2–3 | Write address 0, then B | All four bytes become `11 22 33 44`. Response is OKAY |
| 4–5 | Write `AA BB CC DD`, then B | Mask `0101` enables lanes 2 and 0. Response is OKAY |
| 6–7 | Read address 0, then R | Expect `11 BB 33 DD`. The faulty variant also replaces lanes 3 and 1 and returns `AA BB CC DD` |
| 8 | Idle | The last response has drained |

The first mismatch ends checking at row 7. The waveform retains all nine rows. An OKAY write response alone cannot establish the stored value. Inspect the later R transfer.

## Review and verify

Select **Review correction**. The configuration changes `MUTANT` from 2 to 0 in the same reviewed RTL. Examine the diff and identities before **Authorize seven checks**. The job reserves 204 rows, 28 MiB of evidence and up to 2,100 seconds. Each simulation has a 120-second limit and 4 MiB allowance.

| Case | Rows | Expected outcome |
|---|---:|---|
| 1. Original reproduction | 9 | The same read discrepancy at 7 |
| 2. Corrected witness | 9 | `11BB33DD` at 7 |
| 3. Payload neighbor | 9 | `11BB33DC` at 7 |
| 4. Settlement neighbor | 10 | One more idle row with no extra response |
| 5. Separated write | 11 | AW before W, then a matching read |
| 6. Stalled response | 7 | Hold B until its handshake |
| 7. Register regression | 149 | Both write orders, all masks, errors, simultaneous read before write, stalled B and R, reset and drain |

Open each case from the saved job. **Open report** returns to its evidence. Validation requires the original discrepancy and six checked passes. A genuine candidate counterexample can fail the suite. Missing evidence, tool errors, timeouts and harness faults cannot establish a repair. A reviewer can record a separate decision without editing RTL.

Replay the original and case 2 separately. Compare each child with its own source. The first repair case is a reproduction within the job. It has a different purpose from a linked replay. Save the report JSON and each source's CSV, VCD and ZIP. Verify each ZIP against the corresponding selected export. Keep both archives even if they share files.

The finite contract permits a single outstanding write and read. Its progress bounds and register map are device-specific. These checks do not certify arbitrary AXI implementations.

## Stop, recover and restore

Choose **4** to stop when idle. **5** cancels outstanding work and stops. After a disconnect, re-pair and reopen saved work before considering a retry. Use **R** for interrupted setup or to reconcile and stop owned services. Preserve incomplete runs.

With writers stopped, the controller compares published file names, hashes, exact result bytes and completed ZIPs with the database. Interrupted staging files and unclaimed attempts or exports are retained under `Quarantine` in the workspace, outside the mounted evidence and normal backup. Keep this directory separately for investigation. Missing or damaged published evidence blocks a verified backup. Preserve the workspace and use a previously verified snapshot in a fresh folder to recover. Do not fill gaps by copying files between attempts.

While stopped, choose **6** to create a verified cold backup. Retain the registered database volume and backup directory. Copying only the workspace folder loses database state. Choose **T** with the registered snapshot and a new folder to restore, then **1** to inspect the copy. With a current backup, **U** selects the installed compatible release and **K** rolls back to the previous compatible release. A release switch does not replace evidence. Keep the earlier reader, FIFO and Arithmetic workspaces separate.
