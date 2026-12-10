#!/usr/bin/env python3
"""Compare one Ardia read across the official CLI and this project's MCP."""
import argparse
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import uuid

from benchmark import ROOT, client, stats
from demo import Handler

EXPECTED = "Install the CLI"
METHODS = ("cli_separate", "cli_batch", "cli_read", "task_mcp")

def raw(session, *args):
    return subprocess.run(["ardia", "browse", "--session", session, "--pin-tab",
                           *args], check=True, capture_output=True, text=True, timeout=25).stdout

def run(method, url, call):
    task = "compare-" + uuid.uuid4().hex
    if method == "task_mcp":
        result = call("tools/call", {"name": "ardia_read_page",
                                    "arguments": {"url": url, "selector": "h1"}})
        assert json.loads(result["content"][0]["text"])["data"]["text"] == EXPECTED
        return
    try:
        if method == "cli_read":
            data = json.loads(raw(task, "read", url, "-s", "h1", "--json"))
            pages = data["data"]["pages"]
            assert data["success"] and len(pages) == 1 and pages[0]["source"] == "browser"
            assert pages[0]["text"].removeprefix("# ") == EXPECTED
        elif method == "cli_batch":
            steps = [["open", url], ["get", "text", "h1"], ["close"]]
            rows = json.loads(raw(task, "batch", "--bail", "--json", *(json.dumps(x) for x in steps)))
            assert [r["command"] for r in rows] == steps and all(r["success"] for r in rows)
            assert rows[1]["result"]["text"] == EXPECTED and rows[2]["result"]["closed"]
        else:
            raw(task, "open", url)
            assert json.loads(raw(task, "get", "text", "h1", "--json"))["data"]["text"] == EXPECTED
            raw(task, "close")
    except Exception:
        raw(task, "close")
        raise

def tab_count(url):
    # The CLI can list other tabs; only count synthetic fixture URLs, never print unrelated results.
    result = raw("compare-inventory-" + uuid.uuid4().hex, "tab", "list", "--json")
    return result.count(url)

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--rounds", type=int, default=20)
    args = p.parse_args()
    if not 1 <= args.rounds <= 100:
        p.error("--rounds must be from 1 to 100")
    with tempfile.TemporaryDirectory(prefix="ardia-compare-") as state:
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/docs"
                elapsed = {key: [] for key in METHODS}
                with client(ROOT, Path(state)) as call:
                    for method in METHODS:
                        run(method, url, call)
                        assert tab_count(url) == 0, f"{method}: fixture tab still listed after warm-up"
                    for i in range(args.rounds):
                        order = METHODS[i % 4:] + METHODS[:i % 4]
                        if i % 8 >= 4:
                            order = order[::-1]
                        for method in order:
                            start = time.perf_counter()
                            run(method, url, call)
                            elapsed[method].append((time.perf_counter() - start) * 1000)
                    ledger = call("tools/call", {"name": "ardia_tasks_list", "arguments": {}})
                    assert json.loads(ledger["content"][0]["text"]) == {"tasks": []}
                assert tab_count(url) == 0, "Fixture tabs still listed after measurement"
                print(json.dumps({key: stats(t) for key, t in elapsed.items()}, indent=2))
            finally:
                server.shutdown()
                worker.join()

if __name__ == "__main__":
    main()
