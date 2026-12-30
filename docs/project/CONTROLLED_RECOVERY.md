# Controlled recovery on Windows

This acceptance contract covers one disposable FIFO worker loss, after a verified simulation and before the result transaction. It excludes previous workspaces, the historical archive, provider calls, broker coexistence and host or compiler interruption.

## Windows acceptance on 30 December 2026

The operator approved one interruption, one reconciliation and one replacement separately. [Issue #3](https://github.com/desanv01/VerifForge-Next/issues/3) tracks the installed results. The [Linux control](https://github.com/desanv01/VerifForge-Next/actions/runs/52549086943) exercises an uninterrupted job. The Windows run supplies the worker-loss evidence.

| Stage | Verified result |
| --- | --- |
| Control | On release `78fc8ad`, the independent checker found the first empty-flag mismatch at cycle 14 of 18 samples. Expected 1, observed 0. |
| Interruption | The controller interrupted one disposable worker after checking and before publication. Two live samples showed an advancing heartbeat. The controller verified the worker identity again and correlated signal 9 with exit 137. The job had no accepted result. |
| Reconciliation | After more than 300 seconds without a heartbeat, the controller rotated the lease once and rejected stale claim, heartbeat and finalization attempts. All 14 unpublished files moved to private quarantine with their original digests. |
| Replacement | A readiness timeout left the case unchanged. After fresh checks one new campaign reproduced the control trace and failure signature. The drill has exactly one publication. The original remains interrupted without a verdict. |
| Reopen | SQL, waveform, filesystem, HTTP and Chromium checks agreed. The sealed report, six downloadable artifacts, CSV and eight-member ZIP matched across history and a separate read-only restore. |
| Rollback | A different read-only database restored the pre-run snapshot. All 29 table digests matched that baseline. It had no attempts or exports. All owned services stopped. |

A verified recovery preserves the design finding. The FIFO defect is still present. This exercise does not establish recovery after loss of a broker, database, host or provider.

### Reading the earlier release

Install the reviewed reader from [PR #106](https://github.com/desanv01/VerifForge-Next/pull/106) with **7**. Use **1** to inspect history or **6** to restore the registered snapshot to a fresh folder. Keep the original installation and snapshot. The compatibility check binds the exact earlier controller to the registered reader and restricts the change to the two reviewed controller files. New execution requires its own matching release and control.

The first restore stopped on a PostgreSQL 16 formatting difference in the partial unique index `recovery_one_publication`. The reader verifies the raw schema fingerprint before recognizing exactly two equivalent renderings of that predicate. A changed column, literal, key order or predicate still fails. The accepted copy matched all 648 logical definitions, all 29 table digests, 39 files and nine HTTP downloads. A refused copy stays outside the Workbench. Keep it separate for diagnosis.

## What must be independently observable

| Stage | Required evidence |
| --- | --- |
| Clean control | A separate cluster runs the directed reset defect without interruption. The first mismatch is empty at zero-based cycle 14. Preserve all 18 samples. |
| Original | One typed attempt, one running claim, current worker and lease, acknowledged transport, a committed checking event and 14 verified local files. No published result. |
| Loss | One authorized signal to the bound worker container. Correlate its process tree, engine events, exit state, SQL heartbeat and broker residue before cleanup. |
| Settlement | Exclude writers. Respect the normal 300-second stale interval. Rotate the targeted lease once. Preserve the original attempt and its unpublished bytes under separate custody. |
| Replacement | One separately authorized new campaign. Require the same inputs and checked observations as the control, one publication and one finding. A replacement has a recovery parent. Exact replay still requires a published source. |
| History | Deny access to unpublished output. Read the registered result, downloads and report over ordinary HTTP and compare an independent, history-only restore. |

A timeout, an empty queue or exit 137 alone cannot prove the fault. Unknown effects require inspection. Never resend an uncertain signal, replay an abandoned queue, force an old attempt back to queued or publish uncommitted files.

## Operator decisions

The launcher must identify an exact fresh workspace and independently check the local engine before accepting any scoped decision. Approving the original study leaves dispatch held. Interruption, reconciliation and replacement each have a separate decision. Keep the console open. Use explicit stop controls and verify retirement. A closed tab says nothing about the worker.

Only the local host controller may exercise these actions. A paired browser cannot issue a process signal. Keep local diagnostic records private and publish only sanitized acceptance summaries.

## Using the installed application

Start the Windows launcher and choose **C · Controlled recovery**. Use one dedicated local folder per study under the displayed Recovery studies directory. The controller refuses unrelated profiles, existing destination folders, inherited execution authorization and network installation. Choose **7** to install the reviewed offline release. A missing cached image or an unknown Docker Desktop engine is a hold.

1. Choose **8** for a fresh control and **2** to enable its five roles. Pair the loopback Workbench using the launcher code. Review the 18-cycle input, pinned sources and environment, then confirm **Run control** once. The run should complete with one checked FIFO empty-flag mismatch at cycle 14. Use **S** to seal the report. Inspect the trace and downloads before using **4** to stop. Reopen with **1** for read-only evidence.
2. Choose **9** for a different new drill. The controller requires the stopped control and captures a verified cold baseline. Enable, pair, then confirm **Queue original** to store the held request. It has no broker delivery yet. **3** inspects the live target, including the exact worker, queue, generation, lease fingerprint, planned job and current resources. Check all five roles and the empty evidence slot.
3. Only with separate **F1** permission, use **F** and enter the exact displayed confirmation. If the confirmation is declined, use the held view to cancel or inspect. Never approve a changed target. During execution the controller verifies two matching live observations with an advancing heartbeat at the prepublication checkpoint. It spends the signal intent before the one allowed command. The evidence window is 25 seconds. A missed window cannot publish the original.
4. Inspect the loss before any reconciliation. The database keeps the original running until the normal stale interval passes. Reopen history to inspect the pending case, then stop history. The old broker and RPC storage remain isolated. Inspect again when database time is more than 300 seconds past the final heartbeat. Confirm the original job and immutable receipts. Only after separate **R1** approval, choose **R** to rotate the lease, check the old claim and preserve all 14 unpublished files in private quarantine. The original has no design verdict. Inspect the reconciled history and stop it.
5. Enable again for a clean generation. Inspect the replacement target and receipt chain. Only after separate **R2** approval, choose **A**, then pair and confirm **Run replacement** in the Workbench. Inspect the result and confirm **Prepare evidence ZIP** once. Seal with **S**, compare the published result with the control, and verify report, CSV, files and ZIP. Stop before using **5** to back up and **6** to restore to a third fresh folder. A restore permits history only. Check the new database identity and the same hashes before closing every session.

The exact actions are available through `scripts/veriforge.py` with the `recovery-` prefix. Installation uses `install`. Use `--workspace` with `control`, `drill`, `enable`, `observe`, `inspect`, `arm`, `reconcile`, `authorize`, `seal`, `history`, `stop`, `backup` and `restore`. Restore also requires `--snapshot`. The three decisions reject JSON mode. The operator can supply the displayed, target-bound answer through standard input after independent approval. Knowing a confirmation string does not establish permission.

## If something changes

- Losing a tab or response gives no permission to retry. Re-pair and inspect. Compare the case version, decision journal, campaign events, active job and matching files. A signal without a matching daemon record is inconclusive.
- **Stop** withdraws access to uncertain work, preserving the database and evidence. It cannot turn an incomplete operation into a valid result. Do not force a worker stop or purge a queue on a timeout. Retain any unresolved ownership records and inspect them before proceeding.
- The published result, source, checker, SQL associations and evidence bytes must agree. A missing or changed receipt, damaged export, stale session or unverified restore blocks acceptance. Quarantine is never a download source.
- If rollback is required, retain the failed workspace and select a separate verified restore of the baseline for read-only comparison. Never overwrite the source or run a replacement from a restore.

The Linux CI control is an uninterrupted execution against PostgreSQL, Valkey, RQ and Verilator. Its rollback probe commits no campaign. Synthetic tests exercise races, stale decisions, altered evidence and simulated failures. Only a separately authorized installed exercise can establish real worker interruption and recovery.
