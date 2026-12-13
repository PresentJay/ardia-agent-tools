"""Negative controls for the benchmark's answer, route, and tab evidence."""
from collections import Counter
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples"))
from agent_benchmark import codex_trace, distribution
from agent_transport_diagnostics import event, websocket_sampling
from agent_transport_benchmark import (
    CLI_SKILL, RATE_LIMIT_ABORT, model_instructions, model_trace, rate_limit_active,
    rate_limit_observed, rate_limit_warning, sample_run, summarize,
)
from benchmark_cases import Fixture, audit_tabs, grade


class BenchmarkOracles(unittest.TestCase):
    def test_partial_redirect_is_not_unchanged_and_recovery_preserves_the_baseline(self):
        fixture = Fixture()
        fixture.origin = "http://127.0.0.1:1"
        fixture.urls("watch", 2)
        partial = fixture.expected("watch", "redirect")
        self.assertEqual(grade("redirect", {"status": "unchanged", "changes": [], "unread": []}, partial),
                         "missing_called_unchanged")
        self.assertIsNone(grade("redirect", json.dumps(partial), partial))
        recovery = fixture.expected("watch", "recovery")
        self.assertEqual(partial["changes"], recovery["changes"])
        self.assertEqual(grade("recovery", {**recovery, "changes": []}, recovery), "wrong_answer")

    def test_detects_fixture_http_bypass_even_with_a_browser_hit(self):
        fixture = Fixture()
        fixture.hits["task", "release-0", True] = 1
        self.assertIsNone(fixture.footprint("task", Counter(), 1)[1])
        self.assertEqual(fixture.footprint("task", Counter(), 2)[1], "missing_browser_navigation")
        self.assertEqual(fixture.footprint("task", Counter(), 1, redirect=True)[1], "missing_browser_navigation")
        fixture.hits["task", "release-0", False] = 1
        self.assertEqual(fixture.footprint("task", Counter(), 1)[1], "fixture_bypass")

    def test_trace_requires_expected_route_and_does_not_persist_command_content(self):
        def event(identifier, command):
            return json.dumps({"type": "item.completed", "item": {"id": identifier,
                               "type": "command_execution", "command": command, "exit_code": 0}})

        normal = event("a", "ardia browse open --read fixture-url")
        unauthorized = event("b", "curl url-secret")
        self.assertIsNone(codex_trace(normal, "codex_cli")[2])
        discovery = event("probe", "command -v ardia && ardia --version")
        self.assertEqual(codex_trace(discovery, "codex_cli")[2], "missing_expected_route")
        lookup = event("skill", 'cat "$HOME/.agents/skills/ardia/SKILL.md"')
        self.assertEqual(codex_trace(lookup, "codex_cli")[2], "missing_expected_route")
        self.assertIsNone(codex_trace(f"{discovery}\n{lookup}\n{normal}", "codex_cli")[2])
        self.assertEqual(codex_trace(normal, "codex_mcp")[2], "forbidden_route")
        _, trace, failure = codex_trace(f"{normal}\n{unauthorized}", "codex_cli")
        self.assertEqual(failure, "forbidden_route")
        self.assertEqual(trace["routes"], ["ardia_browse", "bypass_shell"])
        self.assertNotIn("url-secret", json.dumps(trace))
        self.assertIsNone(trace["tokens"]["input_tokens"])

    def test_trace_classifies_mcp_tool_error_without_keeping_its_message(self):
        output = json.dumps({"type": "item.completed", "item": {"id": "x", "type": "mcp_tool_call",
                            "server": "ardia-agent-tools", "tool": "ardia_check_run", "status": "failed",
                            "result": {"isError": True, "content": [{"text": "Unknown check: name-secret"}]}}})
        _, trace, failure = codex_trace(output, "codex_mcp")
        self.assertIsNone(failure)
        self.assertEqual(trace["tool_failures"], 1)
        self.assertEqual(trace["tool_diagnostics"], {"unknown_check": 1})
        self.assertNotIn("name-secret", json.dumps(trace))

    def test_tab_audit_attributes_only_new_fixture_tabs_for_cleanup(self):
        origin = "http://127.0.0.1:1234"
        before = ({"window": (True, "old")}, {"old": "https://example.test/a", "gone": "https://example.test/b"})
        self.assertFalse(any(audit_tabs(before, before, origin)[0].values()))
        after = ({"window": (True, "fixture")}, {"old": "https://example.test/c", "foreign": "https://example.test/",
                                                  "fixture": origin + "/test/login"})
        counts, owned = audit_tabs(before, after, origin)
        self.assertEqual(owned, ["fixture"])
        self.assertEqual(counts, {"focus_changed": True, "original_tabs_missing": 1, "original_tabs_navigated": 1,
                                  "fixture_tabs_remaining": 1, "unattributed_new_tabs": 1})

    def test_missing_metrics_are_distinct_from_zero_and_small_sample_p90(self):
        self.assertEqual(distribution([None, 0]), {"n": 1, "median": 0, "p90": None})
        self.assertEqual(distribution(range(1, 11)), {"n": 10, "median": 5.5, "p90": 9})

    def test_inline_skill_loads_the_same_guide_only_for_cli(self):
        guide = CLI_SKILL.read_text().split("---", 2)[2].strip()
        self.assertTrue(model_instructions("cli", True).endswith(guide))
        self.assertNotIn(guide, model_instructions("cli", False))
        self.assertEqual(model_instructions("mcp", True), model_instructions("mcp", False))

    def test_first_tool_timing_includes_the_skill_read(self):
        turn = (1.0, json.dumps({"type": "turn.started"}))
        skill, plan = ((at, json.dumps({"type": "item.started", "item": {
            "id": key, "type": "command_execution", "command": command}}))
            for at, key, command in ((2.0, "skill", "cat ardia-agent-tools/SKILL.md"),
                                     (4.0, "plan", "ardia-agent-tools plan")))
        _, trace = model_trace([turn, skill, plan], 0)
        self.assertEqual(trace["first_tool_event_ms"], 2000.0)
        self.assertEqual(trace["first_projected_browser_tool_ms"], 4000.0)
        _, trace = model_trace([turn], 0)
        self.assertIsNone(trace["first_tool_event_ms"])

    def test_diagnostics_project_counters_and_skip_websocket_warmup(self):
        prefix = "2026-12-13T08:00:00.000Z INFO codex_otel.trace_safe: "
        def observe(at, name, fields=""):
            return event(prefix + f'event.name="codex.{name}" {fields}', at)
        events = [
            observe(100, "websocket_request"),
            observe(170, "sse_event", "event.kind=response.completed"),
            observe(171, "startup_phase", "startup.phase=startup_prewarm_resolve duration_ms=70"),
            observe(200, "websocket_request"),
            observe(300, "sse_event", "event.kind=response.completed ttft_ms=70 input_token_count=42 "
                    "cached_token_count=Some(32) output_token_count=7 payload=fixture-secret"),
            observe(400, "websocket_request"),
        ]
        self.assertIsNone(event('{"text":' + json.dumps(prefix) + '}', 210))
        self.assertNotIn("fixture-secret", json.dumps(events))
        complete, pending = websocket_sampling(events)
        self.assertEqual((complete["sent_ms"], complete["first_output_ms"], complete["completed_ms"]),
                         (200, 70, 300))
        self.assertEqual(complete["tokens"]["cached_input_tokens"], 32)
        self.assertIsNone(pending["completed_ms"])
        self.assertIsNone(pending["first_output_ms"])

    def test_only_a_codex_429_retry_with_time_remaining_stops_the_run(self):
        warning = ("1970-01-01T00:16:41Z WARN codex_core::responses_retry: retrying response stream "
                   "turn_id=01900000-0000-7000-8000-000000000001 request=Sampling retries=1 max_retries=5 "
                   'delay=355s error_kind="stream" http_status_code=429')
        self.assertEqual(rate_limit_warning(warning, 5, 7, 1002), (7, 355, 361))
        self.assertIsNone(rate_limit_warning(warning.replace("429", "503"), 5, 7, 1002))
        self.assertIsNone(rate_limit_warning(json.dumps({"output": warning}), 5, 7, 1002))
        self.assertIsNone(rate_limit_warning(warning, 5, 7, 1004))
        self.assertTrue(rate_limit_active({"termination_reason": RATE_LIMIT_ABORT}))
        self.assertFalse(rate_limit_active({"termination_reason": "timeout", "rate_limit_backoff": {"remaining_ms": 10}}))
        self.assertFalse(rate_limit_active({"timed_out": True}))
        self.assertTrue(rate_limit_observed({"rate_limit_backoff": {"remaining_ms": 0}}))
        self.assertTrue(rate_limit_observed({"codex_diagnostics": [{"http_status": 429}]}))
        self.assertFalse(rate_limit_observed({"codex_diagnostics": [{"http_status": 503}]}))

    def test_rate_limit_aborts_an_active_model_process_before_the_deadline(self):
        with tempfile.TemporaryDirectory() as temporary:
            codex = Path(temporary) / "codex"
            codex.write_text(f"#!{sys.executable}\n" + '''
from datetime import datetime, timezone
import sys
import time

sys.stdin.read()
print('{"type":"turn.started"}', flush=True)
now = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
print(f'{now} WARN codex_core::responses_retry: retrying response stream '
      'turn_id=benchmark-test request=Sampling retries=1 max_retries=5 '
      'delay=355s error_kind="stream" http_status_code=429', file=sys.stderr, flush=True)
time.sleep(20)
''')
            codex.chmod(0o700)
            env = dict(os.environ, PATH=temporary + os.pathsep + os.environ["PATH"])
            _, exit_code, timed_out, evidence, _, _ = sample_run(
                ["codex", "exec", "--json"], temporary, env, 5, "synthetic fixture")
            self.assertNotEqual(exit_code, 0)
            self.assertFalse(timed_out)
            self.assertEqual(evidence["termination_reason"], RATE_LIMIT_ABORT)
            self.assertEqual(evidence["rate_limit_backoff"]["http_status"], 429)

    def test_cli_guidance_summary_pairs_the_same_request_in_either_order(self):
        def row(arm, slot, elapsed):
            return {"mode": "model", "arm": arm, "round": 1, "slot": slot, "warmup": False,
                    "status": "ok", "answer_exact": True, "timed_out": False, "failures": [],
                    "skill_read": arm == "baseline", "verified_ms": elapsed + 100,
                    "first_browser_ms": elapsed, "first_navigation_ms": elapsed + 20,
                    "prompt_or_input_sha256": "same-request"}

        model = summarize([row("compact", 1, 70), row("baseline", 2, 100)])["model"]
        self.assertEqual(model["groups"]["compact"]["skill_reads"], 0)
        self.assertEqual(model["pairs"][0]["first"], "compact")
        self.assertTrue(model["pairs"][0]["both_ok"])
        self.assertEqual(model["pairs"][0]["baseline_minus_compact_ms"]["first_navigation_ms"], 30)
        self.assertEqual(model["wins"]["first_browser_ms"], {"baseline": 0, "compact": 1})
