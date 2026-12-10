# Ardia Agent Tools

[![GitHub stars](https://img.shields.io/github/stars/PresentJay/ardia-task?style=flat)](https://github.com/PresentJay/ardia-task/stargazers)
[![Checks](https://github.com/PresentJay/ardia-task/actions/workflows/checks.yml/badge.svg?branch=main)](https://github.com/PresentJay/ardia-task/actions/workflows/checks.yml)
[![Apache 2.0](https://img.shields.io/github/license/PresentJay/ardia-task)](LICENSE)

[Website](https://presentjay.github.io/ardia-task/) · [Install](#install-once) · [Contribute](CONTRIBUTING.md)

**Arc-style browsing. No second browser for your agent.** Ardia Agent Tools gives Claude Code or Codex a direct path to Ardia's native CLI batches. Keep working in your own tab while the agent reads and compares pages in its own.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/batch-demo.png">
  <img src="docs/batch-demo.gif" width="840" alt="Execution diagram: eight serial CLI commands versus one Ardia Task request that runs two native batches in parallel. Local medians 1,365 ms and 532 ms; hand-written parallel batches 526 ms.">
</picture>

[Static infographic](docs/read-plan.svg) · [Benchmark and reproduction](PERFORMANCE.md)

**Ask for results, not browser commands.** One read plan builds one native Ardia batch per page, runs up to two in parallel, and closes its own tabs. If one page fails, the other result is still returned.

In a local test with two pages and four fields, the plan took **532 ms**, within **7 ms** of hand-written parallel batches (**526 ms**). Eight serial CLI commands took **1,365 ms**. Medians of 12 runs per method, excluding model time. [How to reproduce](PERFORMANCE.md).

Ardia already does background tabs. This plugin makes batching the default for common reads in Codex and Claude Code, with no second browser or extra key. Inspired by [Aside's external-agent interface](https://docs.aside.com/help/developers) and [ego(lite)'s task-scoped Spaces](https://www.egolite.app/document/en/docs/space); it doesn't add their broader controls or isolate accounts.

**Requires:** macOS, Python 3, and a running Ardia with the [official Command Line plugin](https://ardia.dev/cli/) enabled. Install only in a local agent on the same Mac.

## Install once

1. In Ardia, enable **Settings → Plugins → Command Line**, approve control if prompted, and check `ardia --version`.
2. Run the two commands below for your agent, then start a new local session.

**Claude Code**
```sh
claude plugin marketplace add https://github.com/PresentJay/ardia-task.git
claude plugin install ardia-task@presentjay-ardia
```

**Codex** (with plugin marketplace support)
```sh
codex plugin marketplace add PresentJay/ardia-task --ref main
codex plugin add ardia-task@presentjay-ardia
```

Open a new local session after installing. If the trial prompt cannot connect, first confirm Ardia is open, `ardia --version` works, and the app has approved CLI control; then check the client's plugin/MCP status. These commands add a community marketplace; they do not install from an official curated directory.

Then ask normally:

> Use Ardia to read the main heading on https://example.com without switching my tab.

> Ardia로 두 미리보기 URL의 제목이랑 상태를 읽고 바뀐 점만 알려줘. 내가 보는 탭은 그대로 둬.

The skill routes one field to `ardia_read_page`, several pages or fields to `ardia_read_plan`, and work you want to resume to a task ID. The plan accepts 1–4 authorized pages, up to four CSS text fields per page, and caps field output at 1,500 characters (reported when truncated). Task separation doesn't separate account logins.

## What the MCP exposes

| Tool | Use |
| --- | --- |
| `ardia_read_plan` | Compare pages or read several text fields. Results are labeled by page and per-page failures are reported. |
| `ardia_read_page` | Read a selector on one URL and close the background tab in the same call. |
| `ardia_task_start` · `ardia_task_snapshot` · `ardia_task_read` | Open a task, inspect its interactive snapshot, or read a specific element in later calls. |
| `ardia_task_close` · `ardia_tasks_list` | Close only the tracked task or list local task IDs. The list isn't a liveness check. |

Only opening/closing the task's own tabs mutates browser state. The MCP does not expose arbitrary scripts, cookies, credentials, external submissions, or access to foreground tabs. Page text is untrusted.

## Standalone MCP or CLI

If plugin installation is unavailable, clone the repository and register `python3 /absolute/path/to/ardia-task/ardia_mcp.py` as a **local stdio** MCP server. The standalone skill lives at `skills/ardia-workflow`.

```sh
./ardia-task start https://example.com   # prints {"task":"aw-..."}
./ardia-task snapshot aw-...
./ardia-task read aw-... h1
./ardia-task close aw-...
```

## Try it without signing in

```sh
python3 examples/demo.py all
python3 examples/mcp_smoke.py
python3 examples/read_plan_smoke.py --rounds 1
```

Both start a synthetic loopback site. The CLI examples cover a docs preview, a parallel release comparison, and resuming a task across invocations. The MCP smoke covers negotiation, tool discovery, reading, and cleanup. See [examples and references](examples/README.md).

## Contribute

See [the local performance comparison](PERFORMANCE.md). Start with [the contribution guide](CONTRIBUTING.md) and [open issues](https://github.com/PresentJay/ardia-task/issues).

## License

[Apache License 2.0](LICENSE). This independent project is not affiliated with Ardia, Anthropic, or OpenAI.
