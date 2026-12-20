# Ardia Task vs the official Ardia CLI

## Safe actions (v0.9.0): before/after

December 2026, one Apple M4 Pro, macOS 27.3, Ardia 0.2.50, Command Line plugin 0.7.0, synthetic loopback pages, no model or internet. Same method as below: warmed MCP servers, rotating order, 15 rounds, a new background tab per read. v0.8.0 is commit `584ea8d`. Values are median / p90 in ms.

| Case | v0.8.0 | v0.9.0 |
| --- | ---: | ---: |
| `ardia_read_page` | 376.0 / 380.5 | 377.3 / 393.4 |
| `ardia_read_plan`, 2 pages | 384.3 / 396.2 | 385.8 / 393.6 |
| 2 `ardia_read_page` calls sent together | 430.7 / 443.2 | 434.2 / 445.5 |

Reads did not change: v0.9.0 adds one selector check before a read and nothing to its Ardia batch. The 1–3.5 ms differences in the medians are within run-to-run noise.

**What an action costs.** `ardia_task_act` makes three Ardia calls: scroll the target into view and read its box, describe the element under that point, then check and act in one batch. In `examples/action_check.py` (one run, five safe actions: click, type by ref, type, select, scroll) that averaged about 405 ms per action. A step that needs approval adds however long you take to answer.

`examples/space_check.py --handoff` passed unchanged on v0.9.0 (your shown tab never changed in 62 samples, no task tab or group left).

```sh
git worktree add /tmp/ardia-v08 v0.8.0
python3 examples/benchmark.py --baseline-dir /tmp/ardia-v08 --rounds 15 \
  --case read_page --case read_plan --case concurrent_2_reads
python3 examples/action_check.py            # safe actions against real Ardia, dialog auto-denied
python3 examples/space_check.py --handoff
```

## Agent space (v0.8.0): before/after

December 2026, one Apple M4 Pro, Ardia 0.2.50, Command Line plugin 0.7.0, synthetic loopback pages, no model or internet. Each MCP server was warmed, then the servers took turns in a rotating order for 15 rounds. Each read opens a new background tab. v0.7.0 is commit `ac01387`. Values are median / p90 in ms.

| Case | v0.7.0 | v0.8.0 default | v0.8.0 `GROUPS=0` | v0.8.0 `GROUPS=1` (reads grouped) |
| --- | ---: | ---: | ---: | ---: |
| `ardia_read_page` | 375.9 / 393.0 | 377.2 / 392.0 | 383.5 / 397.5 | 527.2 / 539.8 |
| `ardia_read_plan`, 2 pages | 389.7 / 408.9 | 388.4 / 396.5 | 393.2 / 413.0 | 573.1 / 597.2 |
| 2 `ardia_read_page` calls sent together | 730.7 / 755.8 | 434.2 / 449.5 | 431.6 / 444.0 | 662.2 / 675.2 |
| `ardia_doctor` | 203.0 / 205.6 | 202.8 / 207.3 | 201.0 / 206.1 | 203.5 / 206.3 |

**Why one-shot reads skip the group by default.** Putting a tab in a group requires its sidebar ID (`tab list` in the opening batch) and then one `ardia groups create` call, about 140 ms on its own. Even with that call running alongside the read, a grouped read took 140–180 ms longer. A one-shot read closes its tab in under a second, before you would notice a group, so `ardia_read_page`, `ardia_read_plan` and saved checks keep v0.7's single batch unless `ARDIA_AGENT_TOOLS_GROUPS=1`.

**Tasks that stay open are grouped by default.** In-process, 11 alternating samples after one warmup, groups on vs `ARDIA_AGENT_TOOLS_GROUPS=0`: `start` + `close` 526 vs 385 ms, `ardia_preview_inspect` 842 vs 675 ms. Here the group is the point: you can see the task in your sidebar and take it over.

**Concurrent calls.** v0.7's MCP server handled one request at a time, so two calls sent together waited for each other. v0.8 answers up to four tool calls in parallel. Each call uses its own task IDs, tabs and group. The offline test checks that both reads are in flight at the same time and that no group ever contains another task's tab.

```sh
git worktree add /tmp/ardia-v07 v0.7.0
python3 examples/benchmark.py --baseline-dir /tmp/ardia-v07 --rounds 15 \
  --case read_page --case read_plan --case concurrent_2_reads --case doctor
python3 examples/space_check.py --handoff   # your shown tab, cleanup, handoff, against real Ardia
```

