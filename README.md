# VerifForge Next

A local engineering workbench for checking hardware and firmware behavior. Turn a suspected failure or a design change into a bounded experiment, compare the result against an independent checker, and save the evidence needed to reproduce it.

[Get started](#get-started) · [Project status](#project-status) · [Roadmap](docs/project/UPGRADE_ROADMAP.md) · [Technical docs](docs/project/README.md)

[![CI](https://github.com/desanv01/VerifForge-Next/actions/workflows/ci.yml/badge.svg)](https://github.com/desanv01/VerifForge-Next/actions/workflows/ci.yml)
[![License: AGPL-3.0-only](https://img.shields.io/badge/license-AGPL--3.0--only-0d9488)](LICENSE)

## How it works

1. **Bind the inputs.** Choose a curated configuration and record its source revision, contract, checker and exact stimulus or program.
2. **Run a bounded experiment.** Use a directed test or a validated model proposal. Trusted adapters enforce the supported tool, input and resource limits.
3. **Check what happened.** Compare observations with the independent checker. Record execution status, first divergence and the scoped design verdict separately.
4. **Replay or compare.** Open the saved evidence, reproduce a result from its exact inputs, or check a candidate against the same contract, checker and regressions.

![Investigation flow from typed proposals through bounded tool execution and independent checking to retained evidence.](docs/assets/veriforge/investigation-flow.svg)

## Project status

**Review a FIFO experiment on Windows.** Choose **G** in `VerifForge-Next.cmd` for [Guided FIFO studies](docs/project/GUIDED_FIFO.md). Compare a typed proposal with your edits, authorize an exact cycle plan and use checked results to review a second proposal. Local manual runs and replays require no provider key.

**Investigate ignored byte strobes on Windows.** Choose **X** in `VerifForge-Next.cmd` for [AXI-Lite studies](docs/project/AXI_LITE_STUDIES.md). Follow the write and read handshakes, compare byte lanes at cycle 7, and check a reviewed correction against seven cases. The workspace keeps its own database, evidence and replay history.

**Investigate a multiplier on Windows.** Open `VerifForge-Next.cmd`, choose **A** and follow [Arithmetic studies](docs/project/ARITHMETIC_STUDIES.md). Reproduce the cycle-6 truncation, review a full-width configuration, run six checks and compare exact replays. The installed workflow uses a local worker and an independent checker. The recorded reader’s access approval is now **P**.

**Run a fresh FIFO study on Windows.** Open `VerifForge-Next.cmd`, choose **F** and follow the [FIFO studies guide](docs/project/FIFO_STUDIES.md). Edit a directed input, run the correct or seeded reset variant with Verilator, inspect the independent cycle check, replay the saved stimulus and verify the selected evidence ZIP. The execution workspace has its own storage and an explicit history-only mode. No model key is required.

The [daily Windows Workbench](docs/project/DAILY_WORKBENCH.md) opens recorded investigations in a persistent local workspace. Compare the original STATUS write with its correction, search for a register address and inspect the restored replay’s own 248-byte program. With the separately reviewed FIFO recording enrolled, inspect all 18 sampled cycles and download the original stimulus. A public checkout includes no private recordings. New execution remains a separate development workflow.

| Area | Evidence and current boundary |
| --- | --- |
| RTL and planner | A durable FIFO case completed through PostgreSQL and RQ with an independent checker verdict. A stock local API visit verified campaign creation, queued readback and the durable unsent outbox. The recorded planner chain ran one 17-cycle FIFO proposal and requested a 13-cycle follow-up that remains unexecuted. All six inert repair infrastructure rehearsals passed. For the separate installed multiplier workflow, see [Arithmetic studies](docs/project/ARITHMETIC_STUDIES.md). [Planner chain](docs/evidence/planner/2026-11-05/README.md) |
| RISC-V and firmware | Native firmware STATUS runs reproduced the seeded mismatch, verified the restoration, and matched two saved-program replays to their own parents. One reviewed cohort passed local PostgreSQL and API readback. Standalone Spike remains open. [PostgreSQL qualification](https://github.com/desanv01/VerifForge-Next/pull/37) |
| Vivado and KiCad | Retained Vivado synthesis and routed characterization, and verified a scoped Vivado admission and registration cycle in PostgreSQL. Requirements-backed licensed comparison and complete native KiCad exports remain open. [Vivado qualification](https://github.com/desanv01/VerifForge-Next/pull/32) · [KiCad lock handling](https://github.com/desanv01/VerifForge-Next/pull/13) |
| Workbench and cross-domain checks | Connected Chromium rendered the 18-cycle FIFO trace, opened the terminal event by keyboard and downloaded the exact stimulus. All eight browser responses matched the owner-side audit and the isolated scope retired. The reviewed STATUS view and optional portable ZIP route are merged. Two installed, read-only PostgreSQL ZIP requests matched 17 exact evidence members. Connected Chromium also rendered all four STATUS cases, downloaded the exact recorded diff, and verified review revocation with an unchanged PostgreSQL snapshot. A separate native browser download matched the selected STATUS report’s 17-member portable ZIP and verified foreign-ID and expired-approval refusals. [FIFO trace fix](https://github.com/desanv01/VerifForge-Next/pull/40) · [STATUS view](https://github.com/desanv01/VerifForge-Next/pull/39) · [Portable export](https://github.com/desanv01/VerifForge-Next/pull/41) |
| Evaluation and replay | A fresh four-cycle FIFO warm replay passed the independent checker and matched the cold waveform. The empty starting artifact mount and five distinct final files were verified, and the scope was removed. The transient artifact peak, comparable calibration budgets, and formal scoring remain open. [Evaluation roadmap](docs/project/UPGRADE_ROADMAP.md#phase-status) |

The [support matrix](docs/project/SUPPORT_MATRIX.md) describes supported configurations and the separate Import, Execute and Repair gates. The [recorded examples](docs/project/DEMO.md) explain what each result establishes.

## Get started

### Recorded investigations on Windows

Open **VerifForge-Next.cmd** to install once, select a workspace and pair a browser. Daily Open reuses the approved installation and PostgreSQL storage. No model key or simulator is required for these reads. A public clone starts without private evidence. See [setup, reconnect and backup](docs/project/DAILY_WORKBENCH.md).

### Development and execution

To inspect results without installing tools, start with the [recorded examples](docs/project/DEMO.md). For local development, install Git, Docker with Compose v2, and Node.js 24 with npm. Use Linux containers on Windows.

```sh
git clone https://github.com/desanv01/VerifForge-Next.git
cd VerifForge-Next
docker build -t veriforge-rtl:dev -f infra/rtl/Dockerfile .
docker compose up -d --build
docker compose ps -a
```

Start the workbench in a second terminal from the repository root.

```sh
cd apps/web
npm ci
npm run dev
```

Open the [workbench](http://127.0.0.1:5173) and check [API health](http://127.0.0.1:18000/api/health). Curated deterministic FIFO development needs no model key. The [runtime guide](docs/project/LOCAL_RUNTIME.md) covers migrations, logs and `docker compose stop`. The [RTL toolchain guide](docs/project/RTL_TOOLCHAIN.md) covers direct execution and replay. Use the [configuration example](.env.example) and keep credentials in ignored local files.

## Repository layout

| Path | Contents |
| --- | --- |
| [`apps/web/`](apps/web/) | React and TypeScript investigation workbench |
| [`src/veriforge/`](src/veriforge/) | Python contracts, FastAPI, planner, worker coordination, checkers and domain adapters |
| [`targets/`](targets/) | Curated RTL, RISC-V, firmware, Vivado and KiCad inputs |
| [`infra/`](infra/) · [`migrations/`](migrations/) | Reproducible tool images and database schema revisions |
| [`tests/`](tests/) · [`docs/evidence/`](docs/evidence/) | Automated checks and source-linked historical engineering evidence |

## Contributing and license

Open a [successor issue](https://github.com/desanv01/VerifForge-Next/issues) with the configuration, expected behavior, exact stimulus and tool versions. See [contributing](CONTRIBUTING.md), [security](SECURITY.md) and [source provenance](docs/project/PROVENANCE.md).

First-party code is [AGPL-3.0-only](LICENSE), copyright © 2026 Desan Vasu. Upstream components retain their licenses and notices. The [original VerifForge revision](https://github.com/desanv01/VerifForge/tree/5453a5759af8d3529f2226ca9880f46eac618c18) records the source this project continues.
