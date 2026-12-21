#!/usr/bin/env python3
"""Verify saved recipes with real Ardia tabs and a temporary foreground hook runner."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "ardia-agent-tools"
sys.path.insert(0, str(ROOT))
import ardia_actions as actions
import ardia_mcp as mcp
import ardia_tasks as tasks


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/hit":
            self.server.clicks += 1
            self.send_response(204)
            self.end_headers()
            return
        if self.path != "/recipe":
            self.send_error(404)
            return
        button = ('<button type="button" id="%s" onclick="show()">Show details</button>')
        buttons = button % self.server.locator
        if self.server.ambiguous:
            buttons += button % "another"
        html = (f'<!doctype html><title>Recipe fixture</title><main>{buttons}<p id="status">Welcome</p></main>'
                f'<script>function show() {{document.querySelector("#status").textContent = '
                f'{json.dumps(self.server.message)}; fetch("/hit");}}</script>').encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html)))
        self.end_headers()
        self.wfile.write(html)


def cli(*args):
    return subprocess.run([str(CLI), *args], capture_output=True, text=True, timeout=25, check=True).stdout


def shown():
    return {w["id"]: [t["id"] for t in w["tabs"] if t.get("active")]
            for w in json.loads(tasks.ardia("windows", "--json"))}


def record(name, url, locator, strict=False):
    task = mcp.run("ardia_task_start", {"url": url, "record": True, "strict": strict})["task"]
    try:
        with patch.object(actions, "approve", return_value="approved") as approval:
            result = mcp.run("ardia_task_act", {"task": task, "action": "click", "target": "#" + locator})
            assert result["ok"], result
            assert approval.call_count == int(strict)
        assert json.loads(cli("recipe-save", name, task, "#status"))["status"] == "saved"
    finally:
        tasks.close(task)


def scheduled(server, home):
    config = home / "config"
    config.mkdir()
    (config / "hooks.json").write_text(json.dumps({"hooks": [{
        "name": "recipe-check", "every": "1m", "run": [str(CLI), "recipe-run", "fixture", "--hook"]
    }]}))
    configured = json.loads(tasks.ardia("hooks", "list", "--data-dir", str(home), "--json"))
    assert configured["hooks"][0]["every"] == 60 and configured["agent"]["loaded"] is False, configured
    logfile = home / "hooks.log"
    clicks = server.clicks
    with logfile.open("w") as out:
        runner = subprocess.Popen([tasks.cli(), "hooks", "run", "--data-dir", str(home), "--log", "-"],
                                  stdout=out, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 145
            while time.monotonic() < deadline and runner.poll() is None:
                if server.clicks == clicks + 1:
                    server.message = "Available"
                if '"observation_changed": true' in logfile.read_text():
                    break
                time.sleep(0.25)
            log = logfile.read_text()
            assert server.clicks == clicks + 2 and log.count('"status": "changed"') == 1, log
            assert '"status": "unchanged"' not in log, log
            print("PASS foreground Ardia schedule ran twice and emitted only one change", flush=True)
        finally:
            runner.terminate()
            runner.wait(timeout=10)


def main():
    with (tempfile.TemporaryDirectory(prefix="ardia-recipes-") as directory,
          patch.dict(os.environ, {"XDG_STATE_HOME": directory, "ARDIA_AGENT_TOOLS_GROUPS": "0",
                                  "ARDIA_AGENT_TOOLS_STRICT": "0"}),
          ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        server.locator, server.message, server.ambiguous, server.clicks = "details", "Ready", False, 0
        url = f"http://127.0.0.1:{server.server_port}/recipe"
        before = shown()
        try:
            record("fixture", url, server.locator)
            assert json.loads(cli("recipe-run", "fixture"))["status"] == "unchanged"
            assert not cli("recipe-run", "fixture", "--hook")
            server.locator = "new-details"
            repaired = json.loads(cli("recipe-run", "fixture"))
            assert repaired["status"] == "changed" and repaired["observation_changed"] is False, repaired
            assert repaired["repairs"] == [{"step": 1, "before": "#details", "after": "#new-details",
                                            "role": "button", "text": "Show details"}], repaired
            assert json.loads(cli("recipe-run", "fixture"))["repairs"] == []
            server.locator, server.ambiguous = "ambiguous", True
            clicks = server.clicks
            stopped = mcp.run("ardia_recipe_run", {"name": "fixture"})
            assert stopped["status"] == "stopped" and "text and role" in stopped["reason"], stopped
            assert server.clicks == clicks and not cli("recipe-run", "fixture", "--hook")
            server.locator, server.ambiguous = "new-details", False
            assert json.loads(cli("recipe-run", "fixture"))["status"] == "unchanged"
            print("PASS unique selector recovery persisted and ambiguous recovery refused", flush=True)

            record("strict-fixture", url, server.locator, strict=True)
            clicks = server.clicks
            with patch.object(actions, "approve", return_value="denied") as deny:
                stopped = mcp.run("ardia_recipe_run", {"name": "strict-fixture"})
            assert stopped["status"] == "stopped" and stopped["reason"] == "denied", stopped
            assert deny.call_count == 1 and server.clicks == clicks
            assert not cli("recipe-run", "strict-fixture", "--hook")
            print("PASS fresh strict approval denied and no click reached the page", flush=True)

            scheduled(server, Path(directory))
            assert shown() == before and tasks.list_tasks() == {"tasks": []}
            assert not any(t.get("url") == url for w in json.loads(tasks.ardia("windows", "--json")) for t in w["tabs"])
        finally:
            server.shutdown()
    print("RECIPE CHECK PASS", flush=True)


if __name__ == "__main__":
    main()
