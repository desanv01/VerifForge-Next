"""Independent Group 08 acceptance. No product imports, network, DB client or simulator.

Run SQL once as a trusted read-only observer. Keep the result (including private
receipts) in memory. Pass verify() that snapshot and a paired GET callback that
checks status, origin, no-store, lengths and download digest headers and returns
raw bytes for paths relative to /api/. No cookies, keys or private text are output.
The caller owns transport provenance and installed release and workspace pins.
"""
from __future__ import annotations

import argparse
import base64
import csv
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import stat
from uuid import UUID
import zipfile


TABLES = (
    "guided_slot", "guided_investigations", "guided_events", "guided_calls",
    "guided_proposals", "guided_runs", "guided_feedback", "campaigns", "experiments",
    "attempt_experiments", "attempts", "dispatches", "replay_links", "run_events",
    "findings", "evidence_exports",
)
# Include the entire small isolated database cohort, so an unlinked execution
# cannot disappear in an inner join. Keep arbitrary-precision result JSON intact.
PROJECTIONS = {
    "guided_calls": "to_jsonb(t) - 'owner_hash'",
    "guided_investigations": "to_jsonb(t) - 'slot'",
    "guided_runs": "to_jsonb(t) - 'round'",
    "guided_feedback": "to_jsonb(t) - 'kind'",
}
SQL = "SELECT json_build_object(" + ", ".join(
    f"'{name}', (SELECT coalesce(json_agg({PROJECTIONS.get(name, 't')}), '[]'::json) FROM public.{name} t)"
    for name in TABLES
) + ")"

ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT / "src/veriforge/rtl"
LIMIT = 10 * 1024 * 1024
PUBLIC = {"checker.py", "contract.json", "fifo.sv", "dump.vcd", "stimulus.json", "observed.json"}
FILES = PUBLIC | {"built.marker", "consumed.json", "environment.json", "execution.log",
                  "experiment.json", "job.json", "results.xml"}
QUESTION = "Does reset clear a nonempty FIFO when read and write are asserted together?"
GUIDED = "guided/investigations"
PORTS = dict(clk=1, reset=1, wr_en=1, rd_en=1, wr_data=8, rd_data=8, empty=1, full=1)
CONTRACT = "cf3c44875918a5543e8580294dbbe6bebb67fd7f7932d2c150a27221954af40d"


def require(condition, label):
    if not condition:
        raise ValueError(label)


def sha(raw):
    return sha256(raw).hexdigest()


def encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def digest(value):
    return sha(encode(value))


def parse(raw):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "duplicate JSON field")
        return obj

    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    encode(obj)  # refuse nonfinite values, including exponent overflow
    return obj


def exact(actual, expected, label):
    # Python equality alone equates 1, True and 1.0.
    require(encode(actual) == encode(expected), label)


def fields(row, keys):
    return {k: row[k] for k in keys.split()}


def one(rows, **where):
    matches = [r for r in rows if all(r[k] == v for k, v in where.items())]
    require(len(matches) == 1, "missing or duplicate binding for " + ", ".join(where))
    return matches[0]


def identifier(value):
    require(type(value) is str and str(UUID(value)) == value, "invalid identifier")
    return value


def program(seed, ops):
    require(type(seed) is int and 0 <= seed < 2**32, "seed")
    require(type(ops) is list and 4 <= len(ops) <= 12, "program length")
    inputs = []
    for cycle, row in enumerate(ops):
        require(type(row) is dict and set(row) == {"op", "reset", "read", "write", "value"}
                and row["op"] == "cycle" and all(type(row[k]) is bool for k in ("reset", "read", "write"))
                and type(row["value"]) is int and 0 <= row["value"] < 256, "typed input")
        inputs.append(dict(operation_index=cycle, **fields(row, "reset write read value")))
    require(inputs[0]["reset"], "missing initial reset")
    expected, occupancy = reference(inputs)
    resets = [i for i, row in enumerate(inputs) if i and occupancy[i - 1]
              and row["reset"] and row["read"] and row["write"]]
    require(resets and resets[0] < len(ops) - 1, "occupied simultaneous reset and subsequent observation")
    return inputs, expected, occupancy, len(resets)


def reference(inputs):
    """Depth four. Derive both acceptance decisions from the same pre-edge state."""
    queue, output = [], 0
    expected, occupancy = [], []
    for i, row in enumerate(inputs):
        read = row["read"] and 0 < len(queue) and not row["reset"]
        write = row["write"] and len(queue) < 4 and not row["reset"]
        if row["reset"]:
            queue, output = [], 0
        elif read:
            output = queue.pop(0)
        if write:
            queue.append(row["value"])
        occupancy.append(len(queue))
        expected.append(dict(cycle=i, operation_index=row["operation_index"], accepted_read=read,
                             accepted_write=write, data=output, empty=not queue, full=len(queue) == 4))
    return expected, occupancy


