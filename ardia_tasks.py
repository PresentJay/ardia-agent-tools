"""Shared Ardia Task lifecycle for the CLI and MCP server."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import uuid
from urllib.parse import urlsplit

VERSION = "0.2.1"
TASK = re.compile(r"aw-[a-f0-9]{16}\Z")

def state_dir():
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "ardia-workflow"

def cli():
    candidate = shutil.which("ardia") or Path.home() / ".local/bin/ardia"
    if not os.access(candidate, os.X_OK):
        raise ValueError("Install the official Ardia Command Line plugin first.")
    return str(candidate)

def call(task, *args, timeout=25):
    p = subprocess.run([cli(), "browse", "--session", task, "--pin-tab", *args],
                       text=True, capture_output=True, timeout=timeout)
    if p.returncode:
        reason = p.stderr.strip()
        if not reason:
            try:
                answer = json.loads(p.stdout)
                if isinstance(answer, list):
                    reason = next((x.get("error") for x in answer if x.get("success") is False), "")
                elif isinstance(answer, dict):
                    reason = answer.get("error") or ""
            except (ValueError, AttributeError):
                pass
        raise RuntimeError(f"Ardia command failed ({p.returncode}): {str(reason or 'see Ardia CLI diagnostics')[:500]}")
    return p.stdout

def task_file(task):
    if not TASK.fullmatch(task):
        raise ValueError("Invalid task ID.")
    return state_dir() / task

def tracked(task):
    f = task_file(task)
    if not f.is_file():
        raise ValueError("This task is not tracked. Start a new one; do not attach to an existing tab.")
    return f

def reserve():
    task = "aw-" + uuid.uuid4().hex[:16]
    f = task_file(task)
    f.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    f.touch(mode=0o600, exist_ok=False)
    return task

def check_url(value):
    url = urlsplit(value)
    if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
        raise ValueError("Provide an http(s) page URL without embedded credentials.")

def check_selector(selector):
    if not selector.strip() or selector.startswith("-"):
        raise ValueError("Pass a CSS selector, not a CLI flag.")

def close(task, timeout=25):
    f = tracked(task)
    call(task, "close", timeout=timeout)
    f.unlink()
    return {"closed": task}

def cleanup(task):
    try:
        close(task, timeout=8)
    except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError):
        raise RuntimeError(f"Could not verify cleanup. Tracked task: {task}") from None

def start(url):
    check_url(url)
    task = reserve()
    try:
        call(task, "open", url)
    except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError) as original:
        try:
            cleanup(task)
        except RuntimeError as cleanup_error:
            raise RuntimeError(f"{original}; {cleanup_error}") from original
        raise
    return {"task": task}

def snapshot(task, diff=False):
    tracked(task)
    return json.loads(call(task, "snapshot", "-i", *(["--diff"] if diff else []), "--json"))

def read(task, selector="main"):
    check_selector(selector)
    tracked(task)
    return json.loads(call(task, "get", "text", selector, "--json"))

def list_tasks():
    return {"tasks": sorted(f.name for f in state_dir().glob("aw-*") if TASK.fullmatch(f.name))}

@contextmanager
def temporary_task():
    task = reserve()
    first_error = None
    try:
        yield task
    except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError) as original:
        first_error = original
        raise
    finally:
        try:
            cleanup(task)
        except RuntimeError as cleanup_error:
            if first_error:
                raise RuntimeError(f"{first_error}; {cleanup_error}") from first_error
            raise

def read_page(url, selector="main"):
    check_url(url)
    check_selector(selector)
    with temporary_task() as task:
        steps = [["open", url], ["get", "text", selector]]
        rows = json.loads(call(task, "batch", "--bail", "--json", *(json.dumps(step) for step in steps)))
        if (not isinstance(rows, list) or len(rows) != 2
            or any(not isinstance(row, dict) or row.get("success") is not True
                   or row.get("command") != step for row, step in zip(rows, steps))
            or not isinstance(rows[-1].get("result"), dict)):
            raise RuntimeError("Unexpected Ardia batch result. Check the Command Line plugin version.")
        return {"success": True, "data": rows[-1]["result"], "error": None}
