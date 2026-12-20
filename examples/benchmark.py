#!/usr/bin/env python3
"""Measure local MCP reads (open, read, close), concurrent reads and doctor without a model or live site."""
import argparse
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import threading
import time

from demo import Handler

ROOT = Path(__file__).resolve().parents[1]

@contextmanager
def client(directory, state, env=None):
    env = dict(os.environ, XDG_STATE_HOME=str(state), **(env or {}))
    with subprocess.Popen([sys.executable, str(directory / "ardia_mcp.py")],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, env=env) as process:
        sequence = 0
        def call(method, params, together=1):
            """Send `together` identical requests before reading any answer."""
            nonlocal sequence
            ids = []
            for _ in range(together):
                sequence += 1
                ids.append(sequence)
                process.stdin.write(json.dumps(dict(jsonrpc="2.0", id=sequence, method=method, params=params)) + "\n")
            process.stdin.flush()
            answers = {}
            for _ in ids:
                answer = json.loads(process.stdout.readline())
                answers[answer.get("id")] = answer
            if sorted(answers) != ids or any("error" in a for a in answers.values()):
                raise RuntimeError("Unexpected MCP response")
            for a in answers.values():
                if a["result"].get("isError"):
                    raise RuntimeError(a["result"]["content"][0]["text"])
            return answers[ids[0]]["result"]
        try:
            call("initialize", {"protocolVersion": "2025-11-25"})
            yield call
        finally:
            process.stdin.close()
            process.wait(timeout=10)

def text(result):
    return json.loads(result["content"][0]["text"])

def read(client, root, together=1):
    result = client("tools/call", {"name": "ardia_read_page", "arguments": {"url": root + "/docs", "selector": "h1"}}, together)
    assert text(result)["data"]["text"] == "Install the CLI"

def plan(client, root):
    pages = [{"label": k, "url": root + "/" + k, "fields": [{"name": "h", "selector": "main h1"}]} for k in ("old", "new")]
    rows = text(client("tools/call", {"name": "ardia_read_plan", "arguments": {"pages": pages}}))["pages"]
    assert [r["fields"]["h"] for r in rows] == ["Release 1.0", "Release 1.1"]

def doctor(client, root):
    assert "checks" in text(client("tools/call", {"name": "ardia_doctor", "arguments": {}}))

CASES = {"read_page": read, "read_plan": plan, "concurrent_2_reads": lambda c, r: read(c, r, 2), "doctor": doctor}

def stats(times):
    return {"n": len(times), "median_ms": round(statistics.median(times), 1),
            "p90_ms": round(sorted(times)[math.ceil(.90 * len(times)) - 1], 1)}

def run(root, state, rounds, baseline, cases):
    from contextlib import ExitStack
    with ExitStack() as stack:
        clients = {"current": stack.enter_context(client(ROOT, state/"current")),
                   "current_groups_off": stack.enter_context(client(ROOT, state/"off", {"ARDIA_AGENT_TOOLS_GROUPS": "0"})),
                   "current_reads_grouped": stack.enter_context(client(ROOT, state/"on", {"ARDIA_AGENT_TOOLS_GROUPS": "1"}))}
        if baseline:
            clients["baseline"] = stack.enter_context(client(baseline, state/"baseline"))
        out = {}
        for case in cases:
            timings = {key: [] for key in clients}
            for c in clients.values():
                CASES[case](c, root)
            for round_id in range(rounds):
                order = list(clients)
                order = order[round_id % len(order):] + order[:round_id % len(order)]
                for key in order:
                    start = time.perf_counter()
                    CASES[case](clients[key], root)
                    timings[key].append((time.perf_counter()-start)*1000)
            out[case] = {key: stats(values) for key, values in timings.items()}
        for c in clients.values():
            assert text(c("tools/call", {"name": "ardia_tasks_list", "arguments": {}})) == {"tasks": []}
        return out

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-dir", type=Path, help="Path to a separate prior checkout")
    parser.add_argument("--rounds", type=int, default=15)
    parser.add_argument("--case", choices=list(CASES), action="append", help="default: read_page")
    args = parser.parse_args()
    if not 1 <= args.rounds <= 100:
        parser.error("--rounds must be from 1 to 100")
    with tempfile.TemporaryDirectory(prefix="ardia-bench-") as state:
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                out = run(f"http://127.0.0.1:{server.server_port}",
                          Path(state), args.rounds, args.baseline_dir, args.case or ["read_page"])
                print(json.dumps(out, indent=2))
            finally:
                server.shutdown()
                thread.join()

if __name__ == "__main__":
    main()
