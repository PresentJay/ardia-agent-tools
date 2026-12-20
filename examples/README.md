# Use cases

The useful unit isn't a new browser command; it's a browser task with an ID and a cleanup step. The examples below are deliberately read-only and use no real accounts.

- **Docs preview:** An agent is already editing release notes in a worktree. Ask it to verify a particular title on your local preview, not browse your currently open tab. The script reads only `h1` and checks the expected text.
- **Side-by-side release check:** Compare an old rendering and a preview URL while you continue browsing. Use independent task IDs so a job never depends on the other job's selected tab. The demo compares known fixture headings; it does not benchmark or diff whole websites.
- **Handoff after an interruption:** Keep the task ID in the same work context. A later process can read a status field and close the tab, provided the session still exists. This does not make the session permanent or isolate account data.

### What influenced the design

- [Ardia's official CLI](https://ardia.dev/cli/) already provides background tabs, DevTools, and scripts. Use it for richer interactions; this project adds an opinionated task lifecycle and read-only entry points.
- [ego(lite) Spaces](https://www.egolite.app/document/en/docs/space) illustrate reusing a task ID and keeping parallel results separate. Task IDs here are CLI sessions; since v0.8.0 a task that stays open also gets its own sidebar group.
- [Aside's developer guide](https://docs.aside.com/help/developers) distinguishes direct browser scripting from handing a job to a built-in agent. Ardia Task stays on the direct-control side.

Run `python3 examples/workflow_proof.py --repeats 1` with a running Ardia and its CLI to exercise a same-URL missing marker and selective retry against synthetic localhost pages.

## Check the agent space on your Ardia

```sh
python3 examples/space_check.py            # groups, your shown tab, cleanup, concurrent reads
python3 examples/space_check.py --handoff  # also shows one task tab to you, then puts yours back
python3 examples/action_check.py           # safe actions on a loopback shop; the dialog is auto-denied
python3 examples/action_check.py --dialog  # you answer the real dialog: wait once, Allow once
```

Opt-in and local; it uses loopback pages only. While it runs, it polls which tab each window shows and reads only tab IDs. It fails if that ever changes (except during `--handoff`), or if any task tab, `Agent · 127.0.0.1` group or tracked task is left after success, a missing selector, a 3-second timeout and four concurrent reads.

## Compare browser paths with and without Codex

Run on macOS with Ardia and the official CLI already connected. The fixed benchmark never starts a model.

```sh
python3 examples/agent_benchmark.py --direct-rounds 10 --output /tmp/ardia-fixed-run
python3 examples/read_plan_smoke.py --rounds 12  # fixed two-page latency with an already initialized MCP server
```

The fixed jobs read two fields on each of 1, 2, or 4 independent pages. The paths are separate serial CLI commands, handwritten parallel native batches, one MCP plan, and independent requests queued on one stdio MCP connection. A warmup per path and size precedes the rotating measured order. Fixed job time includes subprocess startup, response grading, and the MCP task-ledger check. Independent request times start when the initialized client submits all requests and end at each response.

Opt in to real model calls with `--agents`. Supply your installed official CLI skill and a new output directory. This runs one single-read warmup per arm followed by fresh Codex sessions for a single read, two-source comparison, and five saved-check stages per round. The arms share the same prompt, fixture state, Codex model and reasoning setting. Each arm keeps its own saved-check state across stages. `--timeout` applies equally to each invocation, including failed attempts. Use a separate output directory for a pilot.

```sh
python3 examples/agent_benchmark.py --agents --direct-rounds 0 --rounds 2 --timeout 90 \
  --model gpt-6.2-astra --effort low --official-skill "$HOME/.agents/skills/ardia/SKILL.md" \
  --output /tmp/ardia-codex-run
```

If the installed Ardia CLI cannot reach the app from the workspace sandbox, `--sandbox danger-full-access` applies the same temporary process setting to all arms. Use it for this synthetic run only when you trust the local CLI and tool configuration. To measure saved checks with both operations preapproved in the temporary state directory, pass `--approve-synthetic-checks`. The flag changes only this invocation and is recorded in the manifest. An already connected ego lite can be added with `--ego-cli PATH --ego-skill PATH`. Use `ego-browser skill` to obtain the guide for the installed version. The harness uses task-space inventory for ego and Ardia window/tab inventory for Ardia. It closes only newly created Ardia tabs matching its fixture origin and stops additional trials if owned cleanup cannot be confirmed. Ego space counts cover inventory changes after each request. They do not show which window was focused during the request.

`trials.jsonl` contains allowlisted tool labels, exact-answer verdicts, attempt durations, tool errors, token counters, resource samples and browser checks. It omits raw transcripts, page text, URLs, commands and process identifiers. `manifest.json` records settings and source hashes. Recompute `summary.json` from the rows with `--summarize /tmp/ardia-codex-run/trials.jsonl`. `null` marks unobserved data or a percentile withheld for fewer than 10 samples. Successful latency and latency across all attempts are both available. Timing for answer verification excludes the subsequent tab inventory and emergency cleanup. Counts of extra page visits and failed tool calls can reveal retries, but also include repeated reads that were part of the chosen workflow.

CPU and peak RSS are observed separately for the invocation process tree and the shared browser application and helpers. The browser baseline is the last sample before the job. The invocation baseline has no processes from the invocation. Browser counters can include unrelated activity, shared memory may be counted in multiple RSS values, and 200 ms sampling can miss short-lived processes and intermediate peaks. The waited CPU counter comes from `/usr/bin/time -p`. Codex's JSONL exposes completed conversation turns and reported token counters, with no separate count for provider inference turns. Navigation headers, unpredictable answers and tool-event categories together catch common HTTP or source shortcuts. This is an audit for cooperative trial prompts.

## Pass a read plan in one short CLI call

Use the local executable with one `--page LABEL URL NAME=SELECTOR ...` group per page. Quote each URL and field argument according to your shell. The usual plan validation, result, retry plan and background tab cleanup also apply to this form.

```sh
./ardia-agent-tools plan \
  --page old 'http://127.0.0.1:8000/old' 'heading=main h1' \
  --page new 'http://127.0.0.1:8000/new' 'heading=main h1' 'note=#note'
```

An agent host can describe this syntax in its session instructions so a natural-language request can go straight to a batch call. For a host with the MCP server already registered, the equivalent instruction is to call `ardia_read_plan` once with the requested pages and CSS text selectors, then answer using the returned fields.

In `agent_transport_benchmark.py`, `--compact-cli-plan` and `--direct-mcp-plan` opt into these recipes for their respective arms. `--model-diagnostics` adds allowlisted startup, transport, completion and token metadata to the JSONL and uses local monotonic reception times. The baseline skill and JSON-stdin invocation remain available with the default flags.

## Reproduce the startup and repeat-check experiments

The paired transport and reuse scripts use generated two-page loopback fixtures and a separate local state directory for each run. They verify the fixture response, actual visits, and their own background tab cleanup. The transport harness defaults to fixed CLI and MCP calls. `--model-rounds 4 --fixed-rounds 0 --compare-cli-guidance --model-diagnostics` switches to four alternating pairs of fresh CLI sessions, comparing the CLI skill lookup with the short first instruction. The compact path checks that the model actually used `--page`. The harness projects output to timing, routes, status, counters, fixture labels and hashes, and stops further trials on observed Codex HTTP 429. Use `--summarize PATH/trials.jsonl` to regenerate paired transport aggregates.

The reuse experiment requires an explicit mode. `--with-model` compares fresh app-server processes with a reused process and thread, including a seed turn. `--direct-only` runs the four named-check scenarios without launching Codex. See [measurements and commands](../PERFORMANCE.md#agent-startup-and-saved-check-experiments). The app server, transport proxies, single-tool MCP variant, fixture skill, and optional reference adapters are research tools under `examples/`. The installed skill and MCP catalog come from the main package. Use Python 3.10 or later for these experiment scripts, and use a disposable development environment for model runs with full local process access. Keep run directories local.

## Clean-install acceptance

`examples/acceptance.py` asks a real agent three plain-language requests that never name a tool. It then records which Ardia tool the agent picked first, whether the answer contains the expected heading, and whether the task ledger is empty afterward. The requests read a synthetic docs page, compare two synthetic release pages, and ask the agent to check Ardia setup. Pages come from the loopback fixture in `demo.py`.

```sh
python3 examples/acceptance.py --agent claude --model haiku   # loads this checkout with --plugin-dir; user plugins and settings are excluded
python3 examples/acceptance.py --agent codex                  # --ignore-user-config, this checkout's MCP server and skill, read-only sandbox
```

Each row reports the client version, model, permissions, selected tool and pass/fail fields. The script exits 0 only if every case passes. It uses your existing agent login and makes model calls, so it is local and opt-in.

| Part | Where it runs |
| --- | --- |
| Transcript parsers, grading negative controls, routing contract (expected tool exists, the skill names it, prompts do not) | CI, `tests/test_acceptance.py` |
| doctor outcomes against stub CLIs (missing CLI, Ardia unreachable, control not approved, ready, no agent plugin) | CI, `tests/test_doctor.py` |
| A real model picking the tool, a real Ardia read, tab cleanup | Local only, `examples/acceptance.py` |
| Installing from the GitHub marketplace on a clean machine | Not automated. Claude runs load the checkout with `--plugin-dir`, and Codex runs register the MCP server and skill directly, because a temporary config dir has no agent login. |
