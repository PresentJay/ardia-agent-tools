# Contributing to Ardia Agent Tools

1. Clone the repository and enable Ardia's official Command Line plugin on your Mac.
2. Run `python3 -m unittest discover -s tests -v` for offline checks; no browser or credentials needed. For browser changes, run `python3 examples/demo.py all` and `python3 examples/mcp_smoke.py`. They serve fake pages on loopback and do not need credentials. To check that a plain-language request still picks the right tool, run `python3 examples/acceptance.py --agent claude` or `--agent codex` (uses your agent login and makes model calls).
3. Pick an open issue. A small PR with a reproduction, expected behavior, and test output is better than a rewrite.

The CLI and MCP share `ardia_tasks.py`. Keep browser work on named background tabs, never export session secrets, and never fall back to the user's active tab. Prefer synthetic test fixtures. If comparing performance, report Ardia/CLI versions, sample sizes, median and p90, and whether tabs are new or reused. Do not include private URLs or profiles in repros.

Use `ardia-agent-tools` for the repository, CLI, plugin and skill; **Ardia Agent Tools** is an independent project, not an official Ardia product.

For a paired local baseline, run `python3 examples/benchmark.py --baseline-dir /path/to/older-checkout --rounds 15`. The benchmark warms each MCP server, alternates their order, and measures a complete read with a new background tab on every call. It does not include model or internet latency. Add `--case read_plan --case concurrent_2_reads --case doctor` for the other v0.8 timings; it also times the current checkout with groups off (`ARDIA_AGENT_TOOLS_GROUPS=0`) and with reads grouped (`=1`).

For changes to tabs, groups or handoff, run `python3 examples/space_check.py` (add `--handoff` to also test taking over a tab). It checks against your running Ardia that your shown tab never changes and that no task tab or group is left after success, failure, timeout or concurrent calls. `tests/test_space.py` runs the same cases offline in CI.

To compare the current MCP with the official CLI (separate commands, batch, and native read), run `python3 examples/compare_cli.py --rounds 20`. It reports no other tab data or model timings.
