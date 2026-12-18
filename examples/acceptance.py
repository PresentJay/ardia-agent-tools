#!/usr/bin/env python3
"""Clean-install acceptance: does a plain-language request pick the right Ardia tool?

Opt-in and local: it starts a real Claude Code or Codex session (model usage) and a
running Ardia. It serves only the synthetic loopback fixture from demo.py, and the
prompts never name a tool. CI runs the offline parts in tests/test_acceptance.py.

  python3 examples/acceptance.py --agent claude [--model haiku] [--case read]
  python3 examples/acceptance.py --agent codex  [--model MODEL]
"""
import argparse
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from demo import Handler

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ardia_mcp  # noqa: E402

TOOLS = sorted(ardia_mcp.TOOLS)
CLAUDE_PREFIX = "mcp__plugin_ardia-agent-tools_ardia-agent-tools__"
# (prompt, tools that count as the right choice, text the answer must contain)
CASES = {
    "read": ("Use Ardia to read the main heading on {origin}/docs without switching my tab.",
             {"ardia_read_page", "ardia_read_plan"}, ["Install the CLI"]),
    "compare": ("In Ardia, compare the headings on {origin}/old and {origin}/new. Keep my tab where it is.",
                {"ardia_read_plan"}, ["Release 1.0", "Release 1.1"]),
    "doctor": ("Check my Ardia setup and tell me if anything needs fixing.", {"ardia_doctor"}, []),
}


def claude_command(prompt, model):
    # --plugin-dir loads this checkout as the plugin; --setting-sources project keeps the
    # user's own plugins and settings out, so only this package can answer.
    cmd = ["claude", "-p", prompt, "--plugin-dir", str(ROOT), "--setting-sources", "project",
           "--output-format", "stream-json", "--verbose", "--no-session-persistence",
           "--allowedTools", *(CLAUDE_PREFIX + t for t in TOOLS)]
    return cmd + (["--model", model] if model else [])


def codex_command(prompt, model, state):
    server = (f'{{command = {json.dumps(sys.executable)}, args = [{json.dumps(str(ROOT / "ardia_mcp.py"))}], '
              f'env = {{XDG_STATE_HOME = {json.dumps(str(state))}}}}}')
    skill = (ROOT / "skills/ardia-agent-tools/SKILL.md").read_text()
    cmd = ["codex", "-a", "never", "exec", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check",
           "--json", "-s", "read-only", "-c", "mcp_servers.ardia-agent-tools=" + server,
           "-c", "developer_instructions=" + json.dumps(skill)]
    return cmd + (["-m", model] if model else []) + [prompt]


def parse_claude(output):
    tools, answer, info = [], "", {}
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            info = {"model": event.get("model"), "permission_mode": event.get("permissionMode"),
                    "client_version": event.get("claude_code_version"),
                    "mcp_servers": event.get("mcp_servers")}
        elif event.get("type") == "assistant":
            for part in event.get("message", {}).get("content", []):
                if part.get("type") == "tool_use":
                    name = part.get("name", "")
                    tools.append(name[len(CLAUDE_PREFIX):] if name.startswith(CLAUDE_PREFIX) else "other:" + name)
        elif event.get("type") == "result":
            answer = event.get("result") or ""
    return tools, answer, info


def parse_codex(output):
    tools, answer = [], ""
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        item = event.get("item", {})
        if event.get("type") != "item.completed":
            continue
        if item.get("type") == "mcp_tool_call":
            tool = item.get("tool", "")
            tools.append(tool if item.get("server") == "ardia-agent-tools" else "other:" + tool)
        elif item.get("type") == "command_execution":
            tools.append("other:shell")
        elif item.get("type") == "agent_message":
            answer = item.get("text") or answer
    return tools, answer, {}


def grade(case, tools, answer, leftover_tasks):
    _, expected, must_say = CASES[case]
    ardia = [t for t in tools if not t.startswith("other:")]
    return {"selected": ardia[:1], "tool_ok": bool(ardia) and ardia[0] in expected,
            "answer_ok": all(text in answer for text in must_say),
            "tasks_closed": not leftover_tasks, "other_tools": [t for t in tools if t.startswith("other:")]}


def version(cmd):
    try:
        return subprocess.run([cmd, "--version"], capture_output=True, text=True, timeout=20).stdout.strip()
    except OSError:
        return None


def run(agent, case, model, origin, timeout):
    with tempfile.TemporaryDirectory(prefix="ardia-accept-") as scratch:
        state, work = Path(scratch, "state"), Path(scratch, "work")
        state.mkdir()
        work.mkdir()
        prompt = CASES[case][0].format(origin=origin)
        cmd = claude_command(prompt, model) if agent == "claude" else codex_command(prompt, model, state)
        started = time.monotonic()
        p = subprocess.run(cmd, cwd=work, capture_output=True, text=True, timeout=timeout,
                           env=dict(os.environ, XDG_STATE_HOME=str(state)), stdin=subprocess.DEVNULL)
        seconds = round(time.monotonic() - started, 1)
        tools, answer, info = (parse_claude if agent == "claude" else parse_codex)(p.stdout)
        leftover = list((state / "ardia-workflow").glob("aw-*"))
        return {"agent": agent, "agent_version": version(agent), "case": case, "exit": p.returncode,
                "seconds": seconds, "model": model or "client default", **info, **grade(case, tools, answer, leftover),
                "permissions": "allowlisted ardia tools only" if agent == "claude" else "codex -a never -s read-only"}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent", choices=("claude", "codex"), required=True)
    parser.add_argument("--case", choices=sorted(CASES), action="append")
    parser.add_argument("--model")
    parser.add_argument("--timeout", type=int, default=240)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        origin = f"http://127.0.0.1:{server.server_port}"
        rows = [run(args.agent, case, args.model, origin, args.timeout) for case in args.case or sorted(CASES)]
        server.shutdown()
    for row in rows:
        print(json.dumps(row, ensure_ascii=False))
    passed = all(r["tool_ok"] and r["answer_ok"] and r["tasks_closed"] for r in rows)
    print("PASS" if passed else "FAIL", f"{sum(r['tool_ok'] for r in rows)}/{len(rows)} picked the expected tool")
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
