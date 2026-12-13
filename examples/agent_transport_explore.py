#!/usr/bin/env python3
"""Screen two read-plan variants and test transfer to four synthetic release pages."""
import argparse
from collections import Counter
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

import agent_transport_benchmark as base
from benchmark_cases import fixture_server


SCRIPT = Path(__file__).resolve()
THIN_SERVER = SCRIPT.with_name("agent_transport_plan_only.py")
SCREEN = ("mcp", "thin_mcp", "cli", "inline_cli")
LABELS = ("left", "right", "third", "fourth")
ORDER = {"screen": (SCREEN, SCREEN[::-1])}
OFFICIAL_RULES = """Use the assigned Ardia browser skill only against the listed synthetic pages.
Start with dedicated background tabs and close your own tabs before answering. You may group
reads into one shell call. Use only open, text reads, read-only batches, and scoped close.
No current tab, HTTP shortcuts, other workflows, shell network clients, or delegated agents.
Return only the requested answer. Local tool state is temporary.
"""


def underlying(arm):
    return "mcp" if arm in {"mcp", "thin_mcp"} else "cli"


def label(url):
    urls = json.loads(os.environ["ARDIA_BENCH_URLS"])
    return LABELS[urls.index(url)] if url in urls else None


def flags(arm, disabled, excluded):
    result = base.config_args(underlying(arm), disabled, excluded)
    if arm in {"mcp", "thin_mcp"}:
        result = [part.replace(str(base.SCRIPT), str(SCRIPT))
                  .replace("--proxy-mcp", "--thin-proxy" if arm == "thin_mcp" else "--full-proxy")
                  if part.startswith("mcp_servers.ardia-agent-tools=") else part for part in result]
    return result


def guide(arm):
    if arm in {"official", "official_fixed"}:
        return Path.home() / ".agents/skills/ardia/SKILL.md", Path(".agents/skills/ardia/SKILL.md")
    return (base.PRODUCT_SKILL if underlying(arm) == "mcp" else base.CLI_SKILL), base.SKILL_REL


def work_skill(root, arm):
    source, relative = guide(arm)
    work = root / arm
    (work / relative).parent.mkdir(parents=True)
    shutil.copyfile(source, work / relative)
    return work


def developer_instructions(arm):
    if arm == "inline_cli":
        return base.model_instructions("cli", True)
    return OFFICIAL_RULES if arm == "official" else base.INSTRUCTIONS


def setup(root, output, env):
    binaries = root / "bin"
    for arm in (*SCREEN, "official", "official_fixed"):
        directory = binaries / arm
        directory.mkdir(parents=True)
        (directory / "ardia").symlink_to(SCRIPT)
        if underlying(arm) == "cli" and arm not in {"official", "official_fixed"}:
            (directory / "ardia-agent-tools").symlink_to(SCRIPT)
    # Reuse the symmetric disabled-skill set, then check the official skill independently.
    _, excluded, discovery = base.preflight(root / "control", env)
    disabled = sorted(s["name"] for s in json.loads(subprocess.check_output(
        ["codex", "mcp", "list", "--json", *flags("cli", [], [])], cwd=root, env=env)))
    for arm in ("thin_mcp", "inline_cli", "official"):
        work = work_skill(root / "inspect", arm)
        seen, servers = base.inventory(work, flags(arm, disabled, excluded), env, list_mcp=True)
        source, relative = guide(arm)
        if len(seen) != 1 or Path(seen[0]["path"]) != work / relative or servers != (
                ["ardia-agent-tools"] if underlying(arm) == "mcp" else []):
            raise RuntimeError(f"Wrong discovery for {arm}: skills={len(seen)}, mcp={len(servers)}")
        discovery[arm] = {"skill": seen[0]["name"], "scope": seen[0]["scope"], "mcp_servers": servers,
                          "skill_sha256": base.sha(source.read_bytes())}
    (output / "discovery.json").write_text(json.dumps(discovery, indent=2) + "\n")
    return binaries, excluded


