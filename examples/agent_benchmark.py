#!/usr/bin/env python3
"""Measure browser reads and opt-in fresh Codex sessions against exact local answers."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time

from benchmark import ROOT, client
from benchmark_cases import PHASES, audit_tabs, fixture_server, grade, prompt
from read_plan_smoke import native, read
from workflow_proof import page, tabs


DIRECT = ("cli_serial", "cli_batch", "mcp_plan", "mcp_independent")
MODEL = ("codex_cli", "codex_mcp")
PRODUCT_SKILL = ROOT / "skills/ardia-agent-tools/SKILL.md"
ALLOWED_MCP = {"ardia_read_page", "ardia_read_plan", "ardia_check_save", "ardia_checks_list", "ardia_check_run",
               "ardia_task_start", "ardia_task_snapshot", "ardia_task_read", "ardia_task_close", "ardia_tasks_list"}
COMMON = """Use only the assigned browser workflow below on the synthetic loopback pages in the request.
Open dedicated background tabs only and close your own tabs before answering. Do not list, select, or touch
existing browser tabs. Do not use direct network or HTTP clients (including browser HTTP or fetch shortcuts),
web search, other tools for browsing, local fixture sources, process inspection, or a delegated agent.
For a saved check you may read and write its record in this working directory. The directory is otherwise empty.
Use the appropriate registered tool or CLI when needed, and give the requested answer format. Do not write site notes.
"""
USAGE = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens", "reasoning_output_tokens")


def process_sample(browser_bundle):
    lines = subprocess.check_output(["ps", "-axo", "pid=,ppid=,time=,rss=,comm="], text=True, timeout=3)
    result = {}
    for line in lines.splitlines():
        pid, parent, runtime, rss, name = line.strip().split(maxsplit=4)
        if not rss.isdecimal():
            continue
        cpu = 0
        for part in runtime.split(":"):
            cpu = 60 * cpu + float(part)
        result[int(pid)] = (int(parent), cpu, int(rss), browser_bundle in name)
    return result


def metrics(samples, root):
    baseline, *later = samples
    browser_base = {pid: (cpu, rss) for pid, (_, cpu, rss, browser) in baseline.items() if browser}
    if not later:
        return {"tree_cpu_s_sampled": None, "tree_peak_delta_rss_kib": None,
                "browser_cpu_s_sampled": None, "browser_peak_delta_rss_kib": None}
    browser_max_cpu, tree_max_cpu = {}, {}
    browser_peak, tree_peak = 0, 0
    for frame in later:
        tree = {root}
        while True:
            descendants = {pid for pid, (parent, *_) in frame.items() if parent in tree}
            if descendants <= tree:
                break
            tree |= descendants
        browser_rss = tree_rss = 0
        for pid, (_, cpu, rss, browser) in frame.items():
            if browser:
                browser_max_cpu[pid] = max(browser_max_cpu.get(pid, 0), cpu - browser_base.get(pid, (0, 0))[0])
                browser_rss += rss
            if pid in tree:
                tree_max_cpu[pid] = max(tree_max_cpu.get(pid, 0), cpu)
                tree_rss += rss
        browser_peak = max(browser_peak, browser_rss - sum(rss for _, rss in browser_base.values()))
        tree_peak = max(tree_peak, tree_rss)
    return {"tree_cpu_s_sampled": round(sum(tree_max_cpu.values()), 3) if tree_max_cpu else None,
            "tree_peak_delta_rss_kib": tree_peak if tree_max_cpu else None,
            "browser_cpu_s_sampled": round(sum(browser_max_cpu.values()), 3) if browser_max_cpu else None,
            "browser_peak_delta_rss_kib": browser_peak if browser_max_cpu else None}


def measure(command, cwd, env, timeout, stdin=None, browser_bundle="/Ardia.app/"):
    def sample():
        try:
            samples.append(process_sample(browser_bundle))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass

    samples, done = [], threading.Event()
    sample()
    if not samples:
        samples.append({})
    timed_out = False
    started = time.monotonic()
    with subprocess.Popen(["/usr/bin/time", "-p", *command], cwd=cwd, env=env, text=True,
                          stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True) as proc:
        def sample_until_done():
            while not done.is_set():
                sample()
                done.wait(0.2)

        thread = threading.Thread(target=sample_until_done)
        thread.start()
        try:
            stdout, stderr = proc.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(proc.pid, signal.SIGKILL)
            stdout, stderr = proc.communicate()
        finally:
            done.set()
            child_ms = round((time.monotonic() - started) * 1000, 1)
            thread.join()
    usage = re.findall(r"(?m)^(?:user|sys)\s+(\d+(?:\.\d+)?)$", stderr)
    resources = metrics(samples, proc.pid)
    resources.update({"tree_cpu_s_waited": round(sum(map(float, usage)), 3) if len(usage) == 2 else None,
                      "process_samples": len(samples)-1})
    return stdout, proc.returncode, timed_out, resources, child_ms


def shell_route(command):
    """Record route categories only. Command text can contain personal paths or unintended data."""
    if re.search(r"\b(curl|wget|requests|urllib|fetch|XMLHttpRequest|websocket|playwright|osascript|openURL)\b|--http", command, re.I):
        return "bypass_shell"
    if re.search(r"\b(ardia_mcp\.py|benchmark_cases\.py|agent_benchmark\.py)\b", command):
        return "bypass_shell"
    if re.search(r"\bardia\s+browse\b", command):
        if re.search(r"\b(here|tab\s+(?:active|list)|cookies|auth|storage|notes|cdp|network)\b", command):
            return "unsafe_ardia_shell"
        return "ardia_browse"
    if re.search(r"\bego-browser\s+(?:nodejs|help)\b", command):
        return "ego_browser"
    if (re.search(r"\b(command\s+-v|which|type)\s+(ardia|ego-browser)\b|\bardia\s+(?:--version|--help|-h)\b", command)
            or re.search(r"\b(?:cat|sed|head|rg)\b[^;&|]*[/]skills[/]ardia[/](?:SKILL\.md|references[/][a-z-]+\.md)", command)):
        return "browser_help"
    if re.search(r"\b(ardia|aside)\b", command) and not re.search(r"\brelease-watch\b", command):
        return "other_browser_shell"
    return "other_shell"


def codex_trace(output, arm):
    usage = Counter()
    events = 0
    turns = 0
    answer = None
    routes, tool_failures, diagnostics = [], 0, Counter()
    forbidden = False
    seen = set()
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        event_type = event.get("type")
        if event_type == "turn.completed":
            turns += 1
            usage.update({key: value for key, value in event.get("usage", {}).items() if key in USAGE and type(value) is int})
        if event_type not in ("item.started", "item.completed"):
            continue
        item = event.get("item", {})
        kind = item.get("type")
        if event_type == "item.completed":
            if kind == "agent_message":
                answer = item.get("text")
            if kind in ("command_execution", "mcp_tool_call"):
                failed = (item.get("exit_code", 0) not in (None, 0) or item.get("status") == "failed"
                          or bool(item.get("error")) or bool((item.get("result") or {}).get("isError")))
                if failed:
                    tool_failures += 1
                    detail = json.dumps([item.get(key) for key in ("aggregated_output", "error", "result")])
                    for category, pattern in (("permission", r"permission denied|operation not permitted|sandbox"),
                                              ("approval", r"approval|rejected by user|tool call was rejected"),
                                              ("browser_connection", r"not reachable|connection refused|could not connect"),
                                              ("unsupported_command", r"unknown command|unknown option|unexpected argument"),
                                              ("invalid_arguments", r"invalid params|invalid arguments|Field selectors|not a valid|must be (?:an|a)"),
                                              ("unknown_check", r"unknown check")):
                        if re.search(pattern, detail, re.I):
                            diagnostics[category] += 1
        if kind in ("agent_message", "reasoning", "plan", "todo_list", "error") or item.get("id") in seen:
            continue
        seen.add(item.get("id"))
        events += 1
        if kind == "command_execution":
            route = shell_route(item.get("command", ""))
        elif kind == "mcp_tool_call":
            tool = item.get("tool", "")
            route = tool if item.get("server") == "ardia-agent-tools" and tool in ALLOWED_MCP else "other_mcp"
        elif kind == "file_change":
            route = "file_change"
        else:
            route = "other_tool"
        routes.append(route)
        forbidden |= route not in {"other_shell", "file_change", "browser_help"} | {
            "codex_cli": {"ardia_browse"}, "codex_mcp": ALLOWED_MCP, "codex_ego": {"ego_browser"}
        }[arm]
    routed = {"codex_cli": "ardia_browse" in routes, "codex_mcp": bool(set(routes) & ALLOWED_MCP),
              "codex_ego": "ego_browser" in routes}[arm]
    return answer, {"routes": routes, "tool_calls": events, "tool_failures": tool_failures,
                    "tool_diagnostics": dict(diagnostics), "provider_model_turns": None, "codex_turns_completed": turns,
                    "tokens": {key: usage[key] if key in usage else None for key in USAGE}}, (
        "forbidden_route" if forbidden else "missing_expected_route" if not routed else None)


def agent(arm, args, cwd, state):
    skill = {"codex_cli": args.official_skill, "codex_mcp": PRODUCT_SKILL, "codex_ego": args.ego_skill}[arm]
    instruction = COMMON + "\n" + skill.read_text()
    command = ["codex", "-a", "never", "exec", "--ephemeral", "--ignore-user-config",
               "--skip-git-repo-check", "--json", "-s", args.sandbox, "-m", args.model,
               "-c", "sandbox_workspace_write.network_access=true",
               "-c", "model_reasoning_effort=" + json.dumps(args.effort),
               "-c", "developer_instructions=" + json.dumps(instruction)]
    env = os.environ.copy()
    if arm == "codex_mcp":
        config = {"command": sys.executable, "args": [str(ROOT / "ardia_mcp.py")],
                  "env": {"XDG_STATE_HOME": str(state)}}
        if args.approve_synthetic_checks:
            config["tools"] = {tool: {"approval_mode": "approve"} for tool in ("ardia_check_save", "ardia_check_run")}
        command += ["-c", "mcp_servers.ardia-agent-tools=" + toml_table(config)]
    if arm == "codex_ego":
        env["PATH"] = str(args.ego_cli.parent) + os.pathsep + env.get("PATH", "")
    return command + ["-"], cwd, env


def toml_table(values):
    return "{" + ", ".join(f"{key} = {toml_table(value) if isinstance(value, dict) else json.dumps(value)}"
                           for key, value in values.items()) + "}"


def independent_reads(urls):
    """Send all requests before reading replies to exercise the current stdio dispatch queue."""
    rpc = [{"jsonrpc": "2.0", "id": index, "method": "tools/call",
            "params": {"name": "ardia_read_plan", "arguments": {"pages": [page(str(index), url, title="h1", note="#note")]}}}
           for index, url in enumerate(urls)]
    with subprocess.Popen([sys.executable, str(ROOT / "ardia_mcp.py")], text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        initialize = {"jsonrpc": "2.0", "id": "init", "method": "initialize",
                      "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                                 "clientInfo": {"name": "agent-benchmark", "version": "1"}}}
        proc.stdin.write(json.dumps(initialize) + "\n")
        proc.stdin.flush()
        if json.loads(proc.stdout.readline()).get("id") != "init":
            raise ValueError("unexpected MCP initialization response")
        proc.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        started = time.monotonic()
        proc.stdin.writelines(json.dumps(message) + "\n" for message in rpc)
        proc.stdin.close()
        responses, latency = {}, []
        for _ in rpc:
            packet = json.loads(proc.stdout.readline())
            index = packet["id"]
            if index not in range(len(urls)) or index in responses:
                raise ValueError("unexpected response ID")
            result = json.loads(packet["result"]["content"][0]["text"])["pages"][0]
            if result["label"] != str(index) or not result["ok"]:
                raise ValueError("unexpected response page")
            responses[index] = result["fields"]
            latency.append(round((time.monotonic() - started) * 1000, 1))
        if proc.wait() != 0:
            raise ValueError("MCP process failed")
    return [responses[index] for index in range(len(urls))], latency


def direct_worker(arm, urls):
    state = Path(os.environ["XDG_STATE_HOME"])
    if arm == "mcp_independent":
        data, latency = independent_reads(urls)
        with client(ROOT, state) as relay:
            ledger = relay("tools/call", {"name": "ardia_tasks_list", "arguments": {}})
    else:
        pages = [page(str(index), url, title="h1", note="#note") for index, url in enumerate(urls)]
        latency = None
        if arm == "mcp_plan":
            with client(ROOT, state) as relay:
                rows = read(relay, pages)
                if [r["label"] for r in rows] != [p["label"] for p in pages] or not all(r["ok"] for r in rows):
                    raise ValueError("incorrect MCP rows")
                data = [r["fields"] for r in rows]
                ledger = relay("tools/call", {"name": "ardia_tasks_list", "arguments": {}})
        else:
            if arm == "cli_batch":
                with ThreadPoolExecutor(max_workers=len(urls)) as pool:
                    rows = list(pool.map(lambda item: native(item, True), pages))
            else:
                rows = [native(item, False) for item in pages]
            data = [dict(zip(("title", "note"), row)) for row in rows]
            ledger = None
    tracked = len(json.loads(ledger["content"][0]["text"])["tasks"]) if ledger is not None else None
    print(json.dumps({"data": data, "request_ms": latency, "tracked_tasks": tracked}))


def ego_spaces(executable):
    prefix = "EGO_AUDIT "
    command = [str(executable), "nodejs", "-e",
               f'console.log("{prefix}" + JSON.stringify((await listTaskSpaces()).map(s => s.id)))']
    result = subprocess.check_output(command, text=True, stderr=subprocess.STDOUT, timeout=10)
    line = next((line for line in result.splitlines() if line.startswith(prefix)), None)
    if line is None:
        raise ValueError("ego-browser did not report a space inventory")
    return set(json.loads(line[len(prefix):]))


def tab_audit(before, origin):
    observed, owned = audit_tabs(before, tabs(), origin)
    observed["cleanup_failed"] = False
    if owned:
        subprocess.run(["ardia", "tabs", "close", *owned], capture_output=True, timeout=10, check=False)
        _, remaining = audit_tabs(before, tabs(), origin)
        observed["cleanup_failed"] = bool(remaining)
    return observed


def trial(fixture, dataset, arm, case, count, rep, warmup, args, work, state):
    urls = fixture.urls(dataset, count)
    fixture.phase = case if case in PHASES else "baseline"
    hits, before = fixture.hits.copy(), tabs()
    ego_before = ego_spaces(args.ego_cli) if arm == "codex_ego" else None
    row = {"arm": arm, "case": case, "pages": count, "round": rep, "warmup": warmup,
           "timeout_s": args.timeout, "status": "failed", "failures": [], "tracked_tasks": None,
           "utc_started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    text = None
    if arm in DIRECT:
        command = [sys.executable, __file__, "--direct-worker", arm, *urls]
        cwd, env = work, dict(os.environ, XDG_STATE_HOME=str(state))
    else:
        command, cwd, env = agent(arm, args, work, state)
        text = prompt(case, urls)
    start = time.monotonic()
    browser_bundle = "/ego lite.app/" if arm == "codex_ego" else "/Ardia.app/"
    output, exit_code, timeout, resources, child_ms = measure(command, cwd, env, args.timeout, text, browser_bundle)
    row.update(resources, child_ms=child_ms, exit_code=exit_code, timed_out=timeout)
    error = None
    if arm in DIRECT:
        if exit_code == 0:
            try:
                result = json.loads(output)
                row.update(request_ms=result["request_ms"], tracked_tasks=result["tracked_tasks"])
                if result["data"] != fixture.records(dataset)[:count]:
                    error = "wrong_answer"
                if result["tracked_tasks"]:
                    row["failures"].append("tracked_tasks_remaining")
            except (ValueError, KeyError):
                error = "invalid_answer"
    else:
        answer, trace, route_error = codex_trace(output, arm)
        row.update(trace)
        if route_error:
            row["failures"].append(route_error)
        error = grade(case, answer, fixture.expected(dataset, case))
    if arm == "codex_mcp" and case in PHASES:
        record = state / "ardia-workflow/checks/release-watch.json"
        row["saved_check_defined"] = record.is_file()
        row["saved_baseline_defined"] = json.loads(record.read_text()).get("baseline") is not None if record.is_file() else False
    if arm in ("mcp_plan", "mcp_independent", "codex_mcp"):
        row["tracked_tasks"] = len(list((state / "ardia-workflow").glob("aw-*")))
        if row["tracked_tasks"] and "tracked_tasks_remaining" not in row["failures"]:
            row["failures"].append("tracked_tasks_remaining")
    row["answer_exact"] = exit_code == 0 and error is None
    if timeout:
        row["failures"].append("timeout")
    elif exit_code:
        row["failures"].append("process_failed")
    elif error:
        row["failures"].append(error)
    row["browser_requests"], nav_error = fixture.footprint(dataset, hits, count, case == "redirect")
    if nav_error:
        row["failures"].append(nav_error)
    row["verified_ms"] = round((time.monotonic() - start) * 1000, 1)
    try:
        row["tabs"] = tab_audit(before, fixture.origin)
        if any(row["tabs"].values()):
            row["failures"].append("tab_interference_or_leak")
        if ego_before is not None:
            ego_after = ego_spaces(args.ego_cli)
            row["ego_spaces"] = {"existing_missing": len(ego_before - ego_after), "spaces_remaining": len(ego_after - ego_before)}
            if any(row["ego_spaces"].values()):
                row["failures"].append("ego_space_interference_or_leak")
    except (OSError, ValueError, subprocess.SubprocessError):
        row["failures"].append("tab_audit_failed")
    if not row["failures"]:
        row["status"] = "ok"
    return row


def distribution(values):
    values = sorted(value for value in values if value is not None)
    return {"n": len(values), "median": round(statistics.median(values), 3) if values else None,
            "p90": values[math.ceil(len(values) * 0.9)-1] if len(values) >= 10 else None}


def summarize(rows):
    groups = {}
    for row in rows:
        if not row["warmup"]:
            key = (row["arm"], row["case"], row["pages"])
            groups.setdefault(key, []).append(row)
    result = []
    for (arm, case, pages), group in sorted(groups.items()):
        valid = [row for row in group if row["status"] == "ok"]
        totals = {"arm": arm, "case": case, "pages": pages, "n": len(group), "ok": len(valid),
                  "failures": dict(Counter(reason for row in group for reason in row["failures"])),
                  "timed_out": sum(row["timed_out"] for row in group),
                  "verified_ms_success": distribution(row["verified_ms"] for row in valid),
                  "verified_ms_all": distribution(row["verified_ms"] for row in group),
                  "request_ms_success": distribution(ms for row in valid for ms in row.get("request_ms") or []),
                  "tool_failures": sum(row.get("tool_failures", 0) for row in group),
                  "extra_document_visits": sum(row["browser_requests"]["extra_document_visits"] for row in group)}
        for key in ("tree_cpu_s_waited", "tree_cpu_s_sampled", "tree_peak_delta_rss_kib", "browser_cpu_s_sampled",
                    "browser_peak_delta_rss_kib", "codex_turns_completed", "tool_calls"):
            totals[key] = distribution(row.get(key) for row in group)
        totals["tokens"] = {key: distribution(row.get("tokens", {}).get(key) for row in group) for key in USAGE}
        result.append(totals)
    return result


def capture(args):
    args.output.mkdir(mode=0o700)
    raw = args.output / "trials.jsonl"
    app_plist = next((path for root in (Path("/Applications"), Path.home() / "Applications")
                       if (path := root / "Ardia.app/Contents/Info.plist").is_file()), None)
    manifest = {"schema": 1, "utc_started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "base_commit": version(["git", "rev-parse", "HEAD"]),
                "benchmark_sha256": {name: hashlib.sha256((ROOT / "examples" / name).read_bytes()).hexdigest()
                                     for name in ("agent_benchmark.py", "benchmark_cases.py")},
                "ardia_cli": version(["ardia", "--version"]),
                "ardia_app": version(["/usr/libexec/PlistBuddy", "-c", "Print :CFBundleShortVersionString",
                                      str(app_plist)]) if app_plist else None,
                "macos": version(["sw_vers", "-productVersion"]),
                "cpu": version(["sysctl", "-n", "machdep.cpu.brand_string"]),
                "codex": version(["codex", "--version"]) if args.agents else None,
                "model": args.model if args.agents else None, "effort": args.effort if args.agents else None,
                "sandbox": args.sandbox if args.agents else None,
                "approve_synthetic_checks": args.approve_synthetic_checks if args.agents else None,
                "tool_version": version([sys.executable, "-c", "import ardia_tasks;print(ardia_tasks.VERSION)"]),
                "official_skill_sha256": hashlib.sha256(args.official_skill.read_bytes()).hexdigest() if args.agents else None,
                "browser_resource_scope": "shared Ardia app or shared ego lite app by trial arm",
                "direct_rounds": args.direct_rounds, "agent_rounds": args.rounds if args.agents else 0,
                "ego_cli": version([str(args.ego_cli), "--version"], merge_stderr=True) if args.ego_cli else None,
                "timeout_s": args.timeout, "model_requests": list(args.cases) if args.agents else [],
                "warmup": "one single-read per agent arm; one fixed job per arm and page count"}
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    with fixture_server() as fixture, tempfile.TemporaryDirectory(prefix="ardia-bench-") as tmp, raw.open("x", buffering=1) as stream:
        folder = Path(tmp)

        def collect(arm, case, count, rep, warmup):
            dataset = f"{case if case not in PHASES else 'repeat'}-{count}-{rep}"
            key = f"{arm}-{dataset}"
            work, state = folder / key, folder / (key + "-state")
            work.mkdir(exist_ok=True)
            state.mkdir(exist_ok=True)
            row = trial(fixture, dataset, arm, case, count, rep, warmup, args, work, state)
            stream.write(json.dumps(row) + "\n")
            print(arm, case, count, rep, row["status"], row["verified_ms"], *row["failures"], flush=True)
            if row.get("tabs", {}).get("cleanup_failed") or "ego_space_interference_or_leak" in row["failures"]:
                raise RuntimeError("Owned tab/space cleanup could not be confirmed; stop additional trials")

        if args.direct_rounds:
            for count in (1, 2, 4):
                for rep in range(args.direct_rounds + 1):
                    shift = rep % len(DIRECT)
                    order = DIRECT[shift:] + DIRECT[:shift]
                    for arm in order if rep // len(DIRECT) % 2 == 0 else reversed(order):
                        collect(arm, "fixed", count, rep, rep == 0)
        if args.agents:
            arms = MODEL + (("codex_ego",) if args.ego_cli else ())
            for arm in arms:
                collect(arm, "single", 1, 0, True)
            for rep in range(1, args.rounds + 1):
                for index, case in enumerate(args.cases):
                    shift = (rep + index) % len(arms)
                    for arm in arms[shift:] + arms[:shift]:
                        collect(arm, case, 1 if case == "single" else 2, rep, False)


def version(command, merge_stderr=False):
    try:
        return subprocess.check_output(command, cwd=ROOT, text=True, stderr=subprocess.STDOUT if merge_stderr else subprocess.DEVNULL, timeout=5).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def main():
    if sys.argv[1:2] == ["--direct-worker"]:
        direct_worker(sys.argv[2], sys.argv[3:])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="new directory for sanitized trials, metadata and summary")
    parser.add_argument("--summarize", type=Path, help="recompute the summary from an existing trials.jsonl")
    parser.add_argument("--direct-rounds", type=int, default=2)
    parser.add_argument("--agents", action="store_true", help="explicitly opt in to actual Codex model calls")
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--approve-synthetic-checks", action="store_true",
                        help="approve only save/run operations in this invocation's temporary MCP state")
    parser.add_argument("--cases", nargs="+", choices=("single", "compare", *PHASES), default=("single", "compare", *PHASES))
    parser.add_argument("--model", default="gpt-6.2-astra")
    parser.add_argument("--sandbox", choices=("workspace-write", "danger-full-access"), default="workspace-write",
                        help="apply the same temporary Codex sandbox to all agent arms")
    parser.add_argument("--effort", default="low")
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument("--official-skill", type=Path)
    parser.add_argument("--ego-cli", type=Path, help="existing ego-browser executable, optional third arm")
    parser.add_argument("--ego-skill", type=Path)
    args = parser.parse_args()
    if args.summarize:
        print(json.dumps(summarize([json.loads(line) for line in args.summarize.read_text().splitlines()]), indent=2))
        return
    if not args.output or args.output.exists() or not (0 <= args.direct_rounds <= 30 and 1 <= args.rounds <= 5 and 1 <= args.timeout <= 180):
        parser.error("supply a new --output directory, 0–30 direct rounds, 1–5 agent rounds and timeout in 1–180 s")
    if not args.direct_rounds and not args.agents:
        parser.error("enable at least one benchmark")
    if args.agents and (not args.official_skill or not args.official_skill.is_file()):
        parser.error("--agents requires the installed official --official-skill file")
    if args.ego_cli and (not args.agents or not args.ego_cli.is_file() or not args.ego_skill or not args.ego_skill.is_file()):
        parser.error("--ego-cli requires --agents, an existing executable and a readable --ego-skill")
    if len(set(args.cases)) != len(args.cases):
        parser.error("each case can be requested once per round")
    if args.agents and any(case in PHASES for case in args.cases):
        if tuple(case for case in args.cases if case in PHASES) != PHASES:
            parser.error("the repeated workflow requires baseline, unchanged, changed, redirect, recovery in order")
    try:
        capture(args)
    finally:
        raw = args.output / "trials.jsonl"
        if raw.exists():
            totals = summarize([json.loads(line) for line in raw.read_text().splitlines()])
            (args.output / "summary.json").write_text(json.dumps(totals, indent=2) + "\n")


if __name__ == "__main__":
    main()
