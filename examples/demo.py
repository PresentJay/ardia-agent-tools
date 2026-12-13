#!/usr/bin/env python3
"""Synthetic, offline smoke cases for Ardia Task."""
import argparse
from contextlib import contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading

TOOL = Path(__file__).resolve().parents[1] / "ardia-agent-tools"
PAGES = {
    "/docs": "<h1>Install the CLI</h1><p>Run the local setup steps.</p>",
    "/old": "<h1>Release 1.0</h1><p>Initial export support.</p>",
    "/new": "<h1>Release 1.1</h1><p id='note'>Added CSV preview.</p>",
    "/status": "<h1>Build status</h1><p id='status'>Ready for review</p><p>Build fixture only.</p>",
}

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path not in PAGES:
            self.send_error(404)
            return
        body = ("<!doctype html><html lang='en'><title>Ardia Task demo</title><main>"
                + PAGES[self.path] + "</main></html>").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

@contextmanager
def task(call, url):
    task_id = call("start", url)["task"]
    try:
        yield task_id
    finally:
        assert call("close", task_id)["closed"] == task_id

def read(call, root, page, selector, expected):
    with task(call, root + page) as task_id:
        result = call("read", task_id, selector)
        if expected not in json.dumps(result):
            raise AssertionError(f"{page}: expected {expected!r} for {selector!r}")
        return expected

def docs(call, root):
    print("docs:", read(call, root, "/docs", "h1", "Install the CLI"))

def compare(call, root):
    result = call("plan", "--page", "old", root + "/old", "heading=main h1",
                  "--page", "new", root + "/new", "heading=main h1", "note=#note")
    expected = [
        {"label": "old", "ok": True, "fields": {"heading": "Release 1.0"}, "truncated_fields": []},
        {"label": "new", "ok": True, "fields": {"heading": "Release 1.1", "note": "Added CSV preview."},
         "truncated_fields": []},
    ]
    assert result == {"pages": expected}, "Compact plan returned unexpected fields"
    print("compare: Release 1.0 → Release 1.1 · Added CSV preview.")

def handoff(call, root):
    with task(call, root + "/status") as task_id:
        first = call("snapshot", task_id)
        assert "Build status" in json.dumps(first)
        second = call("read", task_id, "#status")
        assert "Ready for review" in json.dumps(second)
        print("handoff: resumed the same task; status = Ready for review")

def command(env, *args):
    result = subprocess.run([str(TOOL), *args], env=env, check=True, capture_output=True,
                            text=True, timeout=60)
    return json.loads(result.stdout)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=["docs", "compare", "handoff", "all"])
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ardia-agent-tools-demo-") as state:
        call = partial(command, dict(os.environ, XDG_STATE_HOME=state))
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                root = f"http://127.0.0.1:{server.server_port}"
                cases = {"docs": docs, "compare": compare, "handoff": handoff}
                for case in cases.values() if args.case == "all" else [cases[args.case]]:
                    case(call, root)
                assert call("list") == {"tasks": []}, "Demo left tracked tasks behind"
                print("cleanup: no tracked tasks remain")
            except subprocess.CalledProcessError as error:
                if error.stderr:
                    print(error.stderr.strip())
                raise
            finally:
                server.shutdown()
                thread.join()

if __name__ == "__main__":
    main()
