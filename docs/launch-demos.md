# Launch demos and post drafts (v0.7)

Materials for issue #7. Nothing here has been posted. Posting to Arc communities or Show HN needs the owner's go-ahead.

Goal: find out which use case Arc users want most (compare, check again, or preview inspect), then use that to order v0.9 and v0.10.

## Before recording

- Use a clean Ardia window with only public tabs. Hide bookmarks, profile names and other tabs.
- Run `./ardia-agent-tools doctor` and start recording only after it prints `Ready:`.
- Keep the user's own tab visible and unchanged during each clip. That is the point of the demo.
- Use only the public pages below. They were checked with the CLI on 2026-12-18. Each read finished in about 2.5 s, and the tracked task list was empty afterward.

## Clip 1: Compare (about 20 s)

Agent prompt:

> In Ardia, compare the release titles on https://github.com/PresentJay/ardia-agent-tools/releases/tag/v0.6.0 and https://github.com/PresentJay/ardia-agent-tools/releases/tag/v0.5.2. Keep my tab where it is.

CLI equivalent for a terminal-only clip:

```sh
./ardia-agent-tools plan \
  --page v0.6.0 https://github.com/PresentJay/ardia-agent-tools/releases/tag/v0.6.0 'title=h1' \
  --page v0.5.2 https://github.com/PresentJay/ardia-agent-tools/releases/tag/v0.5.2 'title=h1'
```

Show: the user's tab stays put, the answer lists both titles, and no extra tabs remain.

## Clip 2: Check again (about 30 s, two sessions)

Session 1 prompt:

> Save a check called release-watch for the title of https://github.com/PresentJay/ardia-agent-tools/releases/tag/v0.6.0 and run it once.

Session 2 (new agent session) prompt:

> Run my release-watch check again and show only what changed.

CLI equivalent:

```sh
echo '{"pages":[{"label":"latest","url":"https://github.com/PresentJay/ardia-agent-tools/releases/tag/v0.6.0","fields":[{"name":"title","selector":"h1"}]}]}' \
  | ./ardia-agent-tools check-save release-watch
./ardia-agent-tools check-run release-watch   # baseline_created
./ardia-agent-tools check-run release-watch   # unchanged
```

Show: the first run creates a baseline and the second reports `unchanged`. Cut to the new session to show the check survives it.

## Clip 3: Preview inspect (about 20 s)

Agent prompt:

> At 390 px, does https://presentjay.github.io/ardia-agent-tools/ overflow horizontally? Are the Install and GitHub links visible?

CLI equivalent: `./ardia-agent-tools preview https://presentjay.github.io/ardia-agent-tools/ --width 390`

Show: `scroll_width` equals `width` (no overflow), and the headings and visible controls are listed. Say on screen that it does not click anything.

## Making the GIFs

Record each clip with macOS Screenshot (`⇧⌘5`, record selected portion) at 1280×800, then convert:

```sh
ffmpeg -i clip.mov -vf "fps=12,scale=840:-1:flags=lanczos" -loop 0 docs/demo-compare.gif
```

Keep each GIF under 5 MB and add a still PNG for reduced motion, as `docs/batch-demo.*` does. The recordings themselves are not in this PR.

## Measuring interest

Use one link per clip so replies and clicks can be told apart. For example, link each post to the README anchors `#three-things-to-try`, `#install-once` and `PERFORMANCE.md`. Count the following per use case for 7 days:

- replies asking for or praising that use case
- issues opened that mention it
- stars and README traffic for the week (GitHub Insights → Traffic)

The use case with the most explicit requests goes first in v0.9.

## Draft: Show HN

**Title:** Show HN: Ardia Agent Tools – let Claude Code and Codex use background tabs in your browser

**Body:**

I moved from Arc to Ardia and wanted my coding agents to check pages without taking over the tab I was reading. Ardia Agent Tools is a small open-source plugin (Python stdlib, Apache-2.0) for Claude Code and Codex. It gives the agent its own background tabs through Ardia's official CLI.

Three things it does:

- Compare: "compare the release notes on these two pages". Each page is one native batch, two run in parallel, and tabs close themselves.
- Check again: save a named read-only check, rerun it in a later session, and get only the verified changes. An unreadable page is reported as unknown and doesn't overwrite the baseline.
- Preview inspect: "at 390 px, does this overflow, and is the menu visible?" It reads headings and visible controls and never clicks.

Install is one line per agent. Then ask "Check my Ardia setup" and a doctor check tells you the one thing to fix if something is missing.

It's read-focused on purpose: no arbitrary scripts, no cookie export, no access to your foreground tab. Benchmarks and how to reproduce them are in PERFORMANCE.md.

Which of the three would you use first? That decides what I build next.

https://github.com/PresentJay/ardia-agent-tools

## Draft: Arc community post

**Title:** Moved from Arc to Ardia? Your coding agent can now use its own background tabs

Short version of the Show HN body, plus one GIF (the compare clip), then: "Which would you use: compare, check again, or preview inspect? Reply with the number." Follow the community's self-promotion rules and post only where tools like this are allowed.
