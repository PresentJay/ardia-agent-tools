#!/usr/bin/env python3
"""Measure isolated Codex turns and named Ardia checks on synthetic loopback pages."""
from argparse import ArgumentParser, Namespace
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import agent_transport_benchmark as bench

MODEL, EFFORT, TIMEOUT = "gpt-6.2-astra", "low", 90
NAME = "release-watch"
READ_GUIDE = bench.model_instructions("cli", False, compact_cli=True)
CHECK_GUIDE = (
    f"For a request to run the saved check, call `ardia-agent-tools check-run {NAME}` once. "
    "Use the returned status and changes. For unread, return only the unread page labels.\n"
    + bench.INSTRUCTIONS.split("\n", 1)[1].replace("files other than the assigned guide", "local files")
)
SCRIPT = Path(__file__).resolve()
SLOT = "ARDIA_REUSE_BENCH_SLOT"
TOOL_TYPES = {"commandExecution", "mcpToolCall", "dynamicToolCall", "fileChange", "webSearch",
              "collabAgentToolCall", "imageView", "imageGeneration"}
TOKEN_KEYS = dict(inputTokens="input_tokens", cachedInputTokens="cached_input_tokens",
                  outputTokens="output_tokens", reasoningOutputTokens="reasoning_output_tokens",
                  cacheWriteInputTokens="cache_write_input_tokens")


def run_check_proxy(argv):
    # Saved checks additionally verify the final URL inside the same Ardia batch.
    if argv in (["check-run", NAME], ["check-save", NAME]):
        operation = argv[0]
        payload = sys.stdin.buffer.read(100_001) if operation == "check-save" else None
        if payload is not None:
            try:
                if not bench.inspect_plan(json.loads(payload)):
                    raise ValueError
            except ValueError:
                bench.emit("cli_rejected")
                return 2
        bench.emit("check_in", operation=operation)
        proc = subprocess.run([str(bench.PRODUCT_CLI), *argv], input=payload,
                              stdout=subprocess.PIPE)
        bench.emit("check_out", code=proc.returncode)
        sys.stdout.buffer.write(proc.stdout)
        return proc.returncode
    if Path(sys.argv[0]).name != "ardia":
        return bench.cli_proxy(argv)
    if argv[-1:] == ["close"] or len(argv) < 9:
        return bench.native_proxy(argv)
    try:
        if json.loads(argv[-2]) != ["get", "url"]:
            return bench.native_proxy(argv)
        steps = [json.loads(arg) for arg in argv[8:]]
        state = Path(os.environ["XDG_STATE_HOME"]) / "ardia-workflow"
        label = bench.url_label(steps[0][1])
        if (argv[:2] != ["browse", "--session"] or argv[3:8] !=
                ["--pin-tab", "--no-changes", "batch", "--bail", "--json"]
                or not re.fullmatch(r"aw-[a-f0-9]{16}", argv[2]) or not (state / argv[2]).is_file()
                or len(steps) != 5 or not label or steps[0][0] != "open"
                or not all(len(s) == 3 and s[:2] == ["get", "text"] for s in steps[1:3])
                or steps[-1] != ["close"]):
            raise ValueError
    except (ValueError, TypeError, IndexError):
        bench.emit("native_rejected")
        return 2
    key = os.getpid()
    bench.emit("native_start", key=key, action="batch", page=label)
    proc = subprocess.run([os.environ["ARDIA_BENCH_NATIVE"], *argv], stdout=subprocess.PIPE)
    background = closed = None
    if not proc.returncode:
        try:
            rows = json.loads(proc.stdout)
            background = rows[0]["result"]["background"] is True
            closed = rows[-1]["result"]["closed"] is True
        except (IndexError, KeyError, TypeError, ValueError):
            pass
    bench.emit("native_end", key=key, action="batch", page=label, code=proc.returncode,
               background=background, closed=closed)
    sys.stdout.buffer.write(proc.stdout)
    return proc.returncode


class Stopped(Exception):
    """An allowlisted diagnostic that is safe to write to the report."""


def group_exists(pid):
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    return True