def codex(arm, args, excluded):
    return ["codex", "-a", "never", "exec", "--ephemeral", "--ignore-user-config", "--ignore-rules",
            "--skip-git-repo-check", "--json", "--color", "never", "-s", "danger-full-access", "-m", args.model,
            "-c", "model_reasoning_effort=" + json.dumps(args.effort),
            "-c", "developer_instructions=" + json.dumps(developer_instructions(arm)),
            "-c", "shell_environment_policy.inherit=all", "-c", "allow_login_shell=false",
            *flags(arm, [], excluded), "-"]


def fixed_mcp(arm):
    args = json.load(sys.stdin)
    proxy = "--thin-proxy" if arm == "thin_mcp" else "--full-proxy"
    with subprocess.Popen([sys.executable, str(SCRIPT), proxy], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as proc:
        base.rpc(proc, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                      "clientInfo": {"name": "screening", "version": "1"}}, 1)
        base.rpc(proc, "notifications/initialized", {})
        base.rpc(proc, "tools/list", {}, 2)
        result = base.rpc(proc, "tools/call", {"name": base.PLAN, "arguments": args}, 3)
        proc.stdin.close()
        print(result["content"][0]["text"])
        return int(bool(result.get("isError")))


def parse_steps(args, stdin):
    if args and args[0] == "batch":
        words = [arg for arg in args[1:] if arg not in {"--bail", "--json", "--no-changes"}]
        if words:
            return [json.loads(w) for w in words]
        import shlex
        return [shlex.split(line) for line in stdin.decode().splitlines() if line.strip()]
    return [args]


def authorized_step(step, has_open):
    if not isinstance(step, list) or not step or not all(isinstance(v, str) for v in step):
        return False
    action, *rest = step
    if action == "open":
        values = [v for v in rest if v not in {"--json", "--read", "--no-changes"}]
        return len(values) == 1 and label(values[0])
    if action == "close":
        return not rest
    if action == "get":
        values = [v for v in rest if v != "--json"]
        return has_open and len(values) == 2 and values[0] == "text" and not values[1].startswith("-")
    if action != "read":
        return False
    urls, parts = [], iter(rest)
    for token in parts:
        if token in {"--json", "--nav"}:
            continue
        if token in {"-s", "--selector"}:
            selector = next(parts, "")
            if not selector or selector.startswith("-"):
                return False
        elif label(token):
            urls.append(token)
        else:
            return False
    return bool(urls or has_open)


def official_native(args):
    # Replace any model-selected session with a unique benchmark session. Accept only
    # fixture opens/reads and owned cleanup, even when the guide suggests another action.
    if not args or args[0] != "browse":
        base.emit("native_rejected")
        return 2
    args = args[1:]
    if len(args) >= 2 and args[0] == "--session":
        args = args[2:]
    args = [v for v in args if v != "--pin-tab"]
    state = Path(os.environ["XDG_STATE_HOME"])
    opened = state / "official-open"
    stdin = sys.stdin.buffer.read(32_768) if args and args[0] == "batch" and not any(
        a.startswith("[") for a in args[1:]) else b""
    try:
        steps = parse_steps(args, stdin)
        owned_open = opened.exists()
        if not steps:
            raise ValueError("empty batch")
        for step in steps:
            if not authorized_step(step, owned_open):
                raise ValueError("invalid step")
            owned_open = (owned_open or step[0] in {"open", "read"}) and step[0] != "close"
    except (ValueError, TypeError, AttributeError):
        base.emit("native_rejected")
        print("Use only assigned fixture URLs and dedicated background read or close.", file=sys.stderr)
        return 2
    # Record intent before invoking Ardia so a killed run can still close its own session.
    if any(s[0] in {"open", "read"} for s in steps):
        opened.touch()
    key = os.getpid()
    actions = [s[0] for s in steps]
    base.emit("native_start", key=key, action="official", page=None, actions=actions)
    proc = subprocess.run([os.environ["ARDIA_BENCH_NATIVE"], "browse", "--session",
                           os.environ["ARDIA_EXP_SESSION"], "--pin-tab", *args],
                          input=stdin, stdout=subprocess.PIPE)
    if proc.returncode == 0 and actions[-1] == "close":
        opened.unlink(missing_ok=True)
    base.emit("native_end", key=key, action="official", page=None, actions=actions, code=proc.returncode,
              background=None, closed=(proc.returncode == 0 and actions[-1] == "close"))
    sys.stdout.buffer.write(proc.stdout)
    return proc.returncode


