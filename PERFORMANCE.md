# Ardia Task vs the official Ardia CLI

One job: open a fresh background page, read its `h1`, and finish without leaving that fixture tab open. Same local synthetic page, same browser and CLI, warmed up, 20 samples per method, rotating and reversing order. Apple M4 Pro, Ardia 0.2.50, Command Line plugin 0.7.0, Ardia Task 0.2.1. No model, account, or internet traffic in the timing.

| Method | Median | p90 |
| --- | ---: | ---: |
| Official CLI: separate `open`, `get text`, `close` | 630.4 ms | 652.3 ms |
| Official CLI: one `batch` for all three | **462.0 ms** | **503.7 ms** |
| Official CLI: `read URL -s h1 --json` | 5,211.1 ms | 5,240.7 ms |
| Ardia Task: one `ardia_read_page` MCP call | 545.4 ms | 577.2 ms |

Ardia Task was **13.5% faster** than three separate CLI commands and **83.4 ms slower** than a hand-tuned batch. Native `read` also returned the heading and closed its tab; it follows a different extraction path, so its timing is not a general speed claim. If you're scripting a known flow and optimizing for latency, use the native batch. The MCP's benefit is one typed tool that owns the tab and attempts cleanup even if the read fails. The native batch above uses `--bail`; an equivalent failure-safe shell implementation should add its own cleanup. The tool reports a task ID if it cannot confirm cleanup.

All 80 measured reads returned the expected heading. The final MCP task ledger was empty and the CLI tab listing contained no fixture URL. These are local operation timings, not model end-to-end, token, site compatibility, or browser-vs-browser benchmarks.

Reproduce on a Mac with the official Ardia CLI enabled:

```sh
python3 examples/compare_cli.py --rounds 20
python3 examples/mcp_smoke.py     # also tests a missing selector and cleanup
```

## Natural-language smoke

In a separate fresh Codex CLI session with the local stdio MCP registered, asking for the heading in plain language called `ardia_read_page` and returned the exact fixture heading. This was one functional smoke, not a latency, token, marketplace-install, or model-success-rate benchmark. It does not establish results for Claude Code.

## Previous MCP release comparison

Same local read shape, 15 alternating samples each: 0.2.0 (`2ade9bc`) had a 741.1 ms median and 757.0 ms p90. Version 0.2.1 had a 546.4 ms median and 576.7 ms p90. This is a 26.3% median reduction **relative to the old plugin**, not relative to Ardia itself. See [the contributor guide](CONTRIBUTING.md) for that separate test.
