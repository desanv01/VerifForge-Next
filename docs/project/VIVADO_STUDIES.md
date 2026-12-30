# Vivado studies

Group 13 separates three questions in the Windows Workbench.

| Question | Evidence and limit |
|---|---|
| What was captured previously? | Historical synthesis and routing summaries apply to the recorded design, tool and stage. Only a reviewed receipt and matching raw artifacts can support a completed import. |
| Does the local investigation flow work? | The public rehearsal exercises a small reset design in Verilator. Its vendor report examples are synthetic. All decisions refer to the rehearsal. |
| Is a specific FPGA change acceptable? | This requires independently reviewed design intent, exact source and constraint associations, installed tool and controller qualification, a witnessed defect, equivalent before/after stages, and explicit human approval. |

The reviewed target is Exercise3 for Nexys Video, part `xc7a200tsbg484-1`, with a 10 ns clock. Previously reported internal slack leaves the external interface, reset, crossings and functional obligations unresolved. Missing timing requirements remain visible.

Keep source designs, host paths, licensing details and private reports local. The rehearsal must work without a vendor install, licenses, hardware, network access to a provider, or an AI key. It must never authorize a vendor launch.

## Use the installed study

1. In the Windows launcher choose **D · Vivado studies**. Use **7** for a reviewed release, **8** for an empty workspace or **9** to select an existing one. Keep the default offline install. Choose **1** to open saved evidence without compute, or **2** to enable only the public Verilator exercise. Pair in the opened tab with the temporary code from the launcher.
2. Inspect the Exercise3 reference. A local summary indicates a prior review. Opening this page does not rehash private files or probe a license. Native approval is unavailable.
3. Choose **Public rehearsal**, inspect the two fixed sources, then take a pre-run backup while stopped. Reopen the rehearsal, approve and confirm the original. Check the 12 samples against the reset rule. The original has wrong outputs at edges 1 and 5. Authorize the candidate separately. It should clear both mismatches. Each approval admits one side only.
4. Compare functional traces and each synthetic vendor stage separately. Inspect the events, raw members and hashes. Save the current report and ZIP before deciding. A decision on the candidate covers this control alone. It creates a new report and ZIP while retaining the pre-decision files. Verify and download them from Evidence.
5. Choose **4** when idle, then **6** for a cold backup. Use **T** with a registered backup and a different, nonexistent destination. The restore exposes read-only history. Check both cases, case IDs and ZIP hashes. For rollback restore the pre-run snapshot into a separate directory. Retain the populated study.
6. A disconnected tab, expired grant or unconfirmed response does not authorize another delivery. Reopen history and reconcile the request and attempt IDs. Cancel a live public job only through its own workflow. A held attempt prevents another launch. Retain it and use a fresh study for a separately authorized control. The launcher can fence a retired generation through **R**. It never replays an uncertain effect.

## Evidence and limits

The launcher pins its controller and installed images. A separate PostgreSQL schema extension stores grants, events, attempts, decisions, requests and bounded file bodies. Publication and terminal state commit together. Reads recheck membership, hashes, parent data, report semantics and ZIP contents. Use the paired loopback API at `/api/vivado/readiness` and `/api/vivado/studies/{id}`. The same study exposes `/attempts/{id}`, `/events`, `/requests/{key}`, `/files/{id}`, `/report` and `/exports/{id}`. The only mutations are approval, cancellation, verification and decision for the fixed public exercise. No endpoint accepts a path, program, Tcl or vendor grant.

The Windows query controller in `scripts/vivado/query.py` is separate from the public worker. It cannot run from the Workbench. Only an independently verified, short-lived local grant for the pinned query on an isolated host may admit it. A missing or extra process, nonzero exit, wrong image, changed installation or inconclusive cleanup invalidates qualification. An observed part query cannot establish synthesis entitlement. Simulation, synthesis, routing and any hardware access remain separate.

CI runs the public control under Linux with a read-only simulator, PostgreSQL, Valkey, RQ and paired HTTP checks. Vendor topology, entitlement, licensing cleanup, live interruption, board timing and actual candidate acceptance are outside that proof.

See the [existing adapter](VIVADO.md), [native application boundary](NATIVE_REPAIR_APPLICATION.md) and [Group 13 acceptance tracking](https://github.com/desanv01/VerifForge-Next/issues/8).
