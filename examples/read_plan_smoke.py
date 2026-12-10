#!/usr/bin/env python3
"""Live read-plan smoke and browser-operation comparison on two loopback pages."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import time
import uuid

from benchmark import ROOT, client, stats
from compare_cli import raw, tab_count
from demo import Handler

def native(page, batched):
    ident = "ardia-plan-bench-" + uuid.uuid4().hex
    steps = [["open", page["url"]],
             *(["get", "text", f["selector"]] for f in page["fields"]), ["close"]]
    closed = False
    try:
        if batched:
            rows = json.loads(raw(ident, "batch", "--bail", "--json", *(json.dumps(s) for s in steps)))
            assert [r["command"] for r in rows] == steps
            assert all(r["success"] for r in rows) and rows[-1]["result"]["closed"]
            closed = True
            return [r["result"]["text"] for r in rows[1:-1]]
        raw(ident, *steps[0])
        return [json.loads(raw(ident, *s, "--json"))["data"]["text"] for s in steps[1:-1]]
    finally:
        if not closed:
            raw(ident, "close")

def read(call, pages):
    result = call("tools/call", {"name": "ardia_read_plan", "arguments": {"pages": pages}})
    return json.loads(result["content"][0]["text"])["pages"]

def suite(call, root, rounds):
    pages = [{"label": label, "url": root + "/" + label,
              "fields": [{"name": "version", "selector": "h1"}, {"name": "note", "selector": "main p"}]}
             for label in ("old", "new")]
    expected = [["Release 1.0", "Initial export support."], ["Release 1.1", "Added CSV preview."]]
    def mcp():
        rows = read(call, pages)
        assert [r["label"] for r in rows] == ["old", "new"] and all(r["ok"] for r in rows)
        return [[r["fields"]["version"], r["fields"]["note"]] for r in rows]
    with ThreadPoolExecutor(max_workers=2) as pool:
        methods = {
            "cli_separate_serial": lambda: [native(p, False) for p in pages],
            "cli_batches_parallel": lambda: list(pool.map(lambda p: native(p, True), pages)),
            "mcp_plan": mcp,
        }
        values = {name: [] for name in methods}
        for method in methods.values():
            assert method() == expected
        order = list(methods)
        for n in range(rounds):
            for name in order[n % 3:] + order[:n % 3]:
                start = time.perf_counter()
                assert methods[name]() == expected
                values[name].append((time.perf_counter() - start)*1000)
    # One missing selector does not suppress the other page's result.
    bad = {**pages[0], "fields": [{"name": "missing", "selector": "#not-present"}]}
    result = read(call, [bad, pages[1]])
    assert result[0]["error"] == "read_failed"
    assert result[1]["ok"] and result[1]["fields"]["version"] == "Release 1.1"
    ledger = call("tools/call", {"name": "ardia_tasks_list", "arguments": {}})
    assert json.loads(ledger["content"][0]["text"]) == {"tasks": []}
    assert all(tab_count(page["url"]) == 0 for page in pages)
    return {"timings": {key: stats(rows) for key, rows in values.items()},
            "native_cli_invocations": {"cli_separate_serial": 8, "cli_batches_parallel": 2, "mcp_plan": 2},
            "mcp_calls": 1, "partial_failure": "passed", "tracked_fixture_tabs": 0}

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--rounds", type=int, default=12)
    args = p.parse_args()
    if not 1 <= args.rounds <= 100:
        p.error("--rounds must be from 1 to 100")
    with tempfile.TemporaryDirectory(prefix="ardia-plan-") as state:
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                root = f"http://127.0.0.1:{server.server_port}"
                with client(ROOT, Path(state)) as call:
                    print(json.dumps(suite(call, root, args.rounds), indent=2))
            finally:
                server.shutdown()
                t.join()

if __name__ == "__main__":
    main()