def adapter_routes(lines, started, arm):
    if arm != "official":
        return base.model_trace(lines, started)
    classify = base.command_route
    def official_route(command):
        if "skills/ardia/SKILL.md" in command:
            return "skill"
        if re.search(r"\bardia\s+browse\b", command) and not re.search(r"\b(curl|fetch|wget|playwright)\b", command):
            return "official_cli"
        return classify(command)

    with patch.object(base, "command_route", official_route):
        return base.model_trace(lines, started)


def fixed_official():
    urls = json.loads(os.environ["ARDIA_BENCH_URLS"])
    results = {}
    for url in urls:
        ops = [["open", url], ["get", "text", "h1"], ["get", "text", "#note"], ["close"]]
        out = subprocess.check_output(["ardia", "browse", "batch", "--bail", "--json",
                                       *(json.dumps(step) for step in ops)])
        rows = json.loads(out)
        results[label(url)] = {name: rows[i]["result"]["text"] for i, name in enumerate(("title", "note"), 1)}
    print(json.dumps(results))


def detail(fixture, dataset, count):
    urls = fixture.urls(dataset, count)
    labels = LABELS[:count]
    correct = dict(zip(labels, fixture.records(dataset)))
    request = ("Compare the four release pages. Transcribe each visible main heading and release note exactly.\n" +
               "\n".join(f"{name.capitalize()}: {url}" for name, url in zip(labels, urls)) +
               '\nReturn just JSON keyed by left, right, third and fourth, each with "title" and "note".')
    plan = {"pages": [base.page(name, url, title="h1", note="#note") for name, url in zip(labels, urls)]}
    expected = {"pages": [{"label": name, "ok": True, "fields": correct[name], "truncated_fields": []}
                          for name in labels]}
    return urls, labels, correct, request if count == 4 else base.prompt("compare", urls), plan, expected


