"""Agent space contract against a fake `ardia` that models windows, tabs and groups.
No Ardia, network or account. Checks: the user's shown tab never changes (except an explicit
handoff), every task tab and group is gone after success, failure or timeout, and concurrent
calls never share a tab or group."""
from concurrent.futures import ThreadPoolExecutor
import io
import itertools
import json
import os
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import ardia_mcp as mcp
import ardia_tasks as tasks

USER_TABS = ["tab-user-1", "tab-user-2"]


class FakeArdia:
    def __init__(self):
        self.lock = threading.Lock()
        self.ids = itertools.count(1)
        self.tabs = {t: {"session": None, "url": "https://user.example"} for t in USER_TABS}
        self.order = list(USER_TABS)
        self.active = "tab-user-1"
        self.groups = {}
        self.shown = []        # the window's shown tab after every command
        self.mixed = []        # groups made from another session's tab
        self.barrier = None    # set to prove two reads are in flight at once

    def __call__(self, args, **kwargs):
        assert args[0] == "ardia"
        try:
            out, code = self.dispatch(args[1:])
        finally:
            with self.lock:
                self.shown.append(self.active)
        return subprocess.CompletedProcess(args, code, out, "")

    def dispatch(self, args):
        if args[0] == "browse":
            assert args[1] == "--session" and args[3] == "--pin-tab"
            session, rest = args[2], args[4:]
            if rest[:4] == ["--no-changes", "batch", "--bail", "--json"]:
                rows = []
                for step in map(json.loads, rest[4:]):
                    ok, result = self.step(session, step)
                    rows.append({"command": step, "success": ok, "result": result})
                    if not ok:
                        return json.dumps(rows), 1
                return json.dumps(rows), 0
            ok, result = self.step(session, rest[:-1] if rest[-1] == "--json" else rest)
            return json.dumps({"success": ok, "data": result}), 0 if ok else 1
        if args[:2] == ["groups", "create"]:
            tab, name = args[2], args[args.index("--name") + 1]
            with self.lock:
                if tab not in self.tabs:
                    return "", 1      # Ardia refuses a group for a tab that is gone
                if not name.endswith(self.tabs[tab]["session"][3:7]):
                    self.mixed.append(name)
                group = f"g-{next(self.ids)}"
                self.groups[group] = {"name": name, "color": args[args.index("--color") + 1], "tabs": [tab]}
            return json.dumps({"ok": True, "results": [{"op": "group.create", "group": group}]}), 0
        if args[:2] == ["windows", "--json"]:
            with self.lock:
                return json.dumps([{"id": "w-1", "tabs": [{"id": t, "active": t == self.active}
                                                          for t in self.order]}]), 0
        if args[:2] == ["tabs", "activate"]:
            with self.lock:
                if args[2] not in self.tabs:
                    return "", 1
                self.active = args[2]
            return "{}", 0
        raise AssertionError(f"unexpected ardia call {args}")

    def step(self, session, step):
        name = step[0]
        if name == "open":
            with self.lock:
                tab = f"tab-task-{next(self.ids)}"
                self.tabs[tab] = {"session": session, "url": step[1]}
                self.order.append(tab)
            if "/hang" in step[1]:
                raise subprocess.TimeoutExpired("ardia", 1)
            return True, {"background": True, "url": step[1]}
        if step == ["tab", "list"]:
            with self.lock:
                return True, {"tabs": [{"appTabId": t, "openedBy": v["session"]} for t, v in self.tabs.items()]}
        if name == "get":
            if step[1] == "url":
                return True, {"url": self.own(session)["url"]}
            if step[2] == "#missing":
                return False, None
            if step[2] == "#slow":
                raise subprocess.TimeoutExpired("ardia", 1)
            if step[2] == "#together":
                self.barrier.wait(timeout=5)
            return True, {"text": f"text of {self.own(session)['url']}"}
        if name == "close":
            with self.lock:
                mine = [t for t, v in self.tabs.items() if v["session"] == session]
                for t in mine:
                    del self.tabs[t]
                    self.order.remove(t)
                    for g in list(self.groups):
                        if t in self.groups[g]["tabs"]:
                            self.groups[g]["tabs"].remove(t)
                            if not self.groups[g]["tabs"]:
                                del self.groups[g]  # Ardia drops a group with its last tab
                if self.active in mine:
                    self.active = USER_TABS[0]
            return True, {"closed": True}
        if name == "snapshot":
            return True, {"refs": {}}
        raise AssertionError(f"unexpected step {step}")

    def own(self, session):
        with self.lock:
            return next(v for v in self.tabs.values() if v["session"] == session)

    def task_tabs(self):
        return [t for t, v in self.tabs.items() if v["session"]]


def page(label, url, selector="h1"):
    return {"label": label, "url": url, "fields": [{"name": "heading", "selector": selector}]}