## Agent startup and saved-check experiments

December 2026 measurements from one Mac on synthetic loopback pages, with Ardia 0.2.50, CLI 0.7.0 and Codex 0.177.1. The model trials used `gpt-6.2-astra`, low reasoning effort and a 90-second limit. Each comparison below has four paired cases. Values are seconds, with median and observed range. Four trials per arm give little information about tail latency. All measured trials in the table matched the expected fields or check status and left no tracked fixture tasks.

| Comparison | Measured interval | Before | After |
| --- | --- | ---: | ---: |
| CLI skill lookup → short first instruction plus `plan --page` | Fresh Codex invocation to first Ardia CLI child launch | 10.000 (9.796–10.613) | 7.543 (7.285–7.655) |
| Same CLI comparison | Fresh invocation to first document request | 10.216 (10.010–10.942) | 7.759 (7.490–7.856) |
| Same CLI comparison | Fresh invocation to verified answer | 15.098 (14.049–15.348) | 12.105 (11.241–14.031) |
| Fresh Codex app server and thread → next turn in the same process and thread | Request start to first Ardia CLI child launch | 5.860 (5.791–6.495) | 3.827 (3.418–4.552) |
| Same app-server comparison | Request start to verified answer | 9.603 (9.251–10.002) | 7.665 (7.262–8.227) |
| Reused Codex session → direct `check-run` on an already registered check | Request start to verified saved-check result | 6.482 (4.095–7.598) | 0.728 (0.718–0.773) |

The fresh CLI pairs alternated order and shared the same prompt and fixture within each pair. `--page` and the first instruction changed together. The measured median of paired first-launch savings was 2.624 s. Skill lookups went from one to zero, tool calls from two to one, and model generation requests from three to two per trial. Median input tokens fell from 46,965 to 30,867 (uncached 6,005 to 4,380); output fell from 278 to 192. Common tool discovery cost 0.945 s outside the table. Each fresh process's startup is included. The benchmark grades the answer, actual navigation and owned tab cleanup. These trials cannot isolate the effect of argument syntax or predict model or network costs elsewhere.

In the app-server read pairs the new process is timed from launch and the reused process from just before sending the next turn. Both generate twice per read. The reused process took 9.850 s to produce its first verified answer and kept a median 123 MiB root RSS between reads. Median uncached input fell from 3,944 to 861 tokens; median total input rose from 27,496 to 29,533. Process, thread, connection and cache effects were measured together. The plugin does not enable this harness on install.

The saved-check pairs exercise unchanged, changed, redirect, and recovery states. Registration and the first complete baseline are outside the repeated timings. The direct path retains the browser work and baseline behavior of `check-run`, with zero model calls or tokens. The reused model path generated twice per repeated check, with median uncached input of 487 tokens and 123 output tokens. The result applies to a check already defined by name. It does not estimate the time to interpret a new natural-language task or compare competing browsers.

Reproduce on a Mac with the official Ardia CLI connected. Use a new output path for each run. The first two commands need no model or credentials. The last two explicitly opt into model calls and temporary full local process access. Use a disposable development environment for model trials. Timing and usage can vary by version, configuration and provider load.

```sh
out=$(mktemp -d)
python3 examples/agent_transport_benchmark.py --output "$out/fixed" --fixed-rounds 1 --compact-cli-plan
python3 examples/agent_reuse_benchmark.py "$out/direct" --direct-only
python3 examples/agent_transport_benchmark.py --output "$out/cli-pairs" --fixed-rounds 0 \
  --model-rounds 4 --compare-cli-guidance --model-diagnostics --timeout 90
python3 examples/agent_reuse_benchmark.py "$out/reuse" --with-model
```

See [the experiment guide](examples/README.md) for output and controls. The runs above were distinct experiments and their durations cannot be added together.

## Reading dense pages: before/after

Ardia Task's one-shot reads skip the CLI's automatic action-change reports using `--no-changes`.
The explicit snapshot tool is unchanged. This addresses failures in parallel read plans on large pages.
Paired synthetic loopback runs, 8 measured runs per arm per case after warmup, alternating execution order
on the same Mac with Ardia CLI 0.7.0. Exact results include the expected labeled failure for the missing selector
and correct results for the other pages. The harness checks for leftover fixture tabs and tracked tasks after each run.

