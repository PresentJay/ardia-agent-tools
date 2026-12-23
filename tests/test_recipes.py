"""Recipe persistence and replay decisions without Ardia or a GUI."""
import json
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import ardia_actions as actions
import ardia_checks as checks
import ardia_mcp as mcp
import ardia_recipes as recipes
import ardia_tasks as tasks
from test_actions import ActFake, el, POST_ORDER

PAGE = "https://demo.example/fixture"
IDENTITY = ["button", "Show details", "button", "button", ""]
STEP = {"url": PAGE, "action": "click", "selector": "#details", "identity": IDENTITY}


class RecipeArdia(ActFake):
    def __init__(self):
        super().__init__()
        self.elements["#details"] = el(text="Show details", type="button")
        self.writes = []
        self.locator = "#details"
        self.guard_failure = False

    def step(self, session, step):
        js = step[1] if step[0] == "eval" else ""
        if "return resolve(" in js:
            return True, {"result": self.locator}
        if "const resolved = resolve" in js and self.guard_failure:
            return False, {"error": "ardia-guard: recipe target changed after review"}
        if "identity: key, selector" in js:
            target = self.elements[self.locator]
            info = {"url": self.own(session)["url"], "el": target, "fp": self.fp(target)}
            if not target.get("form"):
                info.update(identity=IDENTITY, selector=self.locator)
            return True, {"result": info}
        if step[0] == "click":
            self.acted.append(step)
            return True, {"changes": {"network": self.writes}}
        return super().step(session, step)


class Recipes(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": scratch, "ARDIA_AGENT_TOOLS_GROUPS": "0",
                                                 "ARDIA_AGENT_TOOLS_STRICT": "0"}))
        self.fake = RecipeArdia()
        self.enterContext(patch.object(tasks, "cli", return_value="ardia"))
        self.enterContext(patch.object(subprocess, "run", side_effect=self.fake))
        self.approve = self.enterContext(patch.object(actions, "approve", return_value="approved"))
        self.observe = self.enterContext(patch.object(recipes, "_observe", return_value=(PAGE, "baseline")))

    def record(self, strict=False):
        task = tasks.start(PAGE, record=True, strict=strict)["task"]
        self.addCleanup(lambda: tasks.close(task) if tasks.task_file(task).exists() else None)
        return task

    def save(self, strict=False):
        task = self.record(strict)
        self.assertTrue(actions.act(task, "click", "#details")["ok"])
        self.assertEqual(recipes.save("fixture", task, "#status")["status"], "saved")
        tasks.close(task)
        return json.loads(recipes.path("fixture").read_text())

    def test_save_observed_flow_without_reusing_approval(self):
        saved = self.save(strict=True)
        self.assertEqual(saved["definition"]["steps"], [STEP])
        self.assertTrue(saved["definition"]["strict"])
        self.assertNotIn('"approval"', json.dumps(saved))
        self.assertEqual(mcp.run("ardia_recipes_list", {}), {"recipes": ["fixture"]})
        self.assertEqual(checks.list_checks(), {"checks": []})
        self.approve.return_value = "denied"
        self.assertEqual(mcp.run("ardia_recipe_run", {"name": "fixture"})["reason"], "denied")
        self.assertEqual(recipes.run("fixture", hook=True)["status"], "paused")
        self.assertEqual(self.fake.acted, [["click", "#details"]])
        self.assertEqual(self.approve.call_count, 2)
        self.assertEqual(tasks.list_tasks(), {"tasks": []})

    def test_failed_observation_does_not_advance_baseline_or_repair(self):
        self.save()
        self.fake.elements["#new-details"] = self.fake.elements.pop("#details")
        self.fake.locator = "#new-details"
        self.observe.side_effect = ValueError("unreadable")
        self.assertEqual(recipes.run("fixture")["status"], "stopped")
        saved = json.loads(recipes.path("fixture").read_text())
        self.assertEqual(saved["definition"]["steps"], [STEP])
        self.assertEqual(saved["baseline"], "baseline")
        self.observe.side_effect = None
        self.observe.return_value = (PAGE, "different")
        result = recipes.run("fixture")
        self.assertEqual((result["status"], result["observation_changed"]), ("changed", True))
        self.assertEqual(result["repairs"][0]["after"], "#new-details")
        self.assertEqual(recipes.run("fixture")["status"], "unchanged")

    def test_repair_only_hook_is_not_a_data_change(self):
        self.save()
        self.fake.elements["#new-details"] = self.fake.elements.pop("#details")
        self.fake.locator = "#new-details"
        result = recipes.run("fixture", hook=True)
        self.assertEqual((result["status"], result["observation_changed"]), ("repaired", False))
        self.assertEqual(result["repairs"][0]["after"], "#new-details")
        self.assertEqual(recipes.run("fixture", hook=True)["status"], "unchanged")

    def test_uncertain_step_and_overlapping_runs_cannot_repeat_a_click(self):
        self.save()
        with checks.file_lock(recipes.path("fixture")), self.assertRaisesRegex(ValueError, "already running"):
            recipes.run("fixture")
        self.fake.writes = [{"method": "POST", "url": PAGE}]
        self.assertEqual(recipes.run("fixture")["status"], "blocked")
        self.assertEqual(recipes.run("fixture")["status"], "paused")
        self.assertEqual(self.fake.acted, [["click", "#details"], ["click", "#details"]])
        self.assertEqual(tasks.list_tasks(), {"tasks": []})

    def test_guard_runs_after_fresh_approval(self):
        self.save(strict=True)
        self.approve.side_effect = lambda _: setattr(self.fake, "guard_failure", True) or "approved"
        result = recipes.run("fixture")
        self.assertEqual(result["status"], "blocked")
        self.assertIn("target changed", result["reason"])
        self.assertEqual(self.fake.acted, [["click", "#details"]])

    def test_cannot_save_submission_or_unrecorded_task(self):
        task = self.record()
        self.fake.elements["#details"] = el(text="Place order", form={**POST_ORDER, "action": PAGE})
        self.assertTrue(actions.act(task, "click", "#details")["ok"])
        self.assertEqual(self.approve.call_count, 1)
        with self.assertRaisesRegex(ValueError, "repeatable"):
            recipes.save("fixture", task, "#status")
        with self.assertRaisesRegex(ValueError, "Finish this recording"):
            tasks.handoff(task, "user")
        with self.assertRaisesRegex(ValueError, "without query"):
            tasks.start(PAGE + "?secret=example", record=True)
        ordinary = tasks.start(PAGE)["task"]
        try:
            with self.assertRaisesRegex(ValueError, "Start a recording task"):
                recipes.save("fixture", ordinary, "#status")
        finally:
            tasks.close(ordinary)
        self.assertFalse(recipes.path("fixture").exists())

    def test_logged_addresses_remove_embedded_credentials(self):
        url = "https://user:password@demo.example/fixture?token=secret#private"
        self.assertEqual(actions._plain_url(url), PAGE)
