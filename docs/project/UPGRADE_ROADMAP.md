# VerifForge Next upgrade roadmap

Engineering snapshot as of **1 December 2026 (Malaysia time)**. VerifForge Next continues the local engineering investigation workbench from the [original VerifForge revision](https://github.com/desanv01/VerifForge/tree/5453a5759af8d3529f2226ca9880f46eac618c18).

The first integration target is one supported current path from an exact design and requirement through a real experiment, independent verdict, replay, checked candidate, and workbench readback. Implementation, import, execution and repair each have distinct evidence. Historical demonstrations retain their original scope.

## Phase status

| Phase | Recorded progress and next gate |
| --- | --- |
| N0 · Successor baseline | Successor issue tracking and roadmap established. [PR13](https://github.com/desanv01/VerifForge-Next/pull/13) landed scoped KiCad lock handling. [PR14](https://github.com/desanv01/VerifForge-Next/pull/14) pinned seven evidence inputs to LF. |
| N1 · Preservation and restore | Preparation retained. Verify original writer exclusion and cold data boundaries, then qualify an isolated restore using the exact registry and schema. |
| N2 · Trusted runtime | One isolated [RQ FIFO run](https://github.com/desanv01/VerifForge-Next/issues/21) completed all 18 Verilator cycles. PostgreSQL recorded one claim and one completion, the independent checker passed, and the retained artifacts matched the durable result. Long-lived API service, populated adoption and concurrency remain open. |
| N3 · Planner feedback | One retained native FIFO experiment used a model proposal and independent checker, followed by a checked-feedback request whose proposed experiment remains unexecuted. Current runtime, cancellation and recovery remain open. |
| N4 · Workbench and evidence | [PR15](https://github.com/desanv01/VerifForge-Next/pull/15) added the pinned launch preflight. Isolated Chromium matched the compiled assets and exercised dark theme. A separate live FIFO cohort passed through PostgreSQL, RQ and the installed in-process API. Campaign, attempt, result and event history matched, and five artifact downloads rehashed against retained bytes. [Exact imports, connected browser checks and replay/export remain open.](https://github.com/desanv01/VerifForge-Next/issues/1) |
| N5 · RTL repair | The durable arithmetic original reproduced the cycle-6 mismatch, with 65025 expected and 1 observed. [One ordinary repair admission](https://github.com/desanv01/VerifForge-Next/issues/2#issuecomment-7255117826) reserved six cases and queued only the reproduction case. The job expired before dispatch. [Independent readback after expiry reconciliation](https://github.com/desanv01/VerifForge-Next/issues/2#issuecomment-7255616023) matched the retained original, the revoked lease, all six interrupted cases, both unsent outboxes and the interruption report. A second job completed the same reproduction once. After its deadline, the scoped interruption preserved that result and the earlier report, revoked the pending attempt lease, and left its dispatch unsent. The candidate, neighbor and regression cases, and final repair qualification remain open. |
| N6 · RISC-V and firmware | Retained four-case RISC-V and firmware/MMIO results. A locally built offline firmware image verified GCC 13.2, binutils 2.42 and exact installed inputs, then ran the fresh STATUS before/after cases. The pinned Spike and SoftFloat source trees are sealed for a standalone build. Standalone qualification and exact historical application imports remain open. |
| N7 · Vivado | Retained synthesis and routed characterization. [PR17](https://github.com/desanv01/VerifForge-Next/pull/17), [PR18](https://github.com/desanv01/VerifForge-Next/pull/18) and [PR19](https://github.com/desanv01/VerifForge-Next/pull/19) integrated grant reading, dispatch and claim enforcement, and historical source resolution. An isolated PostgreSQL 16 qualification verified duplicate dispatch locking, one enqueue, withdrawn and stale grant refusal, and preservation of the stored malformed ticket. The authoritative baseline, independent requirements and licensed native comparison remain open. |
| N8 · KiCad | Public backend lock fix is integrated. The Windows host verified nested Job limits and clean settlement for an inert holder and child. Native KiCad exports, configured checks, and independent part and mapping facts remain open. |
| N9 · Cross-domain consistency | [Fresh native firmware/MMIO cases and saved-program replays](https://github.com/desanv01/VerifForge-Next/issues/10#issuecomment-7255975491) reproduced the STATUS mismatch at cycle 95 and verified the one-line restoration across all nine MMIO transfers. Each replay matched its own parent program, raw observation and independent verdict. [PR34](https://github.com/desanv01/VerifForge-Next/pull/34) and [PR35](https://github.com/desanv01/VerifForge-Next/pull/35) added the scoped API admission and operator startup. An isolated installed-image check read the four retained local cases and 114 artifacts through in-memory SQLite, matched 21 downloads, and exercised two synthetic hosted proof routes. A fresh peer-only PostgreSQL 16 qualification committed one local investigation version and independently verified all 114 artifact hashes, 21 exact API downloads, three immutable-history refusals, and zero application execution links. The disposable resources settled. Workbench and export linkage remain open. Source-generation ancestry and physical authority are unresolved. |
| N10 · Lifecycle recovery | Inert probes verified host process and cgroup identity and the daemon’s stop and exit events. The first disposable recovery cohort held before publication. A fresh readback confirmed its durable baseline was unchanged and the idle broker bridge was retired with evidence preserved. The actual controlled fault, reconciliation, and recovery readback remain open. |
| N11 · Evaluation and release | [Seven exact frozen RTL replay pairs](https://github.com/desanv01/VerifForge-Next/issues/5#issuecomment-7253122343) verified three controls and four seeded failures. The two arithmetic replays matched all 15 observations and repeated the cycle-6 product and cycle-2 latency discrepancies. The FIFO empty-reset and AXI-Lite ordering cases remain unresolved. The nine cases, 54 plans and 144 coordinates remain frozen. Comparable budgets, measured results and release reproduction remain open. |
| N12 · Extensions | Analog and ASIC investigations are stretch work. Broader software and desktop adapters are deferred. |

The inherited Phase A source work closed nine implementation packets. Inherited Phase B retains four accepted, eight partial, two held and 18 planned tasks out of 32. Review and CI count separately from current operational qualification.

## Issue tracking

| Workstream | Successor issue | Inherited issue |
|---|---|---|
| Current evidence API and browser | [Track work](https://github.com/desanv01/VerifForge-Next/issues/1) | [VerifForge #2](https://github.com/desanv01/VerifForge/issues/2) |
| Arithmetic family adoption | [Track work](https://github.com/desanv01/VerifForge-Next/issues/2) | [VerifForge #3](https://github.com/desanv01/VerifForge/issues/3) |
| Cold restore and lifecycle recovery | [Track work](https://github.com/desanv01/VerifForge-Next/issues/3) | [VerifForge #5](https://github.com/desanv01/VerifForge/issues/5) |
| Planner and live feedback | [Track work](https://github.com/desanv01/VerifForge-Next/issues/4) | [VerifForge #6](https://github.com/desanv01/VerifForge/issues/6) |
| Evaluation, budgets and clean reproduction | [Track work](https://github.com/desanv01/VerifForge-Next/issues/5) | [VerifForge #7](https://github.com/desanv01/VerifForge/issues/7) |
| Four-case RISC-V application | [Track work](https://github.com/desanv01/VerifForge-Next/issues/6) | [VerifForge #10](https://github.com/desanv01/VerifForge/issues/10) |
| Firmware MMIO application | [Track work](https://github.com/desanv01/VerifForge-Next/issues/7) | [VerifForge #11](https://github.com/desanv01/VerifForge/issues/11) |
| Vivado requirements and checked candidate | [Track work](https://github.com/desanv01/VerifForge-Next/issues/8) | [VerifForge #12](https://github.com/desanv01/VerifForge/issues/12) |
| KiCad native export and exact facts | [Track work](https://github.com/desanv01/VerifForge-Next/issues/9) | [VerifForge #13](https://github.com/desanv01/VerifForge/issues/13) |
| Independent cross-domain correction | [Track work](https://github.com/desanv01/VerifForge-Next/issues/10) | [VerifForge #14](https://github.com/desanv01/VerifForge/issues/14) |
| AXI application and durable repair | [Track work](https://github.com/desanv01/VerifForge-Next/issues/11) | [VerifForge #16](https://github.com/desanv01/VerifForge/issues/16) |

## Delivery order

1. Qualify trusted role startup and current schema on an isolated empty target. Preserve and restore original data through a separate cold boundary before populated adoption.
2. Land independent fixes in parallel. Reconcile recorded evidence associations, qualify one durable RTL witness and candidate flow, advance bounded native Vivado and KiCad checks, and prepare independent cross-domain facts.
3. Verify the current workbench through real API and browser readback, exact imports, replay, exports and candidate reports. Settle owned resources.
4. Establish actual recovery behavior, comparable evaluation, release reproduction and supported claims. Analog and ASIC investigations remain stretch scope. Broader software and desktop adapters follow the primary engineering gates.

See the [implementation gameplan](IMPLEMENTATION_GAMEPLAN.md) for exit conditions and the [evidence guide](DEMO.md) for recorded results.

## Contributions

Keep finite changes in scoped pull requests and cite the relevant acceptance issue. Record the source revision, actual checks, evidence scope and remaining requirement. Reuse applicable prior results. Keep private configuration, credentials, databases and evidence outside public changes.
