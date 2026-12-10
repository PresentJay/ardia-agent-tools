# Ardia Agent Tools

[![GitHub stars](https://img.shields.io/github/stars/PresentJay/ardia-task?style=flat)](https://github.com/PresentJay/ardia-task/stargazers)
[![Checks](https://github.com/PresentJay/ardia-task/actions/workflows/checks.yml/badge.svg?branch=main)](https://github.com/PresentJay/ardia-task/actions/workflows/checks.yml)
[![Apache 2.0](https://img.shields.io/github/license/PresentJay/ardia-task)](LICENSE)

[Website](https://presentjay.github.io/ardia-task/) · [Install](#install-once) · [Contribute](CONTRIBUTING.md)

Give Claude Code or Codex its own Ardia background tab without losing the one you're using. This unofficial plugin bundles an automatically discoverable skill, a local read-focused MCP server, and an optional CLI.

**Requires:** macOS, Python 3, and a running Ardia with the [official Command Line plugin](https://ardia.dev/cli/) enabled. No model key, extra daemon, or remote browser endpoint. Install only in a local agent on the same Mac.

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

Open a new session after installing. These commands add a community marketplace; they do not install from an official curated directory.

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
