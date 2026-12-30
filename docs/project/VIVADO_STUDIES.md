# Vivado studies

Group 13 separates three questions in the Windows Workbench.

| Question | Evidence and limit |
|---|---|
| What was captured previously? | Historical synthesis and routing summaries apply to the recorded design, tool and stage. Only a reviewed receipt and matching raw artifacts can support a completed import. |
| Does the local investigation flow work? | The public rehearsal exercises a small reset design in Verilator. Its vendor report examples are synthetic. All decisions refer to the rehearsal. |
| Is a specific FPGA change acceptable? | This requires independently reviewed design intent, exact source and constraint associations, installed tool and controller qualification, a witnessed defect, equivalent before/after stages, and explicit human approval. |

The reviewed target is Exercise3 for Nexys Video, part `xc7a200tsbg484-1`, with a 10 ns clock. Previously reported internal slack leaves the external interface, reset, crossings and functional obligations unresolved. Missing timing requirements remain visible.

Keep source designs, host paths, licensing details and private reports local. The rehearsal must work without a vendor install, licenses, hardware, network access to a provider, or an AI key. It must never authorize a vendor launch.

See the [existing adapter](VIVADO.md), [native application boundary](NATIVE_REPAIR_APPLICATION.md) and [Group 13 acceptance tracking](https://github.com/desanv01/VerifForge-Next/issues/8).
