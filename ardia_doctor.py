"""Read-only first-run checks. Each failed check carries exactly one next action."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from ardia_tasks import VERSION

PLUGIN = "ardia-agent-tools@presentjay-ardia"
REPO = "PresentJay/ardia-agent-tools"
MIN_PYTHON = (3, 9)
INSTALL = {
    "claude": f"claude plugin marketplace add https://github.com/{REPO}.git && claude plugin install {PLUGIN}",
    "codex": f"codex plugin marketplace add {REPO} --ref v{VERSION} && codex plugin add {PLUGIN}",
}
NEXT = {
    "python": "Install Python 3.9 or later (macOS: xcode-select --install), then rerun doctor.",
    "ardia_cli": "Install Ardia, enable Settings > Plugins > Command Line (https://ardia.dev/cli/), then rerun doctor.",
    "ardia_running": "Open Ardia if needed and check that the CLI points to its data directory, then rerun doctor.",
    "cli_control": "In Ardia, open Settings > Plugins > Command Line and approve control, then rerun doctor.",
    "agent": "Install Claude Code or Codex, then run its install command from the README.",
}
CONTROL_REFUSAL = ("control is off", "control is disabled", "not approved", "approval required",
                   "permission denied by ardia", "control refused")


def _run(*args, timeout=10):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)
    return p, (p.stderr or p.stdout).strip()[:300]


def find_cli():
    candidate = shutil.which("ardia") or str(Path.home() / ".local/bin/ardia")
    return candidate if os.access(candidate, os.X_OK) else None


def _row(name, ok, detail, next_action=None):
    return {"check": name, "status": "ok" if ok else "fail", "detail": detail,
            **({} if ok else {"next": next_action or NEXT[name]})}


def _skip(name, detail):
    return {"check": name, "status": "skip", "detail": detail}


def _plugin_ids(agent):
    # Documented read-only listings; neither command changes client configuration.
    p, err = _run(agent, "plugin", "list", "--json", timeout=20)
    if p is None or p.returncode:
        return None, err or "plugin list failed"
    try:
        data = json.loads(p.stdout)
    except ValueError:
        return None, "unexpected plugin list output"
    rows = data.get("installed", []) if isinstance(data, dict) else data
    ids = {r.get("id") or r.get("pluginId") for r in rows
           if isinstance(r, dict) and r.get("enabled") is not False}
    return ids, ""


def _agent_rows():
    rows, found = [], {}
    for agent in ("claude", "codex"):
        name = f"{agent}_plugin"
        if not shutil.which(agent):
            rows.append(_skip(name, f"{agent} not on PATH"))
            continue
        ids, err = _plugin_ids(agent)
        found[agent] = bool(ids and PLUGIN in ids)
        rows.append(_row(name, found[agent], "registered" if found[agent] else err or "not registered",
                         f"Run: {INSTALL[agent]}  (then start a new session)"))
    if any(found.values()):
        # One registered agent is enough; the other one is optional.
        rows = [r if r["status"] != "fail" else _skip(r["check"], f"optional: {r['next']}") for r in rows]
    elif not found:
        rows.append(_row("agent", False, "neither claude nor codex is on PATH"))
    return rows


def diagnose(agents=True):
    rows = [_row("python", sys.version_info[:2] >= MIN_PYTHON, sys.version.split()[0])]
    cli = find_cli()
    if not cli:
        rows.append(_row("ardia_cli", False, "ardia not on PATH or ~/.local/bin/ardia"))
    else:
        p, out = _run(cli, "--version")
        rows.append(_row("ardia_cli", bool(p and not p.returncode), out or cli))
    if rows[-1]["status"] != "ok":
        rows += [_skip("ardia_running", "needs ardia_cli"), _skip("cli_control", "needs ardia_cli")]
    else:
        p, out = _run(cli, "call", "hello", "--json")
        ok = bool(p and not p.returncode)
        try:
            detail = f"Ardia {json.loads(p.stdout)['version']}" if ok else out
        except (ValueError, KeyError, TypeError):
            detail = "control socket answered"
        refused = any(reason in out.lower() for reason in CONTROL_REFUSAL) if not ok else False
        rows.append(_row("ardia_running", ok or refused, "Ardia answered" if refused else detail))
        if rows[-1]["status"] != "ok":
            rows.append(_skip("cli_control", "needs ardia_running"))
        elif refused:
            rows.append(_row("cli_control", False, detail))
        else:
            # Test the running browser's control socket, independent of installed manifest metadata.
            p, out = _run(cli, "call", "status", "--json")
            try:
                ok = bool(p and not p.returncode and isinstance(json.loads(p.stdout).get("version"), str))
            except (AttributeError, ValueError):
                ok = False
            refused = any(reason in out.lower() for reason in CONTROL_REFUSAL) if not ok else False
            rows.append(_row("cli_control", ok, "status read succeeded" if ok else out or "No valid status response",
                             None if refused else "Check Ardia and Command Line compatibility, then rerun doctor."))
    if agents:
        rows += _agent_rows()
    return {"ready": all(r["status"] != "fail" for r in rows), "checks": rows}


def render(report):
    lines = []
    for r in report["checks"]:
        lines.append(f"[{r['status']:>4}] {r['check']}: {r['detail']}")
        if "next" in r:
            lines.append(f"       next: {r['next']}")
    lines.append("Ready: ask your agent to read a page in Ardia." if report["ready"]
                 else "Not ready: fix the first 'next' above and rerun doctor.")
    return "\n".join(lines)
