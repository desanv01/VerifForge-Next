# Firmware MMIO studies

[Issue 99](https://github.com/desanv01/VerifForge-Next/issues/99) tracks this installed acceptance contract. The study is a fixed hardware and firmware investigation. It has its own workspace and source identities. The [recorded reader](DAILY_WORKBENCH.md) keeps its separate four-case history. [Issue 7](https://github.com/desanv01/VerifForge-Next/issues/7) still requires the authentic historical 285-file producer bundle.

## What failed

In the faulty header both STATUS and DATA address `0x40000008`. The program writes `0x55667788` there. The independent assembly probe reads STATUS at `0x40000004` and gets zero. The one-line restoration corrects the STATUS definition. The reviewed contract, probe, RAM driver, core and native peripheral remain fixed.

Compare by **intended transfer**. Bus sequence counts all accepted operations including instruction fetches. MMIO index counts peripheral transfers. Retirement order counts completed instructions. These indices and the cycle numbers start at zero.

| Operation | Bad sequence / cycle | Corrected sequence / cycle | Register effect |
| --- | --- | --- | --- |
| CONTROL write, read | 15 / 53, 17 / 58 | 15 / 53, 17 / 58 | Write and read `0x11223344` |
| STATUS write | 31 / 95 | 29 / 90 | Wrong DATA write versus correct STATUS write |
| STATUS probe | 37 / 115 | 34 / 107 | Zero versus `0x55667788` |
| DATA write, byte change, read | Not reached | 41 / 130, 45 / 141, 47 / 146 | Change lane 1 of `0xAABBCCDD` to `0x11`, read `0xAABB11DD` |
| SCRATCH write, read | Not reached | 55 / 169, 58 / 177 | Write and read `0x13579BDF` |
| RAM completion store | 53 / 164 | 71 / 216 | Return 2 or 1, retire one cycle later |

The reviewed one-hart RV32I/ILP32 configuration holds reset low through cycle 4. RAM starts at `0x80000000`, also the ELF entry point. The completion mailbox is `0x8000FF00`. An accepted write and its retirement are different observations. Compare the bad store at PC `0x800000A0` with the corrected store at `0x80000098`. The MMIO checker uses the independent native-bus contract. Spike does not model this peripheral.

## Two approvals

1. Reproduce a control and the original faulty header. Require 55 retirements in 218 cycles for the control and the exact STATUS discrepancy with 39 retirements in 166 cycles for the original.
2. Inspect the diff. A separate validation approval authorizes recompiled original, corrected candidate, saved original, recompiled candidate and saved candidate. Each replay points to the actual parent attempt. Control and restored program bytes may match while the case identities differ.

Require fresh HDL execution in each case. Saved replay uses verified objects, ELF, flat image, map, disassembly and ELF headers without running the firmware compiler or binutils. Recompilation starts with clean scratch. Exact comparisons include the stored program and complete raw retirement and bus observations. A timeout, damaged artifact or failed build cannot qualify a repair. Human review is separate from execution and never overwrites project files.

## Delivery checks

Verify the installed source and tool receipts, ordinary API path, persisted grants, raw traces and report membership. Match saved files to the database, HTTP responses and browser downloads. Confirm history-only denial, lost-acknowledgement recovery, interruption, compatible rollback and a cold restore in a separate cluster. Preserve the previous workspaces. Require a real Linux run and an installed check from merged main before closing the live issue.