class AppServer:
    def __init__(self, work, env, flags, label):
        self.label = label
        self.started = time.monotonic()
        self.proc = subprocess.Popen(
            ["codex", "app-server", "--stdio", *flags], cwd=work,
            env=dict(env, RUST_LOG=bench.diagnostics.LOG), start_new_session=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.watcher = selectors.DefaultSelector()
        self.tails = {pipe: bytearray() for pipe in (self.proc.stdout, self.proc.stderr)}
        for pipe in self.tails:
            os.set_blocking(pipe.fileno(), False)
            self.watcher.register(pipe, selectors.EVENT_READ)
        self.serial = 0
        self.diags, self.samples, self.previous_turns = [], [], set()
        self.inbox = []
        self.thread = None
        self.usage_total = {}

    def send(self, method, params=None, reply=True):
        self.serial += 1
        msg = {"method": method, **({"params": params} if params is not None else {})}
        if reply:
            msg["id"] = self.serial
        self.proc.stdin.write(json.dumps(msg).encode() + b"\n")
        self.proc.stdin.flush()
        return self.serial

    def resource(self):
        try:
            result = subprocess.run(["ps", "-o", "time=,rss=", "-p", str(self.proc.pid)],
                                    capture_output=True, text=True, timeout=1)
            cpu, rss = result.stdout.strip().split()
            seconds = 0.0
            for part in cpu.split(":"):
                seconds = 60 * seconds + float(part)
            return {"cpu_s": seconds, "rss_kib": int(rss)}
        except (ValueError, OSError, subprocess.SubprocessError):
            return {}

    def pump(self, deadline, started):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise Stopped("timeout")
        for key, _ in self.watcher.select(min(remaining, .25)):
            pipe = key.fileobj
            for line in bench.output_lines(self.watcher, pipe, self.tails[pipe], deadline):
                now = time.monotonic()
                if pipe is self.proc.stderr:
                    observed = bench.diagnostics.event(line, bench.ms(started, now))
                    if observed:
                        self.diags.append(observed)
                    if ((observed and observed.get("http_status") == 429)
                            or bench.rate_limit_warning(line, self.started, now, time.time())):
                        raise Stopped("http_429")
                else:
                    try:
                        message = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(message, dict):
                        self.inbox.append(message)
        if self.proc.poll() is not None and not self.inbox:
            raise Stopped("app_server_exited")
        sample = self.resource()
        if sample:
            self.samples.append(sample)

    def rpc(self, method, params, deadline, started):
        ident = self.send(method, params)
        while True:
            for i, message in enumerate(self.inbox):
                if message.get("id") == ident:
                    self.inbox.pop(i)
                    if "error" in message:
                        raise Stopped(method.replace("/", "_") + "_rejected")
                    return message["result"]
            self.pump(deadline, started)

    def boot(self, work, guide, deadline, started):
        boot_started = time.monotonic()
        self.rpc("initialize", {"clientInfo": {"name": "ardia-local-benchmark", "version": "1"},
                                "capabilities": {"experimentalApi": True}}, deadline, started)
        self.send("initialized", reply=False)
        ready = time.monotonic()
        reply = self.rpc("thread/start", {
            "cwd": str(work), "model": MODEL, "approvalPolicy": "never",
            "sandbox": "danger-full-access", "developerInstructions": guide, "ephemeral": True,
            "allowProviderModelFallback": False,
        }, deadline, started)
        thread = reply["thread"]
        if (thread.get("ephemeral") is not True or thread.get("path") is not None
                or reply.get("model") != MODEL or reply.get("reasoningEffort") != EFFORT
                or reply.get("approvalPolicy") != "never"
                or reply.get("sandbox", {}).get("type") != "dangerFullAccess"):
            raise Stopped("app_configuration_mismatch")
        self.thread = thread["id"]
        return {"initialize_ms": bench.ms(boot_started, ready),
                "thread_ready_ms": bench.ms(started, time.monotonic()), "ephemeral_confirmed": True,
                "model_effort_permissions_confirmed": True}

    def turn(self, text, started):
        deadline = started + TIMEOUT
        dispatched = time.monotonic()
        reply = self.rpc("turn/start", {"threadId": self.thread, "effort": EFFORT,
                                      "input": [{"type": "text", "text": text, "text_elements": []}]},
                         deadline, started)
        turn = reply["turn"]["id"]
        new_turn = turn not in self.previous_turns
        reused = bool(self.previous_turns)
        self.previous_turns.add(turn)
        answer, tools, token_events = None, {}, 0
        completion = None
        while completion is None:
            if not self.inbox:
                self.pump(deadline, started)
            if not self.inbox:
                continue
            message = self.inbox.pop(0)
            method, data = message.get("method"), message.get("params", {})
            if method == "error":
                error = data.get("error", {}).get("codexErrorInfo", {})
                if isinstance(error, dict) and any(isinstance(v, dict) and v.get("httpStatusCode") == 429
                                                   for v in error.values()):
                    raise Stopped("http_429")
            if data.get("threadId") != self.thread:
                continue
            if method == "turn/completed" and data["turn"]["id"] == turn:
                completion = data["turn"]["status"]
            elif data.get("turnId") == turn:
                if method == "thread/tokenUsage/updated":
                    self.turn_usage = data["tokenUsage"]["total"]
                    token_events += 1
                if method in ("item/started", "item/completed"):
                    item = data["item"]
                    kind = item["type"]
                    if kind == "agentMessage" and method == "item/completed":
                        answer = item.get("text")
                    if kind in TOOL_TYPES:
                        route = "other"
                        if kind == "commandExecution":
                            command = item.get("command", "")
                            route = bench.command_route(command)
                            if re.search(fr"\bardia-agent-tools\s+check-run\s+{NAME}\b", command):
                                route = "named_check"
                        tools[item["id"]] = route
        # Some safe stderr events may arrive after the separate stdout pipe announces completion.
        drain = min(deadline, time.monotonic() + .035)
        try:
            self.pump(drain, started)
        except Stopped as exc:
            if str(exc) != "timeout":
                raise
        delta = {}
        if token_events:
            delta = {name: self.turn_usage[key] - self.usage_total.get(key, 0)
                     for key, name in TOKEN_KEYS.items() if type(self.turn_usage.get(key)) is int}
            delta["uncached_input_tokens"] = delta["input_tokens"] - delta["cached_input_tokens"]
            self.usage_total = self.turn_usage
        return answer, {"turn_dispatch_ms": bench.ms(started, dispatched),
                        "process_reused": reused, "thread_reused": reused, "new_turn": new_turn,
                        "codex_turns_completed": int(completion == "completed"),
                        "tool_calls": len(tools), "routes": list(tools.values()), "tokens": delta,
                        "token_events": token_events}

    def diagnostics(self):
        for item in self.diags:
            if item.get("phase") in {"startup_prewarm_total", "startup_prewarm_resolve"}:
                requests = bench.diagnostics.websocket_sampling(self.diags)
                break
        else:
            requests = bench.diagnostics.websocket_sampling(
                [{"event": "startup_phase", "phase": "startup_prewarm_resolve"}, *self.diags])
        complete = sum(r["completed_ms"] is not None for r in requests)
        connects = [item for item in self.diags if item["event"] == "websocket_connect"]
        return {"codex_diagnostics": self.diags.copy(), "websocket_sampling": requests,
                "websocket_connect_events": len(connects) if self.diags else None,
                "provider_model_requests": len(requests) if requests else None,
                "provider_model_requests_completed": complete if requests else None}

    def close(self):
        started = time.monotonic()
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=.5)
        except subprocess.TimeoutExpired:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait()
        if group_exists(self.proc.pid):
            os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc.stdout.close()
        self.proc.stderr.close()
        self.watcher.close()
        return {"app": self.label, "shutdown_ms": bench.ms(started, time.monotonic()),
                "process_reaped": self.proc.poll() is not None,
                "process_group_remaining": group_exists(self.proc.pid)}


