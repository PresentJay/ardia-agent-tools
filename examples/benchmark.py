#!/usr/bin/env python3
"""Measure local MCP read_page (open, read, close) without a model or live site."""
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
def client(directory, state):
    env = dict(os.environ, XDG_STATE_HOME=str(state))
    with subprocess.Popen([sys.executable, str(directory / "ardia_mcp.py")],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, env=env) as process:
        sequence = 0
        def call(method, params):
            nonlocal sequence
            sequence += 1
            payload = dict(jsonrpc="2.0", id=sequence, method=method, params=params)
            process.stdin.write(json.dumps(payload) + "\n")
            process.stdin.flush()
            answer = json.loads(process.stdout.readline())
            if answer.get("id") != sequence or "error" in answer:
                raise RuntimeError("Unexpected MCP response")
            if answer["result"].get("isError"):
                raise RuntimeError(answer["result"]["content"][0]["text"])
            return answer["result"]
        try:
            call("initialize", {"protocolVersion": "2025-11-25"})
            yield call
        finally:
            process.stdin.close()
            process.wait(timeout=10)

def read(client, url):
    result = client("tools/call", {"name": "ardia_read_page", "arguments": {"url": url, "selector": "h1"}})
    assert json.loads(result["content"][0]["text"])["data"]["text"] == "Install the CLI"

def stats(times):
    return {"n": len(times), "median_ms": round(statistics.median(times), 1),
            "p90_ms": round(sorted(times)[math.ceil(.90 * len(times)) - 1], 1)}

def run(url, state, rounds, baseline):
    from contextlib import ExitStack
    with ExitStack() as stack:
        clients = {"current": stack.enter_context(client(ROOT, state/"current"))}
        if baseline:
            clients["baseline"] = stack.enter_context(client(baseline, state/"baseline"))
        timings = {key: [] for key in clients}
        for c in clients.values():
            read(c, url)
        for round_id in range(rounds):
            order = list(clients)
            if round_id % 2:
                order.reverse()
            for key in order:
                start = time.perf_counter()
                read(clients[key], url)
                timings[key].append((time.perf_counter()-start)*1000)
        for c in clients.values():
            final = c("tools/call", {"name": "ardia_tasks_list", "arguments": {}})
            assert json.loads(final["content"][0]["text"]) == {"tasks": []}
        return {key: stats(values) for key, values in timings.items()}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-dir", type=Path, help="Path to a separate prior checkout")
    parser.add_argument("--rounds", type=int, default=15)
    args = parser.parse_args()
    if not 1 <= args.rounds <= 100:
        parser.error("--rounds must be from 1 to 100")
    with tempfile.TemporaryDirectory(prefix="ardia-bench-") as state:
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                out = run(f"http://127.0.0.1:{server.server_port}/docs",
                          Path(state), args.rounds, args.baseline_dir)
                print(json.dumps(out, indent=2))
            finally:
                server.shutdown()
                thread.join()

if __name__ == "__main__":
    main()
