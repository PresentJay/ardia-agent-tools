"""doctor outcomes against stub CLIs. No Ardia, network, or agent account needed."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import ardia_doctor as doctor

ROOT = Path(__file__).resolve().parents[1]


class DoctorOutcomes(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bin = self.home / "bin"
        self.bin.mkdir()
        # HOME hides a real ~/.local/bin/ardia; PATH holds only stubs and the system shell tools.
        self.env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin"}
        self.enterContext(patch.dict(os.environ, self.env))

    def stub(self, name, script):
        f = self.bin / name
        f.write_text("#!/bin/sh\n" + script)
        f.chmod(0o755)

    def ardia(self, hello_rc=0, status=None):
        status = status or """echo '{"version":"0.2.50","windows":1}'"""
        self.stub("ardia", f"""case "$1 $2" in
  "--version ") echo "ardia 0.7.0";;
  "call hello") [ {hello_rc} = 0 ] && echo '{{"app":"Ardia","version":"0.2.50"}}' || {{ echo "ardia: Ardia isn't running" >&2; exit {hello_rc}; }};;
  "call plugins") echo "There's no method plugins." >&2; exit 1;;
  "call status") {status};;
  *) exit 9;;
esac
""")

    def statuses(self, report):
        return {r["check"]: r["status"] for r in report["checks"]}

    def assert_one_next_per_failure(self, report):
        for r in report["checks"]:
            self.assertEqual(r["status"] == "fail", bool(r.get("next")), r)

    def test_doctor_missing_cli(self):
        report = doctor.diagnose(agents=False)
        self.assertFalse(report["ready"])
        self.assertEqual(self.statuses(report),
                         {"python": "ok", "ardia_cli": "fail", "ardia_running": "skip", "cli_control": "skip"})
        self.assert_one_next_per_failure(report)

    def test_doctor_cli_but_ardia_unreachable(self):
        self.ardia(hello_rc=2)
        report = doctor.diagnose(agents=False)
        self.assertEqual(self.statuses(report)["ardia_running"], "fail")
        self.assertIn("isn't running", report["checks"][2]["detail"])
        self.assertEqual(self.statuses(report)["cli_control"], "skip")
        self.assert_one_next_per_failure(report)

    def test_doctor_control_not_approved(self):
        self.ardia(status='echo "Control is off." >&2; exit 2')
        report = doctor.diagnose(agents=False)
        self.assertEqual(self.statuses(report)["cli_control"], "fail")
        self.assertIn("approve", report["checks"][3]["next"])

    def test_status_unavailable_does_not_claim_refused_approval(self):
        self.ardia(status='echo "There is no method status." >&2; exit 1')
        report = doctor.diagnose(agents=False)
        self.assertFalse(report["ready"])
        self.assertIn("compatibility", report["checks"][3]["next"])
        self.assertNotIn("approve", report["checks"][3]["next"])

    def test_control_works_without_plugins_method(self):
        self.ardia()
        report = doctor.diagnose(agents=False)
        self.assertTrue(report["ready"])
        self.assertEqual(self.statuses(report)["cli_control"], "ok")

    def test_doctor_ready_with_one_agent(self):
        self.ardia()
        self.stub("claude", f"echo '{json.dumps([{'id': doctor.PLUGIN, 'enabled': True}])}'")
        self.stub("codex", "echo '{\"installed\": []}'")
        report = doctor.diagnose()
        self.assertTrue(report["ready"], report)
        self.assertEqual(self.statuses(report)["claude_plugin"], "ok")
        self.assertEqual(self.statuses(report)["codex_plugin"], "skip")   # optional once one agent works

    def test_doctor_no_agent_registered_names_install_command(self):
        self.ardia()
        self.stub("codex", "echo '{\"installed\": [{\"pluginId\": \"other@x\", \"enabled\": true}]}'")
        report = doctor.diagnose()
        self.assertFalse(report["ready"])
        row = next(r for r in report["checks"] if r["check"] == "codex_plugin")
        self.assertIn("codex plugin add " + doctor.PLUGIN, row["next"])
        self.assert_one_next_per_failure(report)

    def test_doctor_cli_exit_status(self):
        env = {**self.env, "PYTHONPATH": str(ROOT)}
        cli = [sys.executable, str(ROOT / "ardia-agent-tools"), "doctor", "--no-agents"]
        failed = subprocess.run(cli, capture_output=True, text=True, env=env)
        self.assertEqual(failed.returncode, 1)
        self.assertEqual(failed.stdout.count("next:"), 1)
        self.ardia()
        ok = subprocess.run([*cli, "--json"], capture_output=True, text=True, env=env)
        self.assertEqual(ok.returncode, 0, ok.stdout)
        self.assertTrue(json.loads(ok.stdout)["ready"])


if __name__ == "__main__":
    unittest.main()
