"""Offline contract checks. No Network, Ardia, or account required."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ardia_mcp as mcp
import ardia_tasks as tasks

ROOT = Path(__file__).resolve().parents[1]

class TaskContract(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": scratch}))

    def test_batch_returns_only_requested_data_and_closes(self):
        seen = []
        def browser(task, *args, **_):
            seen.append((task, args))
            if args[0] == "close":
                return "{}"
            self.assertEqual(args[:4], ("--no-changes", "batch", "--bail", "--json"))
            steps = [json.loads(x) for x in args[4:]]
            self.assertEqual(steps, [["open", "https://example.com"], ["get", "text", "h1"]])
            return json.dumps([{"command": steps[0], "success": True, "result": {"title": "not returned"}},
                               {"command": steps[1], "success": True, "result": {"text": "Fixture"}}])
        with patch.object(tasks, "call", side_effect=browser):
            self.assertEqual(tasks.read_page("https://example.com", "h1")["data"], {"text": "Fixture"})
        self.assertEqual([args[0] for _, args in seen], ["--no-changes", "close"])
        self.assertEqual(seen[0][0], seen[1][0])
        self.assertEqual(tasks.list_tasks(), {"tasks": []})

    def test_read_failure_is_cleaned_up(self):
        with patch.object(tasks, "call", side_effect=[RuntimeError("read failed"), "{}"]) as browser:
            with self.assertRaisesRegex(RuntimeError, "read failed"):
                tasks.read_page("https://example.com")
        self.assertEqual(browser.call_count, 2)
        self.assertEqual(tasks.list_tasks(), {"tasks": []})

    def test_unknown_id_and_file_urls_do_not_invoke_ardia(self):
        with patch.object(tasks, "call") as browser:
            with self.assertRaises(ValueError):
                tasks.close("aw-1234567890abcdef")
            with self.assertRaises(ValueError):
                tasks.read_page("file:///tmp/fixture")
        browser.assert_not_called()


def fixture(label):
    return {"label": label, "url": "https://example.com",
            "fields": [{"name": "heading", "selector": "h1"}, {"name": "status", "selector": "#status"}]}

def batch_fixture(args):
    steps = [json.loads(v) for v in args[4:]]
    values = [{"background": True}, {"text": "Preview"}, {"text": "Ready"}, {"closed": True}]
    return json.dumps([{"command": step, "success": True, "result": val}
                       for step, val in zip(steps, values)])

class PlanContract(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": scratch}))
        self.enterContext(patch.object(tasks, "cli", return_value="ardia"))

    def test_two_batches_same_order_no_separate_closes(self):
        with patch.object(tasks, "call", side_effect=lambda task, *a: batch_fixture(a)) as call:
            rows = mcp.run("ardia_read_plan", {"pages": [fixture("old"), fixture("new")]})["pages"]
        self.assertEqual([r["label"] for r in rows], ["old", "new"])
        self.assertEqual([r["fields"] for r in rows], [{"heading": "Preview", "status": "Ready"}]*2)
        self.assertEqual(call.call_count, 2)
        self.assertEqual(len({c.args[0] for c in call.call_args_list}), 2)
        for c in call.call_args_list:
            self.assertEqual(c.args[1:5], ("--no-changes", "batch", "--bail", "--json"))
            steps = [json.loads(v) for v in c.args[5:]]
            self.assertEqual(steps, [["open", "https://example.com"], ["get", "text", "h1"],
                                     ["get", "text", "#status"], ["close"]])
        self.assertEqual(tasks.list_tasks(), {"tasks": []})

    def test_failure_attempts_close_and_preserves_task_on_second_failure(self):
        with patch.object(tasks, "call", side_effect=[RuntimeError("missing"), "{}"]) as call:
            row = tasks.read_plan([fixture("bad")])["pages"][0]
        self.assertEqual(row["error"], "read_failed")
        self.assertEqual(call.call_args_list[1].args[1], "close")
        self.assertEqual(tasks.list_tasks(), {"tasks": []})
        with patch.object(tasks, "call", side_effect=RuntimeError("no connection")):
            row = tasks.read_plan([fixture("bad")])["pages"][0]
        self.assertEqual(row["error"], "cleanup_unverified")
        self.assertEqual(tasks.list_tasks(), {"tasks": [row["task"]]})

    def test_rejects_whole_plan_before_any_browser_call(self):
        bad = fixture("bad")
        bad["fields"][1]["selector"] = " --json"
        with patch.object(tasks, "call") as call:
            with self.assertRaises(ValueError):
                tasks.read_plan([fixture("valid"), bad])
        call.assert_not_called()
        self.assertEqual(tasks.list_tasks(), {"tasks": []})

class PackageContract(unittest.TestCase):
    def artifact(self, path):
        return json.loads((ROOT/path).read_text())

    def test_manifests_and_package_assets(self):
        for path in ("plugin.json", ".codex-plugin/plugin.json", ".claude-plugin/plugin.json"):
            manifest = self.artifact(path)
            self.assertEqual((manifest["name"], manifest["version"], manifest["license"]),
                             ("ardia-task", tasks.VERSION, "Apache-2.0"))
        for path in ("mcp.json", ".mcp.json"):
            server = self.artifact(path)["mcpServers"]["ardia-task"]
            target = server["args"][0].split("}/", 1)[1]
            self.assertTrue((ROOT/target).is_file())
        for path in ("skills/ardia-workflow/SKILL.md", "ardia_tasks.py", "docs/index.html",
                     "docs/style.css", "docs/mark.svg"):
            self.assertTrue((ROOT/path).is_file())

    def test_tools_list_is_read_focused(self):
        response = mcp.response({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual({t["name"] for t in response["result"]["tools"]},
                         {"ardia_read_page", "ardia_read_plan", "ardia_task_start", "ardia_task_snapshot",
                          "ardia_task_read", "ardia_task_close", "ardia_tasks_list"})
