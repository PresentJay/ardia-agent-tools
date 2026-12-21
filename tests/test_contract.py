"""Offline contract checks. No Network, Ardia, or account required."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import ardia_mcp as mcp
import ardia_checks as checks
import ardia_preview as preview
import ardia_tasks as tasks

ROOT = Path(__file__).resolve().parents[1]

class TaskContract(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": scratch, "ARDIA_AGENT_TOOLS_GROUPS": "0"}))

    def test_batch_returns_only_requested_data_and_closes(self):
        seen = []
        def browser(task, *args, **_):
            seen.append((task, args))
            if args[0] == "close":
                return "{}"
            self.assertEqual(args[:4], ("--no-changes", "batch", "--bail", "--json"))
            steps = [json.loads(x) for x in args[4:]]
            self.assertEqual(steps, [["open", "https://example.com"], ["get", "text", "h1"]])
            return json.dumps([{"command": steps[0], "success": True, "result": {"title": "not returned", "background": True}},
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
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": scratch, "ARDIA_AGENT_TOOLS_GROUPS": "0"}))
        self.enterContext(patch.object(tasks, "cli", return_value="ardia"))

    def test_two_batches_same_order_no_separate_closes(self):
        with patch.object(tasks, "call", side_effect=lambda task, *a, **_: batch_fixture(a)) as call:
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

    def test_compact_plan_uses_the_same_page_and_field_validation(self):
        parser = argparse.ArgumentParser(allow_abbrev=False)
        tasks.add_plan_page_option(parser)
        argv = ["--page", "old", "https://example.com?a=b", "heading=main h1",
                "--page", "new", "https://example.com/new", "status=p[id=status]"]
        groups = parser.parse_args(argv).page
        pages = tasks.plan_from_page_args(groups)["pages"]
        self.assertEqual(tasks._read_request(pages), [
            ("old", "https://example.com?a=b", {"heading": "main h1"}, None),
            ("new", "https://example.com/new", {"status": "p[id=status]"}, None),
        ])
        for invalid in (["old", "https://example.com"], ["old", "https://example.com", "heading"]):
            with self.assertRaises(ValueError):
                tasks.plan_from_page_args([invalid])
        with patch.object(tasks, "call") as call:
            with self.assertRaises(ValueError):
                tasks.read_plan(tasks.plan_from_page_args([groups[0], groups[0]])["pages"])
            call.assert_not_called()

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

    def test_retry_plan_only_reopens_cleaned_read_failures(self):
        pages = [dict(fixture(k), url="https://example.com/" + k) for k in ("good", "later", "stuck")]
        labels = []
        def execute(page, verify_location):
            label = page[0]
            labels.append(label)
            if label == "stuck":
                return {"label": label, "ok": False, "error": "cleanup_unverified", "task": "aw-1234567890abcdef"}
            if label == "later" and labels.count(label) == 1:
                return {"label": label, "ok": False, "error": "read_failed"}
            return {"label": label, "ok": True, "fields": {"heading": label}, "truncated_fields": []}
        with patch.object(tasks, "_execute_read", side_effect=execute):
            first = mcp.run("ardia_read_plan", {"pages": pages})
            self.assertEqual(first["pages"][0]["fields"], {"heading": "good"})
            self.assertEqual(first["retry_plan"], {"pages": [pages[1]]})
            second = mcp.run("ardia_read_plan", first["retry_plan"])
            self.assertEqual(second["pages"][0]["fields"], {"heading": "later"})
            self.assertNotIn("retry_plan", second)
            self.assertCountEqual(labels, ["good", "later", "stuck", "later"])

    def test_retry_plan_preserves_order_and_saved_check_boundary(self):
        pages = [fixture("one"), fixture("two")]
        def fail(page, verify_location):
            return {"label": page[0], "ok": False, "error": "read_failed"}
        with patch.object(tasks, "_execute_read", side_effect=fail):
            self.assertEqual(tasks.read_plan(pages)["retry_plan"], {"pages": pages})
            self.assertNotIn("retry_plan", tasks.read_plan(pages, verify_location=True))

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
                             ("ardia-agent-tools", tasks.VERSION, "Apache-2.0"))
        for path in ("mcp.json", ".mcp.json"):
            server = self.artifact(path)["mcpServers"]["ardia-agent-tools"]
            target = server["args"][0].split("}/", 1)[1]
            self.assertTrue((ROOT/target).is_file())
        for path in ("skills/ardia-agent-tools/SKILL.md", "ardia_tasks.py", "ardia_actions.py", "docs/index.html",
                     "docs/style.css", "docs/mark.svg"):
            self.assertTrue((ROOT/path).is_file())

    def test_cli_version_and_invalid_plan_input(self):
        cli = [str(ROOT / "ardia-agent-tools")]
        result = subprocess.run([*cli, "--version"], capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.strip(), f"ardia-agent-tools {tasks.VERSION}")
        for command in (["plan"], ["check-save", "release-watch"]):
            for text, message in (("{", "Invalid plan JSON at line 1, column 2."),
                                  ('{"pages":[]}' + " " * 100_000, "Plan JSON must fit within")):
                with self.subTest(command=command, message=message):
                    result = subprocess.run([*cli, *command], input=text, capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(result.stdout, "")
                    self.assertIn(message, result.stderr)

    def test_tools_list_marks_both_action_entry_points_and_has_no_approval_tool(self):
        response = mcp.response({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tools = {t["name"]: t for t in response["result"]["tools"]}
        self.assertEqual(set(tools),
                         {"ardia_read_page", "ardia_read_plan", "ardia_task_start", "ardia_task_snapshot",
                          "ardia_task_read", "ardia_task_close", "ardia_task_handoff", "ardia_tasks_list", "ardia_checks_list",
                          "ardia_check_save", "ardia_check_run", "ardia_preview_inspect", "ardia_doctor",
                          "ardia_task_act", "ardia_task_actions", "ardia_recipe_save", "ardia_recipe_run", "ardia_recipes_list"})
        self.assertEqual([n for n, t in tools.items() if t["annotations"]["destructiveHint"]],
                         ["ardia_task_act", "ardia_recipe_run"])
        self.assertEqual(set(tools["ardia_task_act"]["inputSchema"]["properties"]),
                         {"task", "action", "target", "value", "dry_run"})
        for t in tools.values():
            self.assertNotRegex(json.dumps(t["inputSchema"]), r"(?i)approv|confirm|consent|force")

class CheckContract(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": scratch, "ARDIA_AGENT_TOOLS_GROUPS": "0"}))

    def test_baseline_change_partial_and_recovery(self):
        pages = [fixture("a"), fixture("b")]
        self.assertEqual(checks.save("release", pages)["status"], "saved")
        self.assertEqual(checks.save("release", pages)["status"], "already_saved")
        def row(label, heading):
            return {"label": label, "ok": True, "fields": {"heading": heading, "status": "ready"},
                    "truncated_fields": []}
        old = [row("a", "One"), row("b", "Two")]
        new = [row("a", "One"), row("b", "Three")]
        gap = [{"label": "a", "ok": False, "error": "unexpected_location"}, row("b", "Three")]
        with patch.object(tasks, "read_plan", side_effect=[{"pages": p} for p in (old, old, gap, new, new)]) as read:
            self.assertEqual(checks.run("release")["status"], "baseline_created")
            baseline = checks.path("release").read_bytes()
            self.assertEqual(checks.run("release")["status"], "unchanged")
            partial = checks.run("release")
            self.assertEqual(partial["status"], "incomplete")
            self.assertEqual(partial["unread"], {"a": {"error": "unexpected_location"}})
            self.assertEqual(checks.path("release").read_bytes(), baseline)
            self.assertEqual(checks.run("release")["changes"],
                [{"page": "b", "field": "heading", "before": "Two", "after": "Three"}])
            self.assertEqual(checks.run("release")["status"], "unchanged")
            self.assertEqual(read.call_args.kwargs, {"verify_location": True})
        self.assertEqual(checks.list_checks(), {"checks": ["release"]})

    def test_failure_guidance_respects_legacy_checks_and_unverified_cleanup(self):
        page = fixture("release")
        checks.save("release", [page])
        state = checks.path("release").read_bytes()
        task = "aw-1234567890abcdef"
        def failure(error, **extra):
            return {"pages": [dict(ok=False, error=error, **extra)]}
        with patch.object(tasks, "read_plan", side_effect=[
                failure("read_failed"), failure("cleanup_unverified", task=task)]):
            failed = checks.run("release")["unread"]["release"]
            self.assertEqual(failed["fields"], page["fields"])
            self.assertIn("under a new name", failed["hint"])
            self.assertIn("own first complete baseline", failed["hint"])
            self.assertNotIn("required_marker", failed)
            self.assertEqual(checks.run("release")["unread"]["release"],
                             {"error": "cleanup_unverified", "task": task})
        self.assertEqual(checks.path("release").read_bytes(), state)

    def test_rejects_path_flags_secrets_and_same_name_changes(self):
        for name in ("../release", "-flag", "spaces here", "a"*49):
            with self.assertRaises(ValueError):
                checks.save(name, [fixture("a")])
        page = fixture("a")
        page["url"] += "?value=test"
        with self.assertRaisesRegex(ValueError, "query strings"):
            checks.save("safe", [page])
        checks.save("safe", [fixture("a")])
        with self.assertRaisesRegex(ValueError, "different sources"):
            checks.save("safe", [fixture("b")])
        with checks.locked("safe"), self.assertRaisesRegex(ValueError, "already running"):
            checks.run("safe")

    def test_same_url_login_cannot_replace_guarded_baseline(self):
        # Stub only the native CLI. Exercise MCP, batch construction, parsing and disk state.
        url = "https://example.com/release"
        page = {"label": "release", "url": url, "fields": [{"name": "title", "selector": "h1"}],
                "required_marker": {"selector": "#release-marker", "text": "Release record"}}
        fields = {"h1": "Sign in"}

        def browser(task, *args, **kwargs):
            if args[0] == "close":
                return "{}"
            rows = []
            for arg in args[4:]:
                step = json.loads(arg)
                if step == ["open", url]:
                    result = {"background": True}
                elif step == ["get", "url"]:
                    result = {"url": url}
                elif step == ["close"]:
                    result = {"closed": True}
                else:
                    self.assertEqual(step[:2], ["get", "text"])
                    if step[2] not in fields:
                        raise RuntimeError("selector missing")
                    result = {"text": fields[step[2]]}
                rows.append({"command": step, "success": True, "result": result})
            return json.dumps(rows)

        self.enterContext(patch.object(tasks, "cli", return_value="ardia"))
        self.enterContext(patch.object(tasks, "call", side_effect=browser))
        name = {"name": "release"}
        mcp.run("ardia_check_save", {**name, "pages": [page]})
        def run():
            return mcp.run("ardia_check_run", name)

        state = checks.path("release")
        original = state.read_bytes()
        self.assertEqual(run()["status"], "incomplete")
        self.assertEqual(state.read_bytes(), original)
        fields.update({"h1": "Alpha", "#release-marker": "  Release record "})
        self.assertEqual(run()["observed"], {"release": {"title": "Alpha"}})
        baseline = state.read_bytes()
        fields["h1"] = "Sign in"
        del fields["#release-marker"]
        missing = run()
        self.assertEqual(missing["status"], "incomplete")
        failure = missing["unread"]["release"]
        self.assertEqual(failure["error"], "read_failed")
        self.assertEqual(failure["fields"], page["fields"])
        self.assertEqual(failure["required_marker"], page["required_marker"])
        self.assertEqual(state.read_bytes(), baseline)
        fields["#release-marker"] = "Account"
        for _ in range(2):
            result = run()
            self.assertEqual(result["status"], "incomplete")
            self.assertEqual(result["unread"]["release"]["error"], "marker_mismatch")
            self.assertEqual(result["unread"]["release"]["required_marker"], page["required_marker"])
            self.assertEqual(result["changes"], [])
            self.assertEqual(state.read_bytes(), baseline)
        fields.update({"h1": "Beta", "#release-marker": "Release record"})
        self.assertEqual(run()["changes"], [{"page": "release", "field": "title",
                                             "before": "Alpha", "after": "Beta"}])
        self.assertEqual(run()["status"], "unchanged")
        self.assertEqual(tasks.list_tasks(), {"tasks": []})

    def test_existing_v040_record_and_marker_validation(self):
        page = fixture("a")
        fields = {"heading": "Old title", "status": "ready"}
        record = {"pages": [page], "baseline": {"a": fields}}
        state = checks.path("legacy")
        state.parent.mkdir(parents=True)
        state.write_text(json.dumps(record))
        original = state.read_bytes()
        self.assertEqual(checks.save("legacy", [page])["status"], "already_saved")
        row = {"ok": True, "fields": fields, "truncated_fields": []}
        with patch.object(tasks, "read_plan", return_value={"pages": [row]}):
            self.assertEqual(checks.run("legacy")["status"], "unchanged")
        guarded = {**page, "required_marker": {"selector": "#release-marker", "text": "Release record"}}
        with self.assertRaisesRegex(ValueError, "different sources"):
            checks.save("legacy", [guarded])
        self.assertEqual(state.read_bytes(), original)
        for invalid in (None, {}, {"selector": " --flag", "text": "x"},
                        {"selector": "main", "text": ""}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                checks.save("bad", [{**page, "required_marker": invalid}])
        with self.assertRaises(ValueError):
            tasks.read_plan([guarded])
        self.assertFalse(checks.path("bad").exists())

    def test_redirect_rejected(self):
        self.assertTrue(tasks.same_location("https://example.com/about", "https://example.com/about/"))
        self.assertFalse(tasks.same_location("https://example.com/about", "https://example.com/login"))
        self.assertFalse(tasks.same_location("https://example.com/about", "https://other.example/about"))
        self.assertFalse(tasks.same_location("https://example.com/about", "https://example.com/about?login=1"))

    def test_preview_rejects_invalid_dimensions_before_browser(self):
        with patch.object(tasks, "call") as call:
            with self.assertRaises(ValueError):
                preview.inspect("https://example.com", width=319)
            with self.assertRaises(ValueError):
                mcp.run("ardia_preview_inspect", {"url": "https://example.com", "height": True})
        call.assert_not_called()