class AgentSpace(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": scratch, "ARDIA_AGENT_TOOLS_GROUPS": "1"}))
        self.enterContext(patch.object(tasks, "cli", return_value="ardia"))
        self.fake = FakeArdia()
        self.enterContext(patch.object(tasks.subprocess, "run", side_effect=self.fake))

    def assertSpaceClean(self):
        self.assertEqual(set(self.fake.shown), {"tab-user-1"}, "the user's shown tab changed")
        self.assertEqual(self.fake.task_tabs(), [])
        self.assertEqual(self.fake.groups, {})
        self.assertEqual(self.fake.mixed, [])
        self.assertEqual(tasks.list_tasks(), {"tasks": []})

    def test_success_uses_a_named_colored_group(self):
        made = []
        create = self.fake.dispatch
        def spy(args):
            if args[:2] == ["groups", "create"]:
                made.append(args)
            return create(args)
        self.fake.dispatch = spy
        self.assertEqual(tasks.read_page("https://a.example/x", "h1")["data"], {"text": "text of https://a.example/x"})
        self.assertEqual(len(made), 1)
        self.assertTrue(made[0][made[0].index("--name") + 1].startswith("Agent · a.example · "))
        self.assertEqual(made[0][made[0].index("--color") + 1], tasks.GROUP_COLOR)
        self.assertIn("--unpinned", made[0])
        self.assertSpaceClean()

    def test_failure_and_timeouts_clean_up(self):
        with self.assertRaises(RuntimeError):
            tasks.read_page("https://a.example", "#missing")
        with self.assertRaises(subprocess.TimeoutExpired):
            tasks.read_page("https://a.example", "#slow")       # after the group exists
        with self.assertRaises(subprocess.TimeoutExpired):
            tasks.read_page("https://a.example/hang", "h1")     # while opening
        rows = tasks.read_plan([page("ok", "https://a.example"), page("bad", "https://b.example", "#missing"),
                                page("slow", "https://c.example", "#slow"), page("hang", "https://d.example/hang")])
        self.assertEqual([r.get("error") for r in rows["pages"]], [None, "read_failed", "read_failed", "read_failed"])
        with self.assertRaises(subprocess.TimeoutExpired):
            tasks.start("https://a.example/hang")
        self.assertSpaceClean()

    def test_concurrent_calls_never_share_tabs_or_groups(self):
        urls = [f"https://site{i}.example" for i in range(8)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            reads = list(pool.map(lambda u: tasks.read_page(u, "h1"), urls))
            plans = list(pool.map(lambda u: tasks.read_plan([page("a", u + "/a"), page("b", u + "/b")]), urls[:4]))
        self.assertEqual([r["data"]["text"] for r in reads], [f"text of {u}" for u in urls])
        for u, plan in zip(urls, plans):
            self.assertEqual([r["fields"]["heading"] for r in plan["pages"]], [f"text of {u}/a", f"text of {u}/b"])
        self.assertSpaceClean()

    def test_handoff_shows_the_tab_then_returns_the_user_and_keeps_the_task(self):
        task = tasks.start("https://a.example")["task"]
        self.assertEqual(set(self.fake.shown), {"tab-user-1"})
        tab = tasks.state(task)["tab"]
        self.assertEqual(tasks.handoff(task, "user"), {"task": task, "holder": "user", "tab": tab})
        self.assertEqual(self.fake.active, tab)
        for agent_step in (lambda: tasks.read(task, "h1"), lambda: tasks.snapshot(task), lambda: tasks.close(task)):
            with self.assertRaisesRegex(ValueError, "hand it back"):
                agent_step()
        self.assertEqual(tasks.handoff(task, "agent")["returned_user_to_previous_tab"], True)
        self.assertEqual(self.fake.active, "tab-user-1")
        self.assertEqual(tasks.state(task)["tab"], tab)
        self.assertEqual(tasks.read(task, "h1")["data"]["text"], "text of https://a.example")
        tasks.close(task)
        self.fake.shown = [s for s in self.fake.shown if s != tab]   # the user asked to see it
        self.assertSpaceClean()

    def test_handback_leaves_a_user_who_moved_on_where_they_are(self):
        task = tasks.start("https://a.example")["task"]
        tasks.handoff(task, "user")
        self.fake.active = "tab-user-2"
        self.assertEqual(tasks.handoff(task, "agent")["returned_user_to_previous_tab"], False)
        self.assertEqual(self.fake.active, "tab-user-2")
        tasks.close(task)

    def test_mcp_answers_two_calls_at_once(self):
        self.fake.barrier = threading.Barrier(2)
        out = io.StringIO()
        calls = [{"jsonrpc": "2.0", "id": i, "method": "tools/call",
                  "params": {"name": "ardia_read_page", "arguments": {"url": f"https://s{i}.example", "selector": "#together"}}}
                 for i in (1, 2)]
        mcp.serve([json.dumps(c) + "\n" for c in calls] + ["not json\n"], out)
        rows = {r["id"]: r for r in map(json.loads, out.getvalue().splitlines())}
        self.assertEqual(rows[None]["error"]["code"], -32700)
        for i in (1, 2):
            self.assertNotIn("isError", rows[i]["result"])
            self.assertEqual(json.loads(rows[i]["result"]["content"][0]["text"])["data"]["text"], f"text of https://s{i}.example")
        self.assertSpaceClean()

    def test_default_groups_tasks_but_keeps_reads_in_one_v07_batch(self):
        with patch.dict(os.environ, {"ARDIA_AGENT_TOOLS_GROUPS": ""}):
            with patch.object(tasks, "ardia") as sidebar:
                tasks.read_page("https://a.example", "h1")
                tasks.read_plan([page("a", "https://a.example")])
            sidebar.assert_not_called()
            task = tasks.start("https://a.example")["task"]
            self.assertEqual(len(self.fake.groups), 1)
            tasks.close(task)
        self.assertSpaceClean()

    def test_opt_out_turns_groups_off_everywhere(self):
        with patch.dict(os.environ, {"ARDIA_AGENT_TOOLS_GROUPS": "0"}):
            with patch.object(tasks, "ardia") as sidebar:
                tasks.read_page("https://a.example", "h1")
                task = tasks.start("https://a.example")["task"]
                tasks.close(task)
            sidebar.assert_not_called()
        self.assertSpaceClean()

if __name__ == "__main__":
    unittest.main()
