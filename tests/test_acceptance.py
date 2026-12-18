"""Offline half of the clean-install acceptance check (examples/acceptance.py).

Covered here: the transcript parsers, grading with negative controls, and the routing
contract (each expected tool exists and the shipped skill names it). Not covered in CI:
whether a real model picks that tool; run examples/acceptance.py locally for that.
"""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples"))
import acceptance as a  # noqa: E402


def lines(*events):
    return "\n".join(json.dumps(e) for e in events)


class AcceptanceOffline(unittest.TestCase):
    def test_routing_contract(self):
        skill = (ROOT / "skills/ardia-agent-tools/SKILL.md").read_text()
        for case, (prompt, expected, _) in a.CASES.items():
            with self.subTest(case=case):
                self.assertTrue(expected <= set(a.TOOLS))
                self.assertTrue(any(tool in skill for tool in expected))
                self.assertFalse(any(tool in prompt for tool in a.TOOLS), "prompts must not name a tool")

    def test_claude_transcript(self):
        out = lines({"type": "system", "subtype": "init", "model": "m", "claude_code_version": "1"},
                    {"type": "assistant", "message": {"content": [
                        {"type": "tool_use", "name": "ToolSearch"},
                        {"type": "tool_use", "name": a.CLAUDE_PREFIX + "ardia_read_page"}]}},
                    {"type": "result", "result": "The heading is Install the CLI."})
        tools, answer, info = a.parse_claude(out)
        self.assertEqual(tools, ["other:ToolSearch", "ardia_read_page"])
        self.assertTrue(a.grade("read", tools, answer, [])["tool_ok"])
        self.assertEqual(info["model"], "m")

    def test_codex_transcript_and_negative_controls(self):
        out = lines({"type": "item.completed", "item": {"type": "command_execution"}},
                    {"type": "item.completed", "item": {"type": "mcp_tool_call", "server": "ardia-agent-tools",
                                                        "tool": "ardia_read_page"}},
                    {"type": "item.completed", "item": {"type": "agent_message", "text": "Release 1.0"}})
        tools, answer, _ = a.parse_codex(out)
        wrong = a.grade("compare", tools, answer, ["aw-0"])
        self.assertEqual(wrong["selected"], ["ardia_read_page"])
        self.assertFalse(wrong["tool_ok"] or wrong["answer_ok"] or wrong["tasks_closed"])
        self.assertFalse(a.grade("read", ["other:shell"], "Install the CLI", [])["tool_ok"])


if __name__ == "__main__":
    unittest.main()