def run_one(fixture, root, run_env, binaries, excluded, args, stage, arm, rep, slot, fixed):
    count = 4 if stage == "transfer" else 2
    dataset = f"{stage}-{rep}"
    urls, labels, correct, question, plan, expected = detail(fixture, dataset, count)
    trial = root / f"{stage}-{rep}-{arm}"
    work = work_skill(trial, arm)
    state = trial / "state"
    state.mkdir()
    timeline = trial / "events.jsonl"
    timeline.touch(mode=0o600)
    env = dict(run_env, PATH=str(binaries / arm) + os.pathsep + run_env["PATH"], XDG_STATE_HOME=str(state),
               ARDIA_BENCH_TRACE=str(timeline), ARDIA_BENCH_URLS=json.dumps(urls),
               ARDIA_EXP_SESSION="transport-" + base.sha(str(trial).encode())[:16])
    official = arm in {"official", "official_fixed"}
    if fixed:
        cmd = (["ardia-agent-tools", "plan"] if underlying(arm) == "cli" and not official else
               [sys.executable, str(SCRIPT), "--fixed-official"] if official else
               [sys.executable, str(SCRIPT), "--fixed-mcp", arm])
        text = json.dumps(plan)
    else:
        cmd, text = codex(arm, args, excluded), question
    before, front = fixture.hits.copy(), base.front_app()
    fixture.timeline = timeline
    lines, code, timeout, metrics, started, ended = base.sample_run(cmd, work, env, args.timeout, text)
    try:
        if fixed:
            actual = json.loads("".join(l for _, l in lines))
            error = None if actual == (correct if official else expected) else "wrong_payload"
            trace = {}
        else:
            answer, trace = adapter_routes(lines, started, arm)
            error = base.grade("compare", answer, correct)
    except ValueError:
        error, trace, actual = "invalid_answer", {}, None
    visits, nav_error = fixture.footprint(dataset, before, count)
    events = base.side_trace(timeline, started, time.monotonic())["events"]
    begins = [e for e in events if e["event"] in {"cli_plan_in", "mcp_call_in"}]
    catalogs = [e["tools"] for e in events if e["event"] == "catalog_out"]
    expected_catalog = {"mcp": [11], "thin_mcp": [1], "cli": [], "inline_cli": []}.get(arm, [])
    allowed = {"skill", "help", "official_cli"} if official else (
        {"skill", "help", "cli_plan", "skill_and_plan"} if underlying(arm) == "cli" else {"skill", "mcp_plan"})
    process_error = metrics["termination_reason"] or ("process_failed" if code else None)
    failed = [v for v in (error, nav_error, process_error) if v]
    if not official and (len(begins) != 1 or not begins[0].get("plan") or catalogs != expected_catalog):
        failed.append("adapter_unverified")
    if (not fixed and set(trace["routes"]) - allowed) or any(e["event"].endswith("_rejected") for e in events):
        failed.append("route_deviation")
    checked_tabs = [e for e in events if e["event"] == "native_end" and e.get("background") and e.get("closed")]
    tracked = list((state / "ardia-workflow").glob("aw-*"))
    owned_official = (state / "official-open").exists()
    if (not official and (len(checked_tabs) != count or {e["page"] for e in checked_tabs} != set(labels))) or \
            (official and (owned_official or not any(e.get("closed") for e in events))) or tracked:
        failed.append("owned_tabs_unverified")
    if not official and visits["extra_document_visits"]:
        failed.append("extra_visits")
    timing = base.side_trace(timeline, started, time.monotonic())
    past_front = base.front_app()
    focus = None if front is None or past_front is None else front != past_front
    if focus:
        failed.append("foreground_app_changed")
    cleanup = 0
    sessions = ([env["ARDIA_EXP_SESSION"]] if owned_official else []) + [task.name for task in tracked]
    for session in sessions:
        try:
            done = subprocess.run([env["ARDIA_BENCH_NATIVE"], "browse", "--session", session, "--pin-tab", "close"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            cleanup += int(done.returncode != 0)
        except subprocess.SubprocessError:
            cleanup += 1
    return {"stage": stage, "arm": arm, "round": rep, "slot": slot, "fixed": fixed, "pages": count,
            "inline_cli_skill": arm == "inline_cli" if not fixed else None,
            "status": "ok" if not failed else "failed", "failures": failed, "answer_exact": error is None,
            "exit_code": code, "timed_out": timeout, "visits": visits, "foreground_app_changed": focus,
            "active_browser_tab_unchanged": None, "cleanup_failed": cleanup,
            "prompt_or_input_sha256": base.sha(text.encode()),
            "response_sha256": base.sha(json.dumps(actual, sort_keys=True).encode()) if fixed and actual is not None else None,
            "catalogs": catalogs, "child_ms": base.ms(started, ended), **metrics, **trace, **timing}


def choose(rows):
    tools = {arm: [r for r in rows if r["arm"] == arm] for arm in SCREEN}
    eligible = [arm for arm in ("inline_cli", "thin_mcp")
                if any(r["fixed"] and r["status"] == "ok" for r in tools[arm])]
    if not eligible:
        raise RuntimeError("Neither candidate passed fixed equivalence.")
    def score(arm):
        ok = [r for r in tools[arm] if not r["fixed"] and r["status"] == "ok"]
        fallback = [r for r in tools[arm] if r["fixed"] and r["status"] == "ok"]
        summary = base.distribution(r["verified_ms"] for r in ok or fallback)
        return -len(ok), summary["median"]

    winner = min(eligible, key=score)
    return {"selected": winner, "rule": "fixed pass, most valid model completions, then median verified time",
            "scores": {arm: list(score(arm)) for arm in eligible},
            "validated_in_screen_model": score(winner)[0] < 0}


def summaries(rows):
    metrics = (*base.METRICS, "child_ms")
    summary = {}
    for stage in ("screen", "transfer"):
        data = [r for r in rows if r["stage"] == stage]
        summary[stage] = {}
        for mode, fixed in (("fixed", True), ("model", False)):
            group = [r for r in data if r["fixed"] == fixed]
            stats, rounds = {}, {}
            for arm in dict.fromkeys(r["arm"] for r in group):
                trial = [r for r in group if r["arm"] == arm]
                ok = [r for r in trial if r["status"] == "ok"]
                stats[arm] = {"attempts": len(trial), "ok": len(ok), "exact": sum(r["answer_exact"] for r in trial),
                              "timeouts": sum(r["timed_out"] for r in trial),
                              "early_rate_limit_exits": sum(r.get("termination_reason") == base.RATE_LIMIT_ABORT for r in trial),
                              "failures": dict(Counter(why for r in trial for why in r["failures"])),
                              "all_verified_ms": base.distribution(r["verified_ms"] for r in trial),
                              "success": {key: base.distribution(r.get(key) for r in ok) for key in metrics},
                              "tokens": {key: base.distribution(r.get("tokens", {}).get(key) for r in ok)
                                         for key in (*base.USAGE, "uncached_input_tokens")}}
            for rep in dict.fromkeys(r["round"] for r in group):
                pair = [r for r in group if r["round"] == rep]
                rounds[rep] = [{"arm": r["arm"], "status": r["status"], "slot": r["slot"],
                                "first_browser_ms": r["first_browser_ms"], "verified_ms": r["verified_ms"]}
                               for r in pair]
            summary[stage][mode] = {"groups": stats, "rounds": rounds}
    if rows and base.rate_limit_active(rows[-1]):
        summary["stopped_on_rate_limit"] = rows[-1]["rate_limit_backoff"]
        if "model_samples_not_run" in rows[-1]:
            summary["model_samples_not_run"] = rows[-1]["model_samples_not_run"]
    return summary


def run(args):
    args.output.mkdir(mode=0o700)
    rows = []
    native = shutil.which("ardia")
    if not native:
        raise RuntimeError("Ardia CLI is required.")
    with tempfile.TemporaryDirectory(prefix="ardia-explore-") as tmp, fixture_server() as fixture, \
            (args.output / "trials.jsonl").open("x", buffering=1) as out:
        root = Path(tmp).resolve()
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("ORCA_") and k not in {"CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_TOOL_CALL_ID"}}
        env.update(ARDIA_BENCH_NATIVE=native, ARDIA_BENCH_TRACE=str(root / "discovery.jsonl"), ARDIA_BENCH_URLS="[]")
        (root / "control").mkdir()
        binaries, excluded = setup(root, args.output, env)
        planned_model_samples = sum(map(len, ORDER["screen"])) + 2 * 3  # Two orders of three transfer arms.
        (args.output / "manifest.json").write_text(json.dumps(
            {"codex": base.version(["codex", "--version"]), "ardia_cli": base.version([native, "--version"]),
             "ardia_app": base.ardia_app_version(), "model": args.model, "effort": args.effort,
             "timeout_s": args.timeout, "screen_orders": ORDER["screen"], "repeats": (2, 2),
             "model_samples_planned": planned_model_samples,
             "sources": {str(p.relative_to(base.ROOT)): base.sha(p.read_bytes()) for p in
                         (SCRIPT, THIN_SERVER, base.SCRIPT, base.PRODUCT_CLI, base.SERVER, base.CLI_SKILL,
                          base.PRODUCT_SKILL, base.ROOT / "ardia_tasks.py")}},
            indent=2) + "\n")
        serve = fixture.serve
        def observed(request):
            key, _, leaf = request.path.lstrip("/").partition("/")
            if (key in fixture.datasets and re.fullmatch(r"release-[0-3]", leaf)
                    and request.headers.get("Sec-Fetch-Dest") == "document"
                    and request.headers.get("Sec-Fetch-Mode") == "navigate"):
                with fixture.timeline.open("a") as stream:
                    stream.write(json.dumps({"event": "http_navigation", "ts": time.monotonic(),
                                             "page": LABELS[int(leaf[-1])]}) + "\n")
            return serve(request)

        fixture.serve = observed
        def collect(stage, arm, rep, slot, fixed=False):
            row = run_one(fixture, root, env, binaries, excluded, args, stage, arm, rep, slot, fixed)
            rows.append(row)
            if base.rate_limit_active(row):
                row["model_samples_not_run"] = planned_model_samples - sum(not trial["fixed"] for trial in rows)
            out.write(json.dumps(row) + "\n")
            print(stage, "fixed" if fixed else "model", rep, arm, row["status"], row["verified_ms"],
                  row["failures"], flush=True)
            if row["cleanup_failed"]:
                raise RuntimeError("Scoped cleanup failed. No next browser trial was started.")
            if base.rate_limit_active(row):
                print("Stopped before the next trial: Codex HTTP 429 backoff is still active.", flush=True)
            return row

        try:
            for slot, arm in enumerate(SCREEN, 1):
                collect("screen", arm, 0, slot, True)
            for rep, order in enumerate(ORDER["screen"], 1):
                for slot, arm in enumerate(order, 1):
                    if base.rate_limit_active(collect("screen", arm, rep, slot)):
                        return
            decision = choose(rows)
            selected = decision["selected"]
            transfer = (selected, "mcp", "official")
            decision["transfer_orders"] = (transfer, transfer[::-1])
            (args.output / "selection.json").write_text(json.dumps(decision, indent=2) + "\n")
            for slot, arm in enumerate((selected, "mcp", "official_fixed"), 1):
                collect("transfer", arm, 0, slot, True)
            for rep, order in enumerate(decision["transfer_orders"], 1):
                for slot, arm in enumerate(order, 1):
                    if base.rate_limit_active(collect("transfer", arm, rep, slot)):
                        return
        finally:
            (args.output / "summary.json").write_text(json.dumps(summaries(rows), indent=2) + "\n")


def main():
    if Path(sys.argv[0]).name == "ardia":
        if Path(sys.argv[0]).parent.name in {"official", "official_fixed"}:
            return official_native(sys.argv[1:])
        base.url_label = label
        return base.native_proxy(sys.argv[1:])
    if Path(sys.argv[0]).name == "ardia-agent-tools":
        base.url_label = label
        return base.cli_proxy(sys.argv[1:])
    if sys.argv[1:2] in (["--thin-proxy"], ["--full-proxy"]):
        base.url_label = label
        if sys.argv[1] == "--thin-proxy":
            base.SERVER = THIN_SERVER
        return base.mcp_proxy()
    if sys.argv[1:2] == ["--fixed-mcp"]:
        return fixed_mcp(sys.argv[2])
    if sys.argv[1:2] == ["--fixed-official"]:
        return fixed_official()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--summarize", type=Path)
    parser.add_argument("--model", default="gpt-6.2-astra")
    parser.add_argument("--effort", default="low")
    parser.add_argument("--timeout", type=int, default=45)
    parser.add_argument("--with-model", action="store_true",
                        help="Opt in to paid Codex trials with full local process access.")
    args = parser.parse_args()
    if args.summarize:
        rows = [json.loads(line) for line in args.summarize.read_text().splitlines()]
        print(json.dumps(summaries(rows), indent=2))
    elif args.output and args.timeout > 0 and args.with_model:
        run(args)
    else:
        parser.error("specify an unused --output directory with --with-model, or use --summarize")


if __name__ == "__main__":
    sys.exit(main())