def waveform(raw, inputs, variant):
    """Walk each 5 ns phase of this Verilator build. Reject gaps, aliases and unknown pins."""
    require(0 < len(raw) <= 1 << 20, "VCD size")
    header, end, body = raw.decode("ascii").partition("$enddefinitions $end")
    lines = [line.strip() for line in header.splitlines() if line.strip()]
    require(end and lines[:2] == ["$version Generated by VerilatedVcd $end", "$timescale 1ps $end"],
            "VCD source or timescale")
    scope, symbols, widths = None, {}, {}
    for line in lines[2:]:
        parts = line.split()
        if parts[:2] == ["$scope", "module"]:
            require(scope is None and len(parts) == 4 and parts[3] == "$end"
                    and parts[2] in ("$rootio", "fifo") and parts[2] not in symbols, "VCD scope")
            scope = parts[2]
            symbols[scope] = {}
        elif line == "$upscope $end":
            require(scope is not None, "VCD scope closure")
            scope = None
        else:
            require(scope and parts[:2] == ["$var", "wire"] and len(parts) in (6, 7)
                    and parts[-1] == "$end", "VCD declaration")
            width, code, name = int(parts[2]), parts[3], parts[4]
            require(name not in symbols[scope] and code not in widths and width in (1, 8, 32)
                    and parts[5:-1] == ([] if width == 1 else [f"[{width - 1}:0]"]), "VCD identity")
            widths[code] = width
            symbols[scope][name] = code
    require(scope is None and set(symbols) == {"$rootio", "fifo"}
            and set(symbols["$rootio"]) == set(PORTS), "VCD port inventory")
    constants = dict(WIDTH=8, DEPTH=4, RESET_BUG=variant)
    for name, mapping in symbols.items():
        pins = PORTS if name == "$rootio" else PORTS | dict.fromkeys(constants, 32)
        require(all(k in mapping and widths[mapping[k]] == v for k, v in pins.items()), "VCD pin width")

    segments = re.split(r"(?m)^#", body)
    require(not segments.pop(0).strip(), "VCD initialization")
    count = 2 * len(inputs)
    if len(segments) == count + 1 and segments[-1].strip() == str(count * 5000):
        segments.pop()  # optional empty end marker
    require(len(segments) == count, "VCD sample count")
    state, measured = {}, []
    for tick, block in enumerate(segments):
        lines = block.splitlines()
        require(lines and lines[0] == str(tick * 5000), "VCD timing")
        updated = set()
        for line in filter(None, (s.strip() for s in lines[1:])):
            match = re.fullmatch(r"(?:b([01]+) |([01]))(\S+)", line)
            require(match is not None, "VCD value")
            vector, scalar, code = match.groups()
            bits = vector or scalar
            require(code not in updated and widths.get(code) == len(bits)
                    and bool(scalar) == (len(bits) == 1), "VCD duplicate or wrong width")
            updated.add(code)
            state[code] = int(bits, 2)
        require(state.keys() == widths.keys(), "VCD uninitialized signal")
        top, dut = ({k: state[v] for k, v in symbols[name].items()} for name in ("$rootio", "fifo"))
        require(all(top[k] == dut[k] for k in PORTS)
                and all(dut[k] == v for k, v in constants.items()), "VCD scope or variant mismatch")
        i, high = divmod(tick, 2)
        row = inputs[i]
        require((top["clk"], top["reset"], top["wr_en"], top["rd_en"], top["wr_data"])
                == (high, row["reset"], row["write"], row["read"], row["value"]), "VCD stimulus alignment")
        pins = dict(data=top["rd_data"], empty=bool(top["empty"]), full=bool(top["full"]))
        if high:
            measured.append(dict(cycle=i, **pins))
        elif i:
            require(dict(cycle=i - 1, **pins) == measured[-1], "VCD output changed between edges")
    return measured


def samples(inputs, expected, measured, observed):
    exact(observed, measured, "observed samples disagree with VCD")
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow("cycle operation_index reset write read value predicted_write_accepted "
                    "predicted_read_accepted expected_data observed_data expected_empty observed_empty "
                    "expected_full observed_full".split())
    trace, first = [], None
    for i, (row, want, got) in enumerate(zip(inputs, expected, observed, strict=True)):
        require(type(got["cycle"]) is int and got["cycle"] == i == row["operation_index"], "sample index")
        sample = dict(cycle=i, operation_index=i, write_accepted=want["accepted_write"],
                      read_accepted=want["accepted_read"])
        for pin in ("data", "empty", "full"):
            sample["expected_" + pin] = want[pin]
            sample["observed_" + pin] = got[pin]
            if first is None and want[pin] != got[pin]:
                first = dict(cycle=i, requirement="fifo." + pin, expected=want[pin], observed=got[pin])
        trace.append(sample)
        writer.writerow([i, i, row["reset"], row["write"], row["read"], row["value"],
                         *list(sample.values())[2:]])
    return trace, first, output.getvalue().encode()


# Pinned reviewed text. An updated renderer needs explicit requalification.
PROMPTS = (
    "63adb0c60759aad348ed0ad87d1fd61a4d51996a0cd35c25fc53b9a65eedc520",
    "bc4a7ce7f02f1215c41e117a0f31e1f82e5a7b9b4d23ec8d90af63dbfc7bd9c7",
)
SCHEMA = "bd287cba1e29f27bbbfad3ab66082d4b2596540077297fb8a44800b46cb3b5f4"
TARIFF = "deepseek-flash-2026-12-27-usd-v1"


