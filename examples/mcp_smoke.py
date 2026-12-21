#!/usr/bin/env python3
"""MCP protocol and live Ardia smoke test using a synthetic loopback page."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer

from demo import Handler

SERVER = Path(__file__).resolve().parents[1] / "ardia_mcp.py"

def main():
    with tempfile.TemporaryDirectory(prefix="ardia-mcp-smoke-") as state:
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                check(state, f"http://127.0.0.1:{server.server_port}")
            finally:
                server.shutdown()
                thread.join()

def check(state, origin):
    env = dict(os.environ, XDG_STATE_HOME=state)
    def request(i, method, params=None):
        return {"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}
    def tool(i, name, **kwargs):
        return request(i, "tools/call", {"name": name, "arguments": kwargs})
    calls = [request(1, "initialize", {"protocolVersion": "2025-11-25"}),
             {"jsonrpc": "2.0", "method": "notifications/initialized"},
             request(2,"tools/list"),
             tool(3,"ardia_read_page",url=origin+"/docs",selector="h1"),
             tool(4,"ardia_tasks_list"),
             tool(5,"ardia_read_page",url="file:///etc/passwd"),
             tool(6,"ardia_read_page",url=origin+"/docs",selector="-unsafe"),
             tool(7,"ardia_read_page",url=origin+"/docs",selector="#absent"),
             request(9,"ping"),
             tool(10,"ardia_recipes_list")]
    p = subprocess.run([sys.executable, str(SERVER)], input="".join(json.dumps(x)+"\n" for x in calls),
                       capture_output=True,text=True,check=True,env=env,timeout=90)
    rows = {x["id"]: x["result"] for x in map(json.loads,p.stdout.splitlines())}
    # Tool calls run concurrently, so check leftovers in a fresh server once every read has answered.
    after = subprocess.run([sys.executable, str(SERVER)], input="".join(json.dumps(x)+"\n" for x in (calls[0], tool(8,"ardia_tasks_list"))),
                           capture_output=True,text=True,check=True,env=env,timeout=30)
    rows.update({x["id"]: x["result"] for x in map(json.loads,after.stdout.splitlines())})
    assert len(rows) == 10 and rows[1]["protocolVersion"] == "2025-11-25"
    names = {tool["name"] for tool in rows[2]["tools"]}
    assert {"ardia_recipe_run", "ardia_recipe_save", "ardia_recipes_list"} <= names and rows[9] == {}
    assert json.loads(rows[10]["content"][0]["text"]) == {"recipes": []}
    assert "isError" not in rows[3]
    assert json.loads(rows[3]["content"][0]["text"])["data"]["text"] == "Install the CLI"
    assert rows[5]["isError"] and rows[6]["isError"] and rows[7]["isError"]
    assert json.loads(rows[8]["content"][0]["text"]) == {"tasks":[]}
    print("PASS: MCP initialize, list, scoped read, rejected URLs/flags, no leftover tasks")

if __name__ == "__main__":
    main()
