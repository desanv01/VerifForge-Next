# Guided FIFO studies on Windows

Use **G** in `VerifForge-Next.cmd` for one tightly scoped experiment. Check whether reset empties a nonempty 8-bit, depth-four FIFO when read and write are both asserted. A provider can suggest cycle inputs. The local reference model and native tool evidence determine the result. A mismatch is evidence about the selected design and stimulus, never a general proof.

## Choose a workspace

Start the local Docker Desktop Linux engine. Use **G → 7** to install the reviewed Git revision. An offline install requires the pinned local images and web dependencies. Online installation explicitly downloads dependencies. **8** creates a new workspace, **9** chooses an existing one. For rehearsal, choose a separate new folder, answer yes to the rehearsal question and look for the synthetic provider label. The mode is fixed at creation. The default folder is `%LOCALAPPDATA%\VerifForgeNext\Workspaces\Guided FIFO studies`.

- **1** opens read-only history. **2** enables the local queue, worker and simulator and permits exports. Choose **4** to stop before switching. **3** reports the release, role states, simulator and free space.
- Use the loopback URL shown by the launcher, normally port 18008. Enter the eight-digit pairing code from that console. Re-pair after restarting the API. Pairing a new tab invalidates the previous tab.
- A live profile can work without a key. Pick **Correct FIFO** or **Reset while occupied**, inspect the source and contract and choose **Enter cycles manually**. Provider availability never authorizes an execution.
- The Guided profile has its own registered PostgreSQL cluster, policy, private authority ledger and evidence directory. Its native worker and simulator use the same FIFO interface as **F**. Older profiles remain separately installed. A compatible checkout is required to use the pinned sender.

## Follow the evidence

1. Select **New investigation**, **Reset while occupied** and the preset reset question. Save it to start a review window of at most 30 minutes, capped by the launch session. For a different question use a separate local investigation. The two-request qualification permits only the preset wording.
2. Review the data selection and preview the exact UTF-8 text, size and request digest. **Decline** creates no request. **Request proposal 1** records a one-use grant. It expires within five minutes and is tied to this launch, workspace, release and request.
3. In **G → M**, match the request ID and digest to the browser. Rehearsal returns a fixed local fixture. With explicit data and spending authority for live use, review the actual request, confirm it and supply a key only in the protected Windows console. Leave at least 100 seconds on the grant. Empty input declines. Never put a key in a command, environment file, screenshot, support request or transcript.
4. Review the suggested grid and predicted occupancy. Save edits as a new revision. Check the differences before deciding. For acceptance, select the unchanged first proposal, open its execution review and approve that exact version. No other click, model response or saved edit starts a tool run.
5. Follow the queue and real events. A completed simulation can have a design mismatch. A failed build, timeout, missing evidence or interrupted job leaves the question unresolved. Inspect the first divergence, paired input and output pins, sampled CSV and waveform. Download the selected report. Prepare the ZIP, save it and verify it against the selected export.
6. Save checked feedback. Preview the second request and check the first input rows, status, verdict, coverage and first difference. Authorize it separately through **G → M**. A valid second proposal changes pre-reset occupancy. It stays unexecuted. A refusal, duplicate or inconclusive receipt is recorded as such.
7. Use **Replay exact stimulus** and confirm the child run. This action needs the simulator and no model grant. Compare the parent and child stimulus, checker, contract, environment, findings and waveform. Download both ZIPs and the current report. A report is a snapshot. A later replay changes the snapshot and its digest.

## Deterministic control

The rehearsal uses six rising edges. Check output after each edge. A read at empty or write at full is rejected according to the pre-edge state. Reset takes priority. The independent model holds read data between accepted reads.

| Edge | Reset | Read | Write | Byte | Expected occupancy |
|---:|---:|---:|---:|---:|---:|
| 0 | 1 | 0 | 0 | 0 | 0 |
| 1 | 0 | 0 | 1 | 42 | 1 |
| 2 | 0 | 0 | 0 | 0 | 1 |
| 3 | 1 | 1 | 1 | 99 | 0 |
| 4 | 0 | 0 | 0 | 0 | 0 |
| 5 | 0 | 1 | 0 | 0 | 0 |

The reviewed reset variant should first disagree on `fifo.empty` at edge 3, expected true and observed false. The correct control should pass this vector. The second rehearsal proposal writes 73 on edge 2 to increase pre-reset occupancy. A real provider may return a different valid sequence or no usable sequence. Never label this scripted vector as a paid result.

## Data and cost controls

The foreground sender allows only [DeepSeek Flash](https://api-docs.deepseek.com/quick_start/pricing/) at `https://api.deepseek.com/chat/completions`. It requests `deepseek-flash`, JSON output, disabled thinking and no stream. No credentials go to an API service, job, evidence export or report. The data renderer sends the reviewed question, neutral FIFO facts, bounds and response schema. Only round two adds the verified rows and bounded feedback. Local labels, IDs, source, logs, waveform and machine information stay private. External processing can include [provider caching](https://api-docs.deepseek.com/guides/kv_cache/).

Two requests maximum across live workspaces under this authorization. No automatic retries. Each reserves 8,192 input and 1,536 output tokens. Each body is at most 7,168 bytes. The local peak reservation is USD 0.0043008 per request, USD 0.0086016 total, below the USD 0.01 admission ceiling. Billing is controlled by the provider. Review the current tariff before authorizing live use. Measured cache-hit, miss and output counts determine the estimate. Missing, inconsistent or over-budget usage prevents further sending. Unknown cost is never zero.

## Recovery and release changes

- Refresh to resolve a missing browser acknowledgment. Review the saved investigation before taking another action. Cancel pending work from the investigation. After a possible send, cancellation cannot recover a charge. Treat an uncertain effect as spent until independently reconciled.
- **M** checks for a staged private receipt first. If recovery is available this action submits only the saved receipt to the local owner. It makes no new provider request. A late response can be retained without executing a proposal. Do not delete reservation files to reopen the budget.
- **4** drains when idle. **5** cancels and stops. **R** reconciles interrupted setup or stops a broken session. Reopen history first. Missing or altered evidence must be investigated before relying on a report. Retain quarantined bytes separately.
- **6** makes a sealed snapshot with logical database digests and a hashed file inventory. Keep it private. It can include reviewed questions and provider responses. **T** restores into a new physical cluster and folder. The clone is history-only. It never inherits a live send grant.
- After a verified current backup use **U** to select a compatible installed release or **K** to roll back. Stop first. A different schema policy requires a separate migration. Keep the original workspace and all release images until verification completes.

## Validation boundary

[Issue #4](https://github.com/desanv01/VerifForge-Next/issues/4) tracks qualification. The Linux job uses a scripted response in a networkless container and real PostgreSQL, Valkey, RQ and Verilator. The standalone observer in `scripts/check_guided_fifo.py` joins read-only SQL with ordinary paired HTTP, VCD, artifacts and archives. Never upload its private input. Live acceptance additionally requires two actual authorized responses, metering, independent inspection and a verified installed session.