def structured(answer):
    if isinstance(answer, str):
        try:
            return json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", answer.strip()))
        except ValueError:
            pass
    return answer


class Experiment:
    def __init__(self, root, fixture, rows, direct_only):
        self.root, self.fixture, self.rows = root, fixture, rows
        self.stop = None
        self.native = shutil.which("ardia")
        if not self.native:
            raise Stopped("ardia_not_found")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("ORCA_", "ARDIA_BENCH_"))
                    and k not in {"CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_TOOL_CALL_ID"}}
        self.env.update(ARDIA_BENCH_NATIVE=self.native, ARDIA_BENCH_COMPACT_PLAN="1")
        (root / "bin" / "cli").mkdir(parents=True)
        for name in ("ardia", "ardia-agent-tools"):
            (root / "bin" / "cli" / name).symlink_to(SCRIPT)
        self.env["ARDIA_BENCH_BIN"] = str(root / "bin")
        self.wrapped = dict(self.env, PATH=str(root / "bin" / "cli") + os.pathsep + self.env["PATH"])
        clean = root / "clean"
        clean.mkdir()
        preflight = time.monotonic()
        if not direct_only:
            configured = json.loads(subprocess.check_output(
                ["codex", "mcp", "list", "--json", *bench.config_args("cli", [], [])],
                cwd=clean, env=self.env, stderr=subprocess.DEVNULL, timeout=20))
            disabled = sorted(row["name"] for row in configured)
            exposed, _ = bench.inventory(clean, bench.config_args("cli", disabled, []), self.env)
            self.excluded = sorted({s["path"] for s in exposed})
            self.flags = [*bench.config_args("cli", disabled, self.excluded), "-c",
                          f'model_reasoning_effort="{EFFORT}"', "-c", "shell_environment_policy.inherit=all",
                          "-c", "allow_login_shell=false", "-c", "analytics.enabled=false"]
            skills, servers = bench.inventory(clean, self.flags, self.env, list_mcp=True)
            if skills or servers:
                raise Stopped("unexpected_app_exposure")
        self.write({"kind": "manifest", "codex": None if direct_only else bench.version(["codex", "--version"]),
                    "ardia_cli": bench.version([self.native, "--version"]), "ardia_app": bench.ardia_app_version(),
                    "model": MODEL, "effort": EFFORT, "timeout_s": TIMEOUT, "enabled_skills": None if direct_only else len(skills),
                    "mcp_servers_with_tools": None if direct_only else len(servers), "preflight_ms": bench.ms(preflight, time.monotonic())})
        serve = fixture.serve

        def observed(request):
            key, _, path = request.path.lstrip("/").partition("/")
            if (key in fixture.datasets and path in {"release-0", "release-1"}
                    and request.headers.get("Sec-Fetch-Dest") == "document"
                    and request.headers.get("Sec-Fetch-Mode") == "navigate"):
                with fixture.timeline.open("a") as stream:
                    stream.write(json.dumps({"event": "http_navigation", "ts": time.monotonic(),
                                             "page": "left" if path == "release-0" else "right"}) + "\n")
            return serve(request)

        fixture.serve = observed

    def write(self, row):
        self.rows.write(json.dumps(row) + "\n")
        print(*(row.get(key, "") for key in ("kind", "arm", "phase", "pair", "status", "verified_ms", "failures")), flush=True)

    def zone(self, label):
        d = self.root / label
        d.mkdir()
        return d, dict(self.wrapped, **{SLOT: str(d / "slot.json")}, XDG_STATE_HOME=str(d / "state"))

    def cleanup(self, zone):
        leftover = list((zone / "state" / "ardia-workflow").glob("aw-*"))
        for task in leftover:
            try:
                result = subprocess.run([self.native, "browse", "--session", task.name, "--pin-tab", "close"],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
                if not result.returncode:
                    task.unlink(missing_ok=True)
            except (OSError, subprocess.SubprocessError):
                pass
        return len(leftover), sum(p.exists() for p in leftover)

    def trial(self, group, arm, phase, pair, slot, dataset, zone, env, apps, guide=None, payload=None):
        modeled = arm in {"app_fresh", "app_reuse"}
        if modeled and self.stop:
            return self.write({"kind": group, "arm": arm, "phase": phase, "pair": pair, "slot": slot,
                               "status": "not_run", "reason": self.stop})
        fixture = self.fixture
        urls = fixture.urls(dataset, 2)
        trail = zone / "trace"
        trail.write_text("")
        (zone / "slot.json").write_text(json.dumps({"ARDIA_BENCH_TRACE": str(trail),
                                                   "ARDIA_BENCH_URLS": json.dumps(urls)}))
        fixture.timeline = trail
        before, front = fixture.hits.copy(), bench.front_app()
        failures, traces, app = [], {}, None
        if arm == "app_reuse" and arm in apps:
            app = apps[arm]
        prior = app.resource() if app else {}
        answer = None
        started = time.monotonic()
        try:
            if modeled:
                if app:
                    app.diags.clear()
                    app.samples.clear()
                else:
                    app = AppServer(zone, env, self.flags, group + "_" + arm)
                    if arm == "app_reuse":
                        apps[arm] = app
                    traces.update(app.boot(zone, guide, started + TIMEOUT, started))
                text = (bench.prompt("compare", urls) if group == "A"
                        else bench.prompt("unchanged", urls))
                answer, details = app.turn(text, started)
                traces.update(details)
            else:
                command = ["ardia-agent-tools", "check-save" if phase == "save" else "check-run", NAME]
                lines, code, timeout, measures, started, _ = bench.sample_run(
                    command, zone, env, TIMEOUT, json.dumps(payload) if payload is not None else "")
                answer = structured("".join(line for _, line in lines))
                traces.update(measures, provider_model_requests=0, provider_model_requests_completed=0,
                              codex_turns_completed=0, tool_calls=0,
                              tokens={name: 0 for name in (*TOKEN_KEYS.values(), "uncached_input_tokens")},
                              model_observation="direct_local_cli_no_codex_process")
                if timeout or code:
                    failures.append("timeout" if timeout else "cli_failed")
        except (Stopped, BrokenPipeError) as exc:
            reason = str(exc) if isinstance(exc, Stopped) else "app_stdio_closed"
            failures.append(reason)
            self.stop = reason
        if app:
            traces.update(app.diagnostics())
            end = app.resource()
            traces["app_root_cpu_s"] = round(end["cpu_s"] - prior.get("cpu_s", 0), 4) if end else None
            traces["app_root_peak_rss_kib"] = max(
                (s["rss_kib"] for s in [prior, *app.samples, end] if s), default=None)
            traces["app_root_idle_rss_before_kib"] = prior.get("rss_kib")
        if phase == "save":
            exact = answer == {"status": "saved", "name": NAME} and before == fixture.hits
            visit_evidence = {}
        else:
            expected = fixture.expected(dataset, "compare" if group == "A" else phase)
            parsed = structured(answer)
            if group == "B" and not modeled and isinstance(parsed, dict):
                full = parsed
                parsed = {k: full.get(k) for k in ("status", "changes", "unread")}
                unread = full.get("unread")
                parsed["unread"] = sorted(unread) if isinstance(unread, dict) else None
                exact = (full.get("name") == NAME and full.get("sources") == dict(zip(("left", "right"), urls))
                         and (phase != "baseline" or full.get("observed") == fixture.expected(dataset, "compare"))
                         and (phase != "redirect" or isinstance(unread, dict)
                              and unread.get("left") == {"error": "unexpected_location"}))
            else:
                exact = True
            exact = exact and bench.grade("compare" if group == "A" else phase, parsed, expected) is None
            if group == "B":
                store = zone / "state" / "ardia-workflow" / "checks" / (NAME + ".json")
                saved = json.loads(store.read_text())["baseline"] if store.exists() else None
                check_version = {"baseline": 0, "unchanged": 0, "changed": 1, "redirect": 1, "recovery": 2}[phase]
                wanted = dict(zip(("left", "right"), (fixture.records(dataset)[0],
                                                     fixture.datasets[dataset][1][check_version])))
                traces["stored_baseline_exact"] = saved == wanted
                if not traces["stored_baseline_exact"]:
                    failures.append("stored_baseline_invalid")
                if isinstance(parsed, dict) and parsed.get("status") in {
                    "baseline_created", "unchanged", "changed", "incomplete"
                }:
                    traces["check_verdict"] = parsed["status"]
                if isinstance(parsed, dict) and isinstance(parsed.get("changes"), list):
                    traces["change_count"] = len(parsed["changes"])
            visit_evidence, visit_error = fixture.footprint(dataset, before, 2, redirect=phase == "redirect")
            if visit_error or visit_evidence["extra_document_visits"]:
                failures.append(visit_error or "extra_visits")
        if not exact:
            failures.append("answer_invalid")
        timing = bench.side_trace(trail, started, time.monotonic())
        events = timing.pop("events")
        batches = [e for e in events if e["event"] == "native_end" and e["action"] == "batch"]
        adapter = [e for e in events if e["event"] == ("cli_plan_in" if group == "A" else "check_in")]
        expected_route = "cli_plan" if group == "A" else "named_check"
        assigned = len(adapter) == 1 and (group != "A" or (
            adapter[0].get("input_format") == "page_args" and adapter[0].get("plan")))
        if (not assigned or (modeled and traces.get("routes") != [expected_route])
                or any(e["event"].endswith("_rejected") for e in events)):
            failures.append("route_deviation")
        tracked = len(list((zone / "state" / "ardia-workflow").glob("aw-*")))
        closed = phase == "save" or (len(batches) == 2 and {e["page"] for e in batches} == {"left", "right"}
                                    and all(e["background"] and e["closed"] for e in batches))
        if tracked or not closed:
            failures.append("owned_tabs_unverified")
        if modeled and (not traces.get("new_turn") or traces.get("codex_turns_completed") != 1):
            failures.append("turn_unverified")
        timing["verified_ms"] = bench.ms(started, time.monotonic())
        if app and (arm == "app_fresh" or self.stop):
            self.write({"kind": "shutdown", **app.close()})
            apps.pop(arm, None)
        tracked, remaining = self.cleanup(zone)
        after_front = bench.front_app()
        focus = None if front is None or after_front is None else front != after_front
        if focus or remaining:
            failures.append("foreground_changed" if focus else "cleanup_failed")
            self.stop = failures[-1]
        self.write({"kind": group, "arm": arm, "phase": phase, "pair": pair, "slot": slot,
                    "status": "ok" if not failures else "failed", "failures": failures,
                    "answer_exact": exact, "visits": visit_evidence, "owned_tabs_verified": closed,
                    "tracked_before_recovery": tracked, "tracked_remaining": remaining,
                    "foreground_app_changed": focus, **timing, **traces})


def run(output, rounds, cli_pairs, direct_only):
    output.mkdir(mode=0o700)
    with (output / "trials.jsonl").open("x", buffering=1) as rows:
        with tempfile.TemporaryDirectory(prefix="ardia-reuse-private-") as temp, bench.fixture_server() as fixture:
            root = Path(temp).resolve()
            exp = Experiment(root, fixture, rows, direct_only)
            apps = {}
            try:
                if not direct_only:
                    zone, env = exp.zone("a-reuse")
                    exp.trial("A", "app_reuse", "seed", 0, 1, "a-seed", zone, env, apps, READ_GUIDE)
                    for pair in range(1, rounds + 1):
                        order = ["app_fresh", "app_reuse"] if pair % 2 else ["app_reuse", "app_fresh"]
                        if pair <= cli_pairs:
                            order.insert(0 if pair % 2 else len(order), "exec_compact")
                        for slot, arm in enumerate(order, 1):
                            key = f"a-{pair}"
                            if arm == "exec_compact":
                                if exp.stop:
                                    exp.write({"kind": "A", "arm": arm, "phase": "repeat", "pair": pair,
                                               "slot": slot, "status": "not_run", "reason": exp.stop})
                                    continue
                                # Use the previous compact exec entry point with its no-skill flags and 429 guard.
                                row = bench.attempt(fixture, key, "model", "cli", pair, slot, False,
                                                    Namespace(model=MODEL, effort=EFFORT, timeout=TIMEOUT),
                                                    root / f"a-cli-{pair}", exp.env, exp.excluded,
                                                    compact_cli=True, model_diagnostics=True)
                                row.pop("thread_sha256", None)
                                if bench.rate_limit_observed(row):
                                    exp.stop = "http_429"
                                if row["cleanup_failed"]:
                                    exp.stop = "cleanup_failed"
                                exp.write(row | {"kind": "A", "arm": arm, "phase": "repeat", "pair": pair,
                                                 "process_reused": False, "thread_reused": False,
                                                 "websocket_connect_events": sum(
                                                     e["event"] == "websocket_connect" for e in row["codex_diagnostics"])})
                            else:
                                own = (zone, env) if arm == "app_reuse" else exp.zone(f"a-fresh-{pair}")
                                exp.trial("A", arm, "repeat", pair, slot, key, *own, apps, READ_GUIDE)
                    if app := apps.pop("app_reuse", None):
                        exp.write({"kind": "shutdown", **app.close()})
                key = "b-shared"
                urls = fixture.urls(key, 2)
                plan = {"pages": [bench.page(n, u, title="h1", note="#note")
                                  for n, u in zip(("left", "right"), urls)]}
                arms = ["direct"] if direct_only else ["direct", "app_fresh", "app_reuse"]
                zones = {arm: exp.zone("b-" + arm) for arm in arms}
                for slot, arm in enumerate(arms, 1):
                    # Separate saved records. The fixed definition is registered through the same existing CLI.
                    exp.trial("B", "setup_" + arm, "save", 0, slot, key, *zones[arm], apps, payload=plan)
                    seed_arm = arm if arm == "app_reuse" else "setup_" + arm
                    exp.trial("B", seed_arm, "baseline", 0, slot, key, *zones[arm], apps, CHECK_GUIDE)
                for pair, phase in enumerate(("unchanged", "changed", "redirect", "recovery"), 1):
                    fixture.phase = phase
                    order = arms[(pair - 1) % len(arms):] + arms[:(pair - 1) % len(arms)]
                    if pair == 4:
                        order = list(reversed(order))
                    for slot, arm in enumerate(order, 1):
                        exp.trial("B", arm, phase, pair, slot, key, *zones[arm], apps, CHECK_GUIDE)
            finally:
                for app in apps.values():
                    exp.write({"kind": "shutdown", **app.close()})
                # Only records in the isolated run tree are inspected.
                remaining = sum(exp.cleanup(d)[1] for d in root.iterdir() if d.is_dir())
                exp.write({"kind": "cleanup", "tracked_remaining": remaining})
        exp.write({"kind": "cleanup", "private_tree_removed": not root.exists()})


if __name__ == "__main__":
    if SLOT in os.environ and Path(sys.argv[0]).name in {"ardia", "ardia-agent-tools"}:
        os.environ.update(json.loads(Path(os.environ[SLOT]).read_text()))
        raise SystemExit(run_check_proxy(sys.argv[1:]))
    if Path(sys.argv[0]).name in {"ardia", "ardia-agent-tools"}:
        # bench.attempt supplies a fixed pair directly for the compact exec control.
        option = bench.native_proxy if Path(sys.argv[0]).name == "ardia" else bench.cli_proxy
        raise SystemExit(option(sys.argv[1:]))
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--rounds", type=int, choices=range(0, 5), default=4)
    parser.add_argument("--cli-pairs", type=int, choices=range(0, 5), default=2)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--direct-only", action="store_true", help="Run only fixed CLI checks, without Codex.")
    mode.add_argument("--with-model", action="store_true",
                      help="Opt in to paid Codex trials with full local process access.")
    args = parser.parse_args()
    try:
        run(args.output, args.rounds, args.cli_pairs, args.direct_only)
    except Stopped as error:
        raise SystemExit(str(error)) from None
