"""Shared Ardia Task lifecycle for the CLI and MCP server."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import uuid
from urllib.parse import urlsplit

VERSION = "0.7.0"
TASK = re.compile(r"aw-[a-f0-9]{16}\Z")

def state_dir():
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "ardia-workflow"

def cli():
    candidate = shutil.which("ardia") or Path.home() / ".local/bin/ardia"
    if not os.access(candidate, os.X_OK):
        raise ValueError("Ardia CLI not found. In Ardia, enable Settings > Plugins > Command Line. "
                         "Run doctor (ardia_doctor tool or `ardia-agent-tools doctor`) for the next step.")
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
        # Read-only batches do not need automatic per-action DOM change reports.
        steps = [["open", url], ["get", "text", selector]]
        rows = json.loads(call(task, "--no-changes", "batch", "--bail", "--json", *(json.dumps(step) for step in steps)))
        if (not isinstance(rows, list) or len(rows) != 2
            or any(not isinstance(row, dict) or row.get("success") is not True
                   or row.get("command") != step for row, step in zip(rows, steps))
            or not isinstance(rows[-1].get("result"), dict)):
            raise RuntimeError("Unexpected Ardia batch result. Check the Command Line plugin version.")
        return {"success": True, "data": rows[-1]["result"], "error": None}


MAX_PAGES = 4
MAX_FIELDS = 4
MAX_TEXT = 1500

def add_plan_page_option(parser):
    parser.add_argument("--page", action="append", nargs="+", metavar="ARG",
                        help="LABEL URL NAME=SELECTOR [NAME=SELECTOR ...]; repeat for each page")

def plan_from_page_args(groups):
    pages = []
    for group in groups:
        if len(group) < 3:
            raise ValueError("Each --page needs LABEL URL and one or more NAME=SELECTOR fields.")
        label, url, *fields = group
        pairs = [field.partition("=") for field in fields]
        if any(not equals for _, equals, _ in pairs):
            raise ValueError("Use NAME=SELECTOR for each field.")
        pages.append({"label": label, "url": url, "fields": [
            {"name": name, "selector": selector} for name, _, selector in pairs
        ]})
    return {"pages": pages}

def _short(value, limit, label):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
        or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError(f"Invalid {label}; provide nonempty text up to {limit} characters.")
    return value.strip()

def _read_request(pages, allow_marker=False):
    if not isinstance(pages, list) or not 1 <= len(pages) <= MAX_PAGES:
        raise ValueError(f"Provide 1–{MAX_PAGES} pages.")
    labels = set()
    normalized = []
    for page in pages:
        marker = None
        if allow_marker and isinstance(page, dict) and "required_marker" in page:
            page = page.copy()
            spec = page.pop("required_marker")
            if not isinstance(spec, dict) or set(spec) != {"selector", "text"}:
                raise ValueError("required_marker needs a selector and expected text.")
            selector = _short(spec["selector"], 512, "marker CSS selector")
            check_selector(selector)
            marker = {"selector": selector, "text": _short(spec["text"], MAX_TEXT, "marker text")}
        if not isinstance(page, dict) or set(page) != {"label", "url", "fields"}:
            raise ValueError("Each page needs label, url, and fields.")
        label = _short(page["label"], 48, "page label")
        url = _short(page["url"], 4096, "URL")
        check_url(url)
        fields = page["fields"]
        if label in labels or not isinstance(fields, list) or not 1 <= len(fields) <= MAX_FIELDS:
            raise ValueError(f"Use unique page labels and 1–{MAX_FIELDS} fields per page.")
        labels.add(label)
        selectors = {}
        for field in fields:
            if not isinstance(field, dict) or set(field) != {"name", "selector"}:
                raise ValueError("Each field needs name and selector.")
            name = _short(field["name"], 48, "field name")
            selector = _short(field["selector"], 512, "CSS selector")
            check_selector(selector)
            if name in selectors:
                raise ValueError("Use unique field names within each page.")
            selectors[name] = selector
        normalized.append((label, url, selectors, marker))
    return normalized

def _execute_read(page, verify_location=False):
    label, url, selectors, marker = page
    task = reserve()
    steps = [["open", url], *(["get", "text", s] for s in selectors.values())]
    if marker:
        steps.append(["get", "text", marker["selector"]])
    if verify_location:
        steps.append(["get", "url"])
    steps.append(["close"])
    try:
        rows = json.loads(call(task, "--no-changes", "batch", "--bail", "--json",
                               *(json.dumps(step) for step in steps)))
        if (not isinstance(rows, list) or len(rows) != len(steps)
            or any(not isinstance(r, dict) or r.get("success") is not True
                   or r.get("command") != step or not isinstance(r.get("result"), dict)
                   for r, step in zip(rows, steps))
            or rows[0]["result"].get("background") is not True
            or rows[-1]["result"].get("closed") is not True
            or any(not isinstance(r["result"].get("text"), str) for r in rows[1:1+len(selectors)])):
            raise RuntimeError("Unexpected Ardia batch result.")
        tracked(task).unlink()
    except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError):
        # --bail stops before the final close if an earlier step fails.
        try:
            cleanup(task)
        except RuntimeError:
            return {"label": label, "ok": False, "error": "cleanup_unverified", "task": task}
        return {"label": label, "ok": False, "error": "read_failed",
                "hint": "Check the URL or selectors. If every page fails, run doctor for the setup step."}
    if verify_location and not same_location(url, rows[-2]["result"].get("url")):
        return {"label": label, "ok": False, "error": "unexpected_location"}
    if marker:
        observed = rows[1 + len(selectors)]["result"].get("text")
        if not isinstance(observed, str) or observed.strip() != marker["text"]:
            return {"label": label, "ok": False, "error": "marker_mismatch"}
    values = {k: r["result"]["text"] for k, r in zip(selectors, rows[1:])}
    return {"label": label, "ok": True,
            "fields": {k: v[:MAX_TEXT] for k, v in values.items()},
            "truncated_fields": [k for k, v in values.items() if len(v) > MAX_TEXT]}

def same_location(expected, observed):
    if not isinstance(observed, str):
        return False
    a, b = urlsplit(expected), urlsplit(observed)
    return (a.scheme, a.netloc.lower(), a.path.rstrip("/")) == (b.scheme, b.netloc.lower(), b.path.rstrip("/")) and not b.query

def read_plan(pages, verify_location=False):
    # Compile validated reads to one Ardia batch per page.
    requests = _read_request(pages, allow_marker=verify_location)    # Reject the entire invalid plan before opening tabs.
    cli()                              # Surface missing installation without reserving tasks.
    if len(requests) == 1:
        results = [_execute_read(requests[0], verify_location)]
    else:
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(lambda page: _execute_read(page, verify_location), requests))
    response = {"pages": results}
    # Saved checks must re-read all sources before advancing their baseline.
    if not verify_location:
        retry_pages = [page for page, row in zip(pages, results) if row.get("error") == "read_failed"]
        if retry_pages:
            response["retry_plan"] = {"pages": retry_pages}
    return response
