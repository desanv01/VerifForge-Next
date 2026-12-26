# Arithmetic studies on Windows

Use **VerifForge-Next.cmd → A**. The recorded reader has **P** for Approve access and the FIFO execution workspace has **F**. Each has separate storage, grants and installed releases. The arithmetic application never sends stimulus to a model or runs user-supplied code.

## Open a study

Use Docker Desktop with the local Linux engine, Git, Windows Python 3.12 or newer and Node 24. The cached installation expects the approved application and RTL bases, PostgreSQL 16 Alpine, Valkey 8.1.4 Alpine and locked web dependencies. On a new host, `VerifForge-Next.cmd arithmetic-install --online` requests dependency downloads. The launcher checks the compiler, simulator, cocotb and suite before switching the installation pointer. Use **3** for the workspace release, simulator image, versions, free space and service status.

1. On first use, **7** installs the committed release from cache and **8** creates the default workspace. Skip both for an existing installation. For a different folder use **9**.
2. Choose **1** for saved work with database writes disabled. To create new studies select **2** and confirm. Pair the local browser with the private eight-digit code. A second pairing replaces the previous tab. Stop before changing mode.
3. For a new investigation choose **Truncated product**. Inspect the stimulus, timing and RTL. **Save draft** records the selection. **Run original** starts the actual simulation. **Full product** is also available as a standalone control.
4. Follow the first discrepancy to cycle 6. Unsigned 255 × 255 at cycle 4 produces 65,025 (0xFE01) two rising edges later. The truncated variant retains 1. The checker schedules mathematical products, drops in-flight results on reset and checks all 15 observations. A bubble can have arbitrary product bits while invalid. A reset requires zero and invalid. The captured waveform must agree with the observed pins at every edge.
5. Select **Review correction**. The reviewed configuration changes the variant from 2 to 0 without editing RTL. Review the saved original, configuration, identities, limits and proposed cases. **Authorize six checks** submits one durable job. Keep its entry in history if a response is lost. Reopen that entry before starting any other work.
6. Inspect the six cases and choose **Open report** on the original to return to the saved result. Compare original and corrected timing. A human can record a review decision against the verified report in an enabled workspace. That decision preserves the parent and does not apply changes to a source tree.
7. For both the original and case 2 choose **Replay exact stimulus** and **Confirm replay**. Compare each child with its own source. The first should reproduce the defect and the second the pass. A comparison between two configurations is a variant comparison.
8. Under **Evidence** prepare and download the selected attempt ZIP. Use **Verify local ZIP** with that same export. This sends the selected file to the paired loopback process for bounded inspection. The ZIP contains the manifest, experiment, text summary and six artifacts covering inputs, measurements, source, checker, contract and arithmetic trace. Download the measured VCD, sample CSV and repair JSON separately. A restored ZIP retains its original workspace ID.
9. **4** stops an idle workspace and **5** explicitly cancels and stops. Closing a browser or the menu alone leaves services running. Pair again after reopening. A grant expires in under eight hours. Use a fresh session if the remaining time cannot cover a job.

## What the result means

| Case | Variant | Cycles | Required observation |
| --- | --- | ---: | --- |
| Original reproduction | 2 | 15 | Same checked cycle-6 mismatch and signature |
| Candidate witness | 0 | 15 | 65,025 at cycle 6 |
| Operand neighbor | 0 | 15 | 64,770 at cycle 6 after toggling the low bit of A |
| Drain neighbor | 0 | 16 | No extra valid tail |
| Zero and maximum | 0 | 5 | Valid zero followed by 65,025 |
| Reset cancellation | 0 | 6 | No late product after reset |

Each run has a 30-second native limit and 10 MiB of artifact capacity. The six checks reserve 72 cycles, 60 MiB and up to 1,800 seconds. Execution status describes the run. The independent design verdict describes its measurements. The report validates the correction only under these checks if the original reproduces and all five candidate cases pass. A checked candidate discrepancy fails validation. Missing, expired, cancelled or inconsistent evidence cannot establish a fix. Physical shutdown and operational acceptance are separate from the immutable report.

## Recovery

The default workspace is under `%LOCALAPPDATA%\VerifForgeNext\Workspaces\Arithmetic studies`. Preserve the local database volume, installation records and evidence. Copying the folder alone is insufficient.

- Use **A** inside this menu to restart an idle API. If an operation was interrupted, use **R** to reconcile registered resources. Check ownership before attempting recovery. A cancelled or interrupted child is never silently retried.
- After stopping, **6** makes a verified backup. **T** restores that snapshot into a new folder and fresh cluster. Reopen with **1**, pair again and verify the saved report, replays and ZIPs. This local recovery procedure depends on the registered backup and compatible installed images.
- To change release, stop, back up, install and choose **U**. With a matching backup, **K** selects the previous compatible release. A different simulator may prevent exact replay and decisions. Retain the original installation for verification. Never downgrade a database in place.
- Commands also accept the `arithmetic-` prefix with `install`, `create`, `history`, `enable`, `status`, `stop`, `cancel-stop`, `restart-api`, `recover`, `backup`, `restore`, `use-installed` or `rollback`. Use `--workspace` for a selected folder and `--snapshot` for the registered restore source.
