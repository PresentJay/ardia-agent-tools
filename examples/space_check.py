#!/usr/bin/env python3
"""Opt-in check against your running Ardia: agent tasks get their own sidebar group, the tab
you are looking at never changes, and every task tab and group is gone after success, failure,
timeout and concurrent calls. Uses synthetic loopback pages only. --handoff also shows one task
tab to you for a moment and then puts your previous tab back."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["XDG_STATE_HOME"] = tempfile.mkdtemp(prefix="ardia-space-")
os.environ["ARDIA_AGENT_TOOLS_GROUPS"] = "1"
import ardia_tasks as tasks  # noqa: E402
from demo import Handler, PAGES  # noqa: E402


class Slow(Handler):
    def do_GET(self):
        if self.path == "/hang":
            time.sleep(15)
        return super().do_GET()


def shown():
    """Each window's shown tab. Reads tab IDs only."""
    return {w["id"]: next((t["id"] for t in w["tabs"] if t.get("active")), None)
            for w in json.loads(tasks.ardia("windows", "--json"))}


def fixture_leftovers(origin):
    tabs = [t["id"] for w in json.loads(tasks.ardia("windows", "--json"))
            for t in w["tabs"] if (t.get("url") or "").startswith(origin)]
    groups = [g["id"] for g in json.loads(tasks.ardia("groups", "--json")) if g["name"].startswith("Agent · 127.0.0.1")]
    return tabs, groups


class Watch(threading.Thread):
    """Poll the shown tabs while cases run; any change is a failure."""
    def __init__(self, expected):
        super().__init__(daemon=True)
        self.expected, self.changes, self.samples = expected, [], 0
        self.stop, self.paused = threading.Event(), threading.Event()

    def run(self):
        while not self.stop.is_set():
            if not self.paused.is_set():
                now = shown()
                self.samples += 1
                if now != self.expected and not self.paused.is_set():
                    self.changes.append(now)
            time.sleep(0.05)


def check(name, ok, detail=""):
    print(("PASS" if ok else "FAIL"), name, detail)
    return ok


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--handoff", action="store_true", help="also show one task tab to you, then restore yours")
    args = parser.parse_args()
    results = []
    with ThreadingHTTPServer(("127.0.0.1", 0), Slow) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        origin = f"http://127.0.0.1:{server.server_port}"
        before = shown()
        watch = Watch(before)
        watch.start()
        try:
            # While a task is open its group is in the sidebar, named and colored.
            task = tasks.start(origin + "/docs")["task"]
            group = tasks.state(task).get("group")
            live = [g for g in json.loads(tasks.ardia("groups", "--json")) if g["id"] == group]
            results.append(check("task group in sidebar", bool(live) and live[0]["color"] == tasks.GROUP_COLOR
                                 and live[0]["name"] == tasks.group_name(task, origin) and len(live[0]["tabs"]) == 1,
                                 live[0]["name"] if live else "missing"))
            if args.handoff:
                watch.paused.set()
                tab = tasks.handoff(task, "user")["tab"]
                time.sleep(0.5)
                results.append(check("handoff shows the task tab", tab in shown().values()))
                back = tasks.handoff(task, "agent")
                time.sleep(0.5)
                results.append(check("hand back restores your tab", shown() == before and back["returned_user_to_previous_tab"]))
                watch.paused.clear()
            results.append(check("task keeps state", "Install the CLI" in json.dumps(tasks.read(task, "h1"))))
            tasks.close(task)

            t0 = time.perf_counter()
            results.append(check("read_page success", tasks.read_page(origin + "/docs", "h1")["data"]["text"] == "Install the CLI"))
            try:
                tasks.read_page(origin + "/docs", "#absent")
                results.append(check("read_page failure", False))
            except RuntimeError:
                results.append(check("read_page failure raised", True))
            tasks.TIMEOUT = 3
            try:
                tasks.read_page(origin + "/hang", "h1")
                results.append(check("read_page timeout", False))
            except subprocess.TimeoutExpired:
                results.append(check("read_page timeout raised", True))
            tasks.TIMEOUT = 25
            plan = tasks.read_plan([{"label": "ok", "url": origin + "/status", "fields": [{"name": "s", "selector": "#status"}]},
                                    {"label": "bad", "url": origin + "/docs", "fields": [{"name": "s", "selector": "#absent"}]}])
            results.append(check("read_plan partial failure", [r["ok"] for r in plan["pages"]] == [True, False]))
            with ThreadPoolExecutor(max_workers=4) as pool:
                pages = [p for p in PAGES]
                reads = list(pool.map(lambda p: tasks.read_page(origin + p, "h1")["data"]["text"], pages))
            results.append(check("4 concurrent reads, own tabs", len(set(reads)) == 4, json.dumps(reads)))
            print(f"cases took {time.perf_counter() - t0:.1f} s")
        finally:
            watch.stop.set()
            watch.join()
            time.sleep(0.5)
            tabs, groups = fixture_leftovers(origin)
            results.append(check("your shown tab never changed", not watch.changes and shown() == before,
                                 f"{watch.samples} samples, {len(watch.changes)} changes"))
            results.append(check("no task tabs or groups left", not tabs and not groups, f"tabs={tabs} groups={groups}"))
            results.append(check("no tracked tasks left", tasks.list_tasks() == {"tasks": []}))
            server.shutdown()
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