| Fixture | 0.3.0 exact | With fix exact | 0.3.0 median (ms) | With fix median (ms) |
| --- | ---: | ---: | ---: | ---: |
| Single read, light | 8/8 | 8/8 | 526.5 | 378.5 |
| Single read, 180 cards | 8/8 | 8/8 | 641.3 | 432.7 |
| Four-page plan, light | 8/8 | 8/8 | 1,272.3 | 1,035.6 |
| Two-page plan, 180 cards/page | 0/8 | 8/8 | n/a | 516.9 |
| Two-page plan, 360 cards/page + 150 ms server delay | 0/8 | 8/8 | n/a | 680.7 |
| Three-page plan, one expected missing selector | 8/8 | 8/8 | 3,520.4 | 3,366.5 |

Medians include successful runs only. These are not end-to-end model, live site, or competitor timings.

To reproduce from this checkout, prepare a separate 0.3.0 checkout, then run:

```sh
python3 examples/compare_dense_reads.py --baseline-dir /path/to/ardia-agent-tools-0.3.0 --rounds 8
```

## 0.3.0: two pages, four fields

Read the heading and release note on each of two independent localhost pages. All three methods returned the same fields. Warmed and run in rotating order, 12 samples each. Apple M4 Pro, Ardia 0.2.50 / CLI 0.7.0. No model, login, or internet latency in the table.

| Method | Native CLI invocations | Median | p90 |
| --- | ---: | ---: | ---: |
| Eight separate, serial CLI commands | 8 | 1,364.7 ms | 1,379.7 ms |
| Two hand-written native batches, run concurrently | 2 | 525.5 ms | 543.1 ms |
| **One Ardia Agent Tools MCP plan**, runs two native batches | **2** | **532.3 ms** | **545.5 ms** |

The plan's median was about 61% below the serial workflow and 6.8 ms above the optimized native baseline. These are browser-operation timings from a running MCP client, not end-to-end agent or competitor speeds. A shell script can also launch both batches in one shell call; the plan replaces shell syntax and cleanup code with labeled URLs and fields.

A missing selector on one page did not discard the other result. The plan reported the failure, and no fixture tabs or task IDs were listed after cleanup. When cleanup cannot be verified, the tool reports a tracked task ID for targeted follow-up.

```sh
python3 examples/read_plan_smoke.py --rounds 12
```

## 0.2.1: one page, one field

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

## Ardia Agent Tools 0.4.0: test the workflows, not a speed leaderboard

Apple Silicon M4 Pro, Ardia 0.2.50, official CLI 0.7.0. Four fixed GitHub release pages (FastAPI, Pydantic, HTTPX, Requests); equal selectors, two fields per page, two concurrent background tabs, one warmup per arm, six warmed rotated trials per arm. Page access/reading/cleanup measured; excludes model time. All 18 runs were exact and left no test tabs.

| Browser-tool path | Correct | Median | p90 |
| --- | ---: | ---: | ---: |
| Hand-written parallel Ardia CLI batches | 6/6 | 2.521 s | 2.702 s |
| Ardia Task 0.3.0 | 6/6 | 5.641 s | 5.825 s |
| Ardia Agent Tools 0.4.0 | 6/6 | 2.522 s | 2.731 s |

```sh
git worktree add --detach /tmp/ardia-old-ref aa711216a350b58d1d79ab81ec9673c79cef434d
python3 examples/compare_public_releases.py --candidate-dir "$PWD" --baseline-dir /tmp/ardia-old-ref
python3 examples/workflow_proof.py --repeats 6 --public
```

Six real-browser fixture rounds passed comparison, a saved baseline in a fresh process, unchanged, changed, login redirect, and recovery from the last good baseline. Across the rounds, 18 preview checks passed (narrow layout, deliberate horizontal overflow, and desktop control). Median saved check: 417 ms across 30 calls; preview inspection: 870 ms across 18 calls. The same harness also checked three public dbt-plan sources separately from those fixture outcomes. No original tab closed or gained focus, and no named test tab remained. The public pages can change; they are not a permanent test oracle.

Freshly installed Codex (0.172.0, GPT-6.2 Astra) chose the installed tool from natural language for a GitHub/PyPI comparison (correct version `0.18.6`, 25.10 s end to end, 2 tool calls) and public 390 px preview inspection (18.93 s, 1 tool call). On-demand repeat used two tool calls, found its persisted check and returned “No changes” in a separate session when given approval for the saved-check tool in the temporary test profile; without approval the noninteractive run was blocked. Claude Code installation passed; an authenticated Claude Code run was not checked. These are task-level samples, not cross-browser speed claims.
