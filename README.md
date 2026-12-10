# Ardia Agent Tools

[![GitHub stars](https://img.shields.io/github/stars/PresentJay/ardia-task?style=flat)](https://github.com/PresentJay/ardia-task/stargazers)
[![Checks](https://github.com/PresentJay/ardia-task/actions/workflows/checks.yml/badge.svg?branch=main)](https://github.com/PresentJay/ardia-task/actions/workflows/checks.yml)
[![Apache 2.0](https://img.shields.io/github/license/PresentJay/ardia-task)](LICENSE)

[Website](https://presentjay.github.io/ardia-task/) · [Install](#install-once) · [Contribute](CONTRIBUTING.md)

Keep your Arc-style Ardia workspace. Let Claude Code or Codex read pages in tabs it owns, without handing over the tab you're using. Ardia Agent Tools adds a small local MCP and an agent skill on top of the official CLI.

**Why add it?** Ask for a page heading or status in plain language. A one-off read handles open → read → cleanup in one typed call. Longer reads get a task ID to resume or close separately. No CLI syntax to remember, no additional model, no remote listener.

Ardia itself already supports background tabs and agents. We took inspiration from [Aside's bring-your-own-agent interface](https://docs.aside.com/help/developers) and [ego(lite)'s task-scoped Spaces](https://www.egolite.app/document/en/docs/space). This plugin is for Ardia only; it doesn't add those products' full browser controls, integration, account isolation, or Arc support.

**Measured on the same Mac:** 545 ms median via MCP vs. 630 ms for three separate CLI commands and 462 ms for one native batch. The raw batch is faster. Pick this for the narrow agent interface and tab lifecycle, not to replace the native CLI in scripts. [All four methods and how to reproduce](PERFORMANCE.md).

**Requires:** macOS, Python 3, and a running Ardia with the [official Command Line plugin](https://ardia.dev/cli/) enabled. Install only in a local agent on the same Mac.

## Install once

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

> Ardia로 두 미리보기 페이지의 제목을 확인하고 바뀐 점만 알려줘.

The bundled skill routes one-off reads to `ardia_read_page` and multi-step reads to a reusable task ID. You don't need to remember the tool name. Tool use is still subject to client permissions, and task separation doesn't separate account logins.

## What the MCP exposes

| Tool | Use |
| --- | --- |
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
```

Both start a synthetic loopback site. The CLI examples cover a docs preview, a parallel release comparison, and resuming a task across invocations. The MCP smoke covers negotiation, tool discovery, reading, and cleanup. See [examples and references](examples/README.md).

## Contribute

See [the local performance comparison](PERFORMANCE.md). Start with [the contribution guide](CONTRIBUTING.md) and [open issues](https://github.com/PresentJay/ardia-task/issues).

## License

[Apache License 2.0](LICENSE). This independent project is not affiliated with Ardia, Anthropic, or OpenAI.
