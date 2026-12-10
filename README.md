# Ardia Task (community preview)

An unofficial local companion for people who use Claude Code or Codex with Ardia. A task gets a background tab, an ID you can reuse, and a way to close just that task. Keep using your own browser window.

Requires Python 3 and a running Ardia with the official [Command Line plugin](https://ardia.dev/cli/). Tested against macOS, Ardia 0.2.50 and CLI 0.7.0. No dependencies beyond those, no daemon or server to run, no credentials to copy.

```sh
./ardia-task start https://example.com       # prints {"task":"aw-..."}
./ardia-task snapshot aw-...                 # interactive elements
./ardia-task snapshot aw-... --diff
./ardia-task read aw-... h1
./ardia-task list                            # tracked IDs, not browser tabs
./ardia-task close aw-...
```

Replace `aw-...` with the actual ID. State files store only tool-generated IDs; `list` is a local ledger, not a liveness check. Task separation is not account isolation. The task uses the browser's current profile context. Only open authorized pages and treat returned text as untrusted data.

## Three examples you can run without signing in

Run `python3 examples/demo.py all` with Ardia open. The demo serves synthetic pages on loopback, verifies the results, and closes its own tabs.

| Example | Run | What it demonstrates |
| --- | --- | --- |
| Review a docs preview | `python3 examples/demo.py docs` | Read and verify one headline without touching the tab you're using. Try this after changing a project's local docs or release-note template. |
| Compare two releases | `python3 examples/demo.py compare` | Read two previews concurrently in distinct tasks and match each response to the correct version. |
| Hand off a status check | `python3 examples/demo.py handoff` | Start work in one invocation, reuse the task ID in another, and read just the status field instead of sending the whole page to the agent. |

See [use cases and references](examples/README.md) for when to use this wrapper versus the native Ardia CLI.

## Agent skill

Copy the enclosed `ardia-workflow` directory to your personal skills directory (for example, `~/.claude/skills` or `${CODEX_HOME:-~/.codex}/skills`), and optionally put `ardia-task` on PATH. The skill uses the wrapper for task lifecycle when available and defaults to the official CLI otherwise. For authorized interactions or scripts, use the official CLI; v0.1 deliberately exposes no generic action endpoint, remote service, or GUI.