def metering(raw, created):
    counters = fields(raw, "prompt_tokens completion_tokens total_tokens prompt_cache_hit_tokens "
                           "prompt_cache_miss_tokens")
    prompt, output, total, hit, miss = counters.values()
    require(all(type(v) is int and v >= 0 for v in counters.values())
            and 0 < prompt == hit + miss <= 8192 and 0 < output <= 1536 and total == prompt + output,
            "provider usage")
    cached = raw.get("prompt_tokens_details", {}).get("cached_tokens", hit)
    reasoning = raw.get("completion_tokens_details", {}).get("reasoning_tokens", 0)
    require(type(cached) is int and cached == hit and type(reasoning) is int and 0 <= reasoning <= output,
            "provider detail counters")
    stamp = datetime.fromtimestamp(created, timezone.utc)
    peak = stamp.weekday() < 5 and stamp.hour in (1, 2, 3, 6, 7, 8, 9)

    def usd(nano):
        return "0." + (f"{nano:09d}".rstrip("0") or "0")

    cost = 6 * hit + 300 * miss + 1200 * output
    return dict(**counters, known=True, overrun=False, tariff=TARIFF, invoice_usd=None,
                period="holiday_unverified" if peak else "off_peak", time_basis="provider_created_utc",
                peak_usd=usd(cost), off_peak_usd=usd(cost // 2), calculated_usd=None if peak else usd(cost // 2))


def proposal_plan(project, proposal):
    inputs, expected, occupancy, resets = program(proposal["seed"], proposal["operations"])
    plan = dict(schema_version="1", experiment_id="guided-" + identifier(proposal["id"]), fixture_id=project,
                contract_id="fifo-v1", target="fifo", objective_ids=["FIFO_BEHAVIOR"], seed=proposal["seed"],
                # The runner stores typed field order. JSONB key order is not a wire format.
                operations=[fields(row, "op reset write read value") for row in proposal["operations"]],
                parameters=dict(width=8, depth=4),
                budget=dict(max_cycles=100, wall_time_seconds=120.0, max_artifact_bytes=LIMIT))
    exact(proposal["occupancy"], occupancy, "projected occupancy")
    require(proposal["stimulus_sha256"] == digest(inputs) and proposal["plan_sha256"] == digest(plan),
            "proposal digest")
    return plan, inputs, expected, resets


def occupied_resets(proposal):
    """A new value or seed alone does not exercise a different reset condition."""
    inputs, _, occupancy, _ = program(proposal["seed"], proposal["operations"])
    return {occupancy[i - 1] for i in range(1, len(inputs) - 1)
            if occupancy[i - 1] and all(inputs[i][k] for k in ("reset", "write", "read"))}


def check_call(inv, call, proposal, feedback):
    number = 2 if feedback else 1
    require(call["state"] == "accepted" and not call["reason"]
            and call["invocation"] == call["round"] == proposal["round"] == number
            and inv["created_at"] <= call["created_at"] <= call["invoked_at"] < call["expires_at"] <= inv["expires_at"]
            and call["expires_at"] - call["created_at"] <= 300
            and call["invoked_at"] <= proposal["created_at"] < min(call["invoked_at"] + 100, inv["expires_at"])
            and proposal["call_id"] == call["id"] and proposal["origin"] == "model"
            and proposal["parent_id"] is None, "selection or grant")
    context = dict(question=QUESTION)
    if feedback:
        context.update(checked=feedback["data"], evidence=["E1"])
    require(call["feedback_id"] == (feedback and feedback["id"])
            and call["feedback_sha256"] == (feedback and feedback["sha256"]), "feedback binding")
    preview = call["preview"]
    payload = preview["payload"].encode()
    prompt = parse(payload)["messages"][0]["content"]
    user = encode(context)
    require(sha(prompt.encode()) == PROMPTS[number - 1] and len(payload) <= 7168
            and call["sha256"] == sha(payload), "request digest")
    model = "deepseek-flash"
    require(payload == encode(dict(model=model, stream=False, thinking={"type": "disabled"}, max_tokens=1536,
                                   response_format={"type": "json_object"},
                                   messages=[dict(role="system", content=prompt),
                                             dict(role="user", content=user.decode())])), "request body")
    exact(preview, dict(payload=payload.decode(), sha256=sha(payload), bytes=len(payload), model=model,
                        destination="https://api.deepseek.com/chat/completions", schema_sha256=SCHEMA,
                        prompt_sha256=PROMPTS[number - 1], context_sha256=sha(user),
                        reservation=dict(prompt_tokens=8192, completion_tokens=1536,
                                         peak_usd="0.0043008", tariff=TARIFF)), "request preview")
    receipt = call["receipt"]
    raw = base64.b64decode(receipt["entity_b64"], validate=True)
    require(0 < len(raw) <= 256 * 1024 and sha(raw) == call["response_sha256"], "response bytes")
    exact(receipt, dict(http_status=200, complete=True, reason="", mode=inv["mode"], request_sha256=sha(payload),
                        bytes=len(raw), entity_b64=receipt["entity_b64"], sha256=sha(raw)), "response receipt")
    obj = parse(raw)
    identity = {k: obj.get(k) for k in ("id", "created", "model", "system_fingerprint")}
    exact(call["identity"], identity, "response identity")
    require(identity["model"] in (model, "DeepSeek-V4.1-Flash-1214")
            and type(obj["created"]) is int and 0 < obj["created"] <= 2**32
            and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", obj["id"])
            and obj["id"].startswith("rehearsal-") == (inv["mode"] == "rehearsal")
            and (identity["system_fingerprint"] is None or
                 re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", identity["system_fingerprint"]))
            and obj["object"] == "chat.completion" and "error" not in obj
            and len(obj["choices"]) == 1, "provider identity or choice")
    choice = obj["choices"][0]
    msg = choice["message"]
    require(type(choice["index"]) is int and choice["index"] == 0 and choice["finish_reason"] == "stop"
            and msg["role"] == "assistant" and msg.get("refusal") is None and not msg.get("tool_calls")
            and not msg.get("reasoning_content") and not msg.keys() - {
                "role", "content", "reasoning_content", "refusal", "tool_calls"}, "assistant response")
    exact(parse(msg["content"].encode()), dict(wire_version="veriforge.planner-wire.v2", proposal=dict(
        kind="experiment", reason="", objective_ids=["FIFO_BEHAVIOR"], seed=proposal["seed"],
        operations=proposal["operations"])), "model reply changed")
    exact(call["usage"], metering(obj["usage"], obj["created"]), "usage projection")


def read_leaf(directory, name):
    path = directory / name
    meta = path.lstat()
    require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and meta.st_size <= LIMIT,
            "unsafe evidence file")
    return path.read_bytes()


def artifacts(http, evidence, attempt, plan, inputs, environment, variant):
    key, result = attempt["id"], attempt["result"]
    base = f"attempts/{key}/artifacts"
    refs = result["artifacts"]
    require(len(refs) == len(FILES) and {r["path"] for r in refs} == FILES
            and {r["artifact_id"] for r in refs} == {f"artifact-{i}" for i in range(len(refs))},
            "artifact inventory")
    exact(parse(http(base)), dict(attempt_id=key, items=[dict(r, downloadable=r["path"] in PUBLIC)
                                                         for r in refs]), "artifact projection")
    usage = result["usage"]
    require(usage["cycles"] == len(inputs) and 0 <= usage["wall_time_seconds"] <= 120
            and usage["artifact_bytes"] == sum(r["size_bytes"] for r in refs) < LIMIT, "native budget")
    files = {}
    if evidence is not None:
        directory = Path(evidence) / key
        require(not directory.is_symlink() and not directory.is_junction()
                and {p.name for p in directory.iterdir()} == FILES | {"result.json"}, "disk inventory")
        raw = read_leaf(directory, "result.json")
        exact(parse(raw), result, "disk result")
        require(len(raw) + usage["artifact_bytes"] <= LIMIT, "disk budget")
        files = {name: read_leaf(directory, name) for name in FILES}
        job = parse(files["job.json"])
        exact(job["parameters"], dict(WIDTH=8, DEPTH=4, RESET_BUG=variant), "job parameters")
        require(job["stimulus_sha256"] == digest(inputs) and job["sample_count"] == len(inputs)
                and files["environment.json"] == encode(environment)
                and files["built.marker"] == b"build completed; functional verdict pending"
                and files["results.xml"], "job or environment")
    for ref in refs:
        name = ref["path"]
        if name in PUBLIC:
            downloaded = http(f"{base}/{ref['artifact_id']}/download")
            require(files.setdefault(name, downloaded) == downloaded, "download differs from disk")
        if name in files:
            require(sha(files[name]) == ref["sha256"] and len(files[name]) == ref["size_bytes"],
                    "artifact bytes")
    expected = {
        "experiment.json": json.dumps(plan, indent=2).encode(), "stimulus.json": encode(inputs),
        "checker.py": (RTL / "oracle.py").read_bytes(), "fifo.sv": (ROOT / "targets/fifo/fifo.sv").read_bytes(),
        "consumed.json": encode(dict(stimulus_sha256=digest(inputs), stimulus_size=len(encode(inputs)),
                                     sample_count=len(inputs))),
        "environment.json": encode(environment),
    }
    for name, raw in expected.items():
        ref = one(refs, path=name)
        require(sha(raw) == ref["sha256"] and len(raw) == ref["size_bytes"], "input identity " + name)
    require(digest(parse(files["contract.json"])) == CONTRACT, "contract")
    return files, {r["path"]: r["sha256"] for r in refs}


def archive(raw, job, lineage, plan, files, outcome, facts):
    require(len(raw) == job["size_bytes"] <= LIMIT and sha(raw) == job["sha256"], "ZIP registration")
    names = {"manifest.json", "experiment.json", "REPORT.txt"} | {
        "artifacts/" + name for name in PUBLIC - {"dump.vcd"}}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        require(len(z.namelist()) == 8 and set(z.namelist()) == names
                and sum(x.file_size for x in z.infolist()) <= LIMIT and z.testzip() is None, "ZIP inventory or CRC")
        members = {k: z.read(k) for k in names}
    manifest = members.pop("manifest.json")
    for name in PUBLIC - {"dump.vcd"}:
        require(members["artifacts/" + name] == files[name], "ZIP artifact mismatch")
    require(sha(members["experiment.json"]) == facts["raw_plan_sha256"]
            and f"Attempt {lineage['attempt_id']}\nRunner {lineage['runner_attempt_id']}\n".encode()
            in members["REPORT.txt"] and outcome["verdict"].encode() in members["REPORT.txt"], "ZIP report")
    inventory = {k: dict(sha256=sha(v), size_bytes=len(v)) for k, v in members.items()}
    require(manifest == encode(dict(schema_version="fifo-studies.v1", adapter_id="rtl.fifo.v1",
                                    experiment=plan, lineage=lineage, members=inventory, **outcome, **facts)),
            "ZIP manifest or lineage")


def check_exports(sql, http, evidence, inv, events, proof, plan, files, outcome, facts):
    lineage = proof["lineage"]
    key = lineage["attempt_id"]
    jobs = [r for r in sql["evidence_exports"] if r["attempt_id"] == key]
    admissions = [r["payload"] for r in events if r["kind"] == "fifo.export.requested"]
    require(len(jobs) == len(admissions) and (jobs or inv["project_id"] == "fifo_correct"), "export count")
    projections = []
    for admission in reversed(admissions):
        export_id = identifier(admission["export_id"])
        job = one(jobs, id=export_id)
        require(job["status"] == "completed" and job["owner"] == "local" and not job["error_type"]
                and job["finished_at"] and job["started_at"] and job["sent_at"]
                and admission["attempt_id"] == key and admission["workspace_id"] == inv["workspace_id"]
                and admission["release_id"] == inv["release_id"]
                and admission["publication_sha256"] == digest(proof["publication"]), "export origin")
        projections.append(fields(job, "id attempt_id status error_type sha256 size_bytes"))
        raw = http(f"exports/{export_id}/download")
        if evidence is not None:
            directory = Path(evidence) / "exports" / export_id
            require(not directory.is_symlink() and not directory.is_junction()
                    and raw == read_leaf(directory, identifier(job["lease"]) + ".zip"), "disk ZIP")
        archive(raw, job, dict(lineage, workspace_id=inv["workspace_id"], export_id=export_id),
                plan, files, outcome, facts)
    require(len({j["id"] for j in projections}) == len(jobs), "duplicate export")
    exact(parse(http(f"attempts/{key}/exports")), dict(attempt_id=key, items=projections), "export projection")
    return projections


def replay_comparison(previous, key, verdict):
    same = "stimulus trace signature environment tools release source contract checker plan".split()
    return dict(first_id=previous, second_id=key, first_difference=None, exact_replay=True, reproduced=True,
                status="defect_reproduced" if verdict == "design_mismatch" else "pass_reproduced",
                **{"same_" + k: True for k in same})


def check_run(sql, http, inv, proposal, run, previous, evidence):
    plan, inputs, expected, resets = proposal_plan(inv["project_id"], proposal)
    pin = digest(plan)
    key, cid = identifier(run["attempt_id"]), identifier(run["campaign_id"])
    campaign = one(sql["campaigns"], id=cid)
    attempt = one(sql["attempts"], id=key, campaign_id=cid)
    experiment = one(sql["experiments"], campaign_id=cid)
    record = identifier(experiment["id"])
    one(sql["attempt_experiments"], campaign_id=cid, attempt_id=key, experiment_id=record)
    dispatch = one(sql["dispatches"], attempt_id=key)
    require(dispatch["sent_at"] and not dispatch["error"] and attempt["finished_at"] and attempt["heartbeat_at"]
            and identifier(attempt["lease"]) and run["proposal_id"] == proposal["id"]
            and run["kind"] == ("replay" if previous else "original"), "dispatch, lease or selection")
    require(campaign["owner"] == "local" and campaign["completion_policy"] == "single"
            and campaign["project_id"] == plan["fixture_id"] and campaign["contract_id"] == "fifo-v1"
            and campaign["adapter_id"] == experiment["adapter_id"] == "rtl.fifo.v1"
            and experiment["origin"] == ("replay" if previous else "manual")
            and experiment["ordinal"] == 1 and experiment["wire_id"] == plan["experiment_id"]
            and digest(campaign["plan"]) == digest(experiment["plan"]) == experiment["plan_hash"] == pin,
            "registered experiment")
    prefix = "campaigns/" + cid
    detail = parse(http(prefix))
    events = sorted((e for e in sql["run_events"] if e["campaign_id"] == cid), key=lambda e: e["sequence"])
    public = parse(http(prefix + "/events"))
    require(public["campaign_id"] == cid and [r["sequence"] for r in events] ==
            list(range(1, campaign["event_sequence"] + 1)), "event continuity")
    exact([fields(e, "kind sequence payload") for e in public["items"]],
          [fields(e, "kind sequence payload") for e in events], "HTTP events")

    def event(kind):
        return one(events, kind=kind)["payload"]

    steps = ("attempt.queued", "fifo.admitted", "guided.approved", "attempt.running",
             "attempt.checking", "attempt.completed", "fifo.published")
    require([r["kind"] for r in events if r["kind"] in steps] == list(steps)
            and all(event(k)["attempt_id"] == key for k in steps), "attempt event chain")
    exact(event("guided.approved"), dict(run, origin=proposal["origin"], plan_sha256=pin), "run approval")
    result = attempt["result"]
    require(re.fullmatch("attempt-[a-f0-9]{32}", result["attempt_id"])
            and result["experiment_id"] == plan["experiment_id"] and result["uncertainties"] == [],
            "runner identity")
    env = inv["feedback"]["proof"]["environment"] if inv["feedback"] else None
    if env is None:
        # Manual controls have no feedback. Read environment metadata from
        # their checked report and verify against SQL hashes and the local files.
        report = parse(http(f"{GUIDED}/{inv['id']}/report"))
        env = report["checked"][0]["proof"]["environment"]
    harness = {k: sha((RTL / file).read_bytes()) for k, file in (
        ("adapter_hash", "runner.py"), ("driver_hash", "sim_test.py"), ("runner_hash", "sim_job.py"))}
    tools = env["tools"]
    require(set(env) == {"release", "platform", "tools", *harness}
            and all(env[k] == v for k, v in harness.items()) and env["release"] == inv["release_id"]
            and env["platform"].startswith("Linux") and all(t["version"] for t in tools)
            and [t["name"] for t in tools] == ["verilator", "cocotb", "python", "gcc", "make"]
            and tools[0]["version"].startswith("Verilator 5.042 ") and tools[1]["version"] == "2.0.1"
            and tools[2]["version"].startswith("3.12."), "toolchain or harness")
    variant = int(inv["project_id"] == "fifo_reset_bug")
    files, hashes = artifacts(http, evidence, attempt, plan, inputs, env, variant)
    exact(experiment["contract_snapshot"], parse(files["contract.json"]), "contract snapshot")
    source = dict(source_file_hash=hashes["fifo.sv"], variant=variant)
    base_identity = dict(source_hash=digest(dict(source=hashes["fifo.sv"], variant=variant,
                                                parameters=plan["parameters"])),
                         checker_hash=hashes["checker.py"], contract_hash=CONTRACT, experiment_hash=pin)
    for row in (campaign, experiment):
        exact(row["identity"], base_identity, "immutable identity")
    identity = dict(base_identity, environment_hash=digest(env))
    measured = waveform(files["dump.vcd"], inputs, variant)
    trace, first, csv_bytes = samples(inputs, expected, measured, parse(files["observed.json"]))
    require(http(f"attempts/{key}/samples.csv") == csv_bytes, "CSV bytes")
    signature = None
    if first:
        sig = {"contract": CONTRACT, "checker": hashes["checker.py"], "requirement": "FIFO_BEHAVIOR",
               "class": first["requirement"]}
        signature = dict(requirement_id="FIFO_BEHAVIOR", failure_class=first["requirement"],
                         first_cycle=first["cycle"], expected=str(first["expected"]), observed=str(first["observed"]),
                         signature_hash=digest(sig))
    verdict = "design_mismatch" if first else "pass_within_scope"
    require(variant or first is None, "correct control did not pass")
    outcome = dict(execution_status="completed", verdict=verdict, trace=trace, failure_signature=signature,
                   requirement_coverage=["FIFO_BEHAVIOR"], identity=identity, tool_versions=tools)
    exact({k: result[k] for k in outcome}, outcome, "independent outcome")
    require(event("attempt.completed")["verdict"] == verdict and all(
        row["execution_status"] == "completed" and row["verdict"] == verdict
        for row in (attempt, campaign, detail)), "execution status or verdict")
    findings = [r for r in sql["findings"] if r["attempt_id"] == key]
    require(len(findings) == int(bool(first)), "finding count")
    if findings:
        require(findings[0]["campaign_id"] == cid, "finding origin")
        exact(findings[0]["data"], dict(status="observed", verdict=verdict, result=result, contract_id="fifo-v1",
                                        plan_hash=pin, experiment_record_id=record), "finding")
    consumed = dict(stimulus_size=len(encode(inputs)), stimulus_sha256=digest(inputs), sample_count=len(inputs))
    info = dict(**consumed, canonical_sha256=digest(inputs))
    facts = dict(**info, **source, consumed=consumed, environment=env, raw_plan_sha256=hashes["experiment.json"])
    frozen = dict(identity=base_identity, **harness, **source, **info)
    parent = previous_id = comparison = None
    if previous:
        original = previous["proof"]
        previous_id = original["lineage"]["attempt_id"]
        one(sql["replay_links"], campaign_id=cid, source_attempt_id=previous_id, owner="local")
        parent = dict(source_attempt_id=previous_id, publication_sha256=digest(original["publication"]))
        comparison = replay_comparison(previous_id, key, verdict)
        exact(parse(http(f"attempts/{previous_id}/compare/{key}")), comparison, "replay comparison")
        require(event("campaign.replay_requested")["source_attempt_id"] == previous_id
                and previous["data"]["first_difference"] == first and original["identity"] == identity
                and all(original["artifacts"][name] == hashes[name] for name in PUBLIC)
                and original["samples_sha256"] == sha(csv_bytes), "replay bytes or parent")
    else:
        exact(event("fifo.draft"), dict(schema="fifo-draft.v1", release_id=inv["release_id"], inputs=frozen),
              "draft receipt")
    lineage = dict(campaign_id=cid, experiment_record_id=record, attempt_id=key,
                   runner_attempt_id=result["attempt_id"], parent_attempt_id=previous_id)
    admission = event("fifo.admitted")
    exact(admission, dict(schema="fifo-admission.v1", workspace_id=inv["workspace_id"],
                          generation=admission["generation"], release_id=inv["release_id"], attempt_id=key,
                          experiment_record_id=record, inputs=frozen, parent=parent), "admission receipt")
    publication = dict(schema="fifo-publication.v1", attempt_id=key, experiment_record_id=record,
                       runner_attempt_id=result["attempt_id"], release_id=inv["release_id"],
                       result_sha256=digest(result), verified_sha256=digest(facts), inputs=frozen,
                       comparison=comparison)
    exact(event("fifo.published"), publication, "publication receipt")
    view = dict(id=cid, project_id=inv["project_id"], plan=plan, stimulus=inputs, expected=expected,
                source_attempt_id=previous_id, contract_snapshot=experiment["contract_snapshot"],
                comparison=comparison, release_id=inv["release_id"], evidence_unavailable=False, **frozen)
    exact({k: detail[k] for k in view}, view, "campaign projection")
    exact(fields(one(detail["attempts"]), "id experiment_record_id result execution_status verdict"),
          dict(id=key, experiment_record_id=record, result=result, execution_status="completed", verdict=verdict),
          "attempt projection")
    data = dict(operations=plan["operations"], coverage=dict(cycles=len(inputs), occupied_reset=resets),
                verdict=verdict, first_difference=first, execution_status="completed")
    proof = dict(lineage=lineage, admission=admission, publication=publication, plan_sha256=pin,
                 proposal_id=proposal["id"], identity=identity, signature=signature, environment=env,
                 samples_sha256=sha(csv_bytes), artifacts=hashes)
    exports = check_exports(sql, http, evidence, inv, events, proof, plan, files, outcome, facts)
    checked = dict(data=data, proof=proof)
    summary = dict(**lineage, verdict=verdict, first_difference=first, samples=len(trace), exports=exports,
                   stimulus_sha256=digest(inputs), samples_sha256=sha(csv_bytes), downloads=len(PUBLIC),
                   vcd_sha256=hashes["dump.vcd"], lease_sha256=sha(attempt["lease"].encode()))
    return dict(checked, sha256=digest(checked)), summary


def check_history(inv, calls, proposals, runs, feedback, events):
    """Reconstruct action digests separately from the HTTP timeline."""
    key = inv["id"]
    expected = []

    def add(kind, target, action=None, **body):
        pin = digest([action, None if action == "create" else key, dict(body, revision=len(expected))]) if action else None
        expected.append((kind, target, pin))

    def grant(i):
        call = calls[i]
        args = dict(round=i + 1, sha256=call["sha256"])
        if i:
            args.update(feedback_id=feedback["id"], feedback_sha256=feedback["sha256"])
        add("pending", call["id"], "calls", **args)
        for state in ("claimed", "invoked", "accepted"):
            add(state, call["id"])
        add("model", proposals[i]["id"])

    add("created", key, "create", question=inv["question"], project_id=inv["project_id"])
    first = proposals[0]
    if calls:
        grant(0)
    else:
        add("manual", first["id"], "revisions", parent_id=None, seed=first["seed"], operations=first["operations"])
    add("original", runs[0]["id"], "run", proposal_id=first["id"], plan_sha256=first["plan_sha256"])
    if calls:
        add("feedback", feedback["id"], "feedback", attempt_id=runs[0]["attempt_id"])
        grant(1)
        add("replay", runs[1]["id"], "replay", attempt_id=runs[0]["attempt_id"], plan_sha256=first["plan_sha256"])
    require(len(events) == len(expected), "history length")
    for index, (event, (kind, target, pin)) in enumerate(zip(events, expected, strict=True), 1):
        require(event["revision"] == index and event["kind"] == kind and event["object_id"] == target
                and event["request_hash"] == pin and bool(event["request_key"]) == bool(pin)
                and (kind == "replay" or inv["created_at"] <= event["created_at"] < inv["expires_at"]),
                "approval timeline " + kind)


def investigation(sql, http, key, mode, evidence, control):
    def children(table, order="id"):
        rows = [r for r in sql["guided_" + table] if r["investigation_id"] == key]
        return sorted(rows, key=lambda row: row[order])

    inv = one(sql["guided_investigations"], id=identifier(key))
    require(inv["mode"] == mode and re.fullmatch("sha256:[0-9a-f]{64}", inv["release_id"])
            and re.fullmatch("[0-9a-f]{40}", inv["app_release"]) and inv["workspace_id"] and inv["generation"]
            and 0 < inv["expires_at"] - inv["created_at"] <= 1800
            and inv["project_id"] == ("fifo_correct" if control else "fifo_reset_bug"), "workspace identity")
    proposals = children("proposals", "round")
    calls = children("calls", "round")
    runs = children("runs", "kind")
    events = children("events", "revision")
    saved = children("feedback")
    require((len(calls), len(proposals), len(runs), len(saved)) ==
            ((0, 1, 1, 0) if control else (2, 2, 2, 1)), "unexpected investigation effects")
    feedback = None if control else saved[0]
    check_history(inv, calls, proposals, runs, feedback, events)
    first = proposals[0]
    if control:
        require(first["origin"] == "manual" and first["parent_id"] is None and first["call_id"] is None
                and first["round"] == 1, "manual control")
    else:
        require(inv["question"] == QUESTION, "unapproved question")
        check_call(inv, calls[0], first, None)
        require(feedback["attempt_id"] == runs[0]["attempt_id"], "foreign feedback")
        check_call(inv, calls[1], proposals[1], feedback)
        proposal_plan(inv["project_id"], proposals[1])
        require(occupied_resets(proposals[1]) - occupied_resets(first)
                and proposals[1]["stimulus_sha256"] != first["stimulus_sha256"]
                and calls[0]["identity"]["id"] != calls[1]["identity"]["id"], "repeated response or stimulus")
    view = dict(inv, feedback=feedback, revision=len(events), proposals=proposals, runs=[],
                events=[fields(e, "kind object_id created_at revision") for e in events],
                calls=[{k: v for k, v in row.items() if k != "receipt"} for row in calls])
    proofs, summaries = [], []
    for run in runs:
        proof, summary = check_run(sql, http, view, first, run, proofs[0] if proofs else None, evidence)
        if not proofs and feedback:
            exact(fields(feedback, "data proof sha256"), proof, "saved feedback differs from original")
        proofs.append(proof)
        summaries.append(summary)
        view["runs"].append(dict(run, evidence_unavailable=False, execution_status="completed",
                                 verdict=proof["data"]["verdict"]))
    public = {k: v for k, v in view.items() if k not in {"question", "calls"}}
    public["calls"] = [fields(c, "id investigation_id round state generation sha256 feedback_id feedback_sha256 "
                                 "created_at expires_at invoked_at invocation usage identity response_sha256")
                       for c in calls]
    report = encode(dict(schema="guided-report.v1", investigation=public, checked=proofs))
    path = GUIDED + "/" + key
    require(http(path + "/report") == report, "public report bytes or private field")
    view.update(report_sha256=sha(report), report_size=len(report))
    exact(parse(http(path)), view, "investigation projection")
    return dict(id=key, report_sha256=sha(report), report_size=len(report), runs=summaries,
                reset_occupancies=[sorted(occupied_resets(p)) for p in proposals],
                feedback_sha256=feedback and feedback["sha256"], calls=[
                    fields(c, "id round sha256 response_sha256 usage identity") for c in calls],
                **fields(inv, "workspace_id generation release_id app_release"))


def verify(sql, http, investigation_id, control_id=None, *, mode, evidence=None):
    """Verify one original, one child and optional matched manual control, allowing unrelated drafts."""
    require(mode in ("live", "rehearsal"), "mode")
    exact(sql["guided_slot"], [dict(id=1, version=1, mode=mode)], "slot")
    count = 2 + int(control_id is not None)
    for table in ("campaigns", "attempts", "attempt_experiments", "experiments", "dispatches", "guided_runs"):
        require(len(sql[table]) == count, "unexpected execution in " + table)
    require(len(sql["guided_calls"]) == 2 and len(sql["replay_links"]) == 1
            and len(sql["guided_feedback"]) == 1, "unexpected calls, replays or feedback")
    for column in ("id", "campaign_id", "lease"):
        require(len({r[column] for r in sql["attempts"]}) == count, "reused " + column)
    require(len({r["result"]["attempt_id"] for r in sql["attempts"]}) == count, "reused runner")
    require(len({r["id"] for r in sql["experiments"]}) == count, "reused record")
    result = investigation(sql, http, investigation_id, mode, evidence, False)
    control = None
    if control_id is not None:
        control = investigation(sql, http, control_id, mode, evidence, True)
        require(control["runs"][0]["stimulus_sha256"] == result["runs"][0]["stimulus_sha256"]
                and all(control[k] == result[k] for k in ("workspace_id", "release_id", "app_release")),
                "unmatched manual control")
    return dict(mode=mode, disk_checked=evidence is not None, investigation=result, control=control)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--sql", action="store_true", help="print read-only PostgreSQL projection")
    group.add_argument("--packet", type=Path, help="private JSON with sql, responses (path to base64), "
                                                 "investigation_id, optional control_id and mode")
    parser.add_argument("--evidence", type=Path, help="workspace artifacts directory")
    args = parser.parse_args()
    if args.sql:
        print(SQL)
    else:
        packet = parse(args.packet.read_bytes())

        def http(path):
            return base64.b64decode(packet["responses"][path], validate=True)

        print(json.dumps(verify(packet["sql"], http, packet["investigation_id"], packet.get("control_id"),
                                mode=packet["mode"], evidence=args.evidence), sort_keys=True))


if __name__ == "__main__":
    main()
