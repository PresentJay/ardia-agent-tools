"""Shared Ardia Task lifecycle for the CLI and MCP server."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import uuid
from urllib.parse import urlsplit

VERSION = "0.10.0"
TASK = re.compile(r"aw-[a-f0-9]{16}\Z")

def state_dir():
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "ardia-workflow"

def cli():
    candidate = shutil.which("ardia") or Path.home() / ".local/bin/ardia"
    if not os.access(candidate, os.X_OK):
        raise ValueError("Ardia CLI not found. In Ardia, enable Settings > Plugins > Command Line. "
                         "Run doctor (ardia_doctor tool or `ardia-agent-tools doctor`) for the next step.")
    return str(candidate)

TIMEOUT = 25
GROUP_COLOR = "purple"

def grouped(one_shot=False):
    """Sidebar groups: on for tasks that stay open (start, preview); one-shot reads opt in with
    ARDIA_AGENT_TOOLS_GROUPS=1 because the extra sidebar call measured +140-180 ms median per read
    (PERFORMANCE.md). ARDIA_AGENT_TOOLS_GROUPS=0 turns them off everywhere."""
    value = os.environ.get("ARDIA_AGENT_TOOLS_GROUPS", "")
    return value != "0" and (value == "1" or not one_shot)

def _run(args, timeout):
    p = subprocess.run([cli(), *args], text=True, capture_output=True, timeout=timeout or TIMEOUT)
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

def call(task, *args, timeout=None):
    return _run(["browse", "--session", task, "--pin-tab", *args], timeout)

def ardia(*args, timeout=None):
    """Official sidebar commands (groups, tabs, windows); never the browse session."""
    return _run(args, timeout)

def batch(task, steps, timeout=None):
    rows = json.loads(call(task, "--no-changes", "batch", "--bail", "--json",
                           *(json.dumps(step) for step in steps), timeout=timeout))
    if (not isinstance(rows, list) or len(rows) != len(steps)
        or any(not isinstance(r, dict) or r.get("success") is not True
               or r.get("command") != step or not isinstance(r.get("result"), dict)
               for r, step in zip(rows, steps))):
        raise RuntimeError("Unexpected Ardia batch result. Check the Command Line plugin version.")
    return [r["result"] for r in rows]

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

def stable_url(value):
    check_url(value)
    url = urlsplit(value)
    if url.query or url.fragment:
        raise ValueError("Recipes need stable URLs without query strings or fragments.")
    return url.geturl()

# Text of these elements is script source or metadata, where pages keep tokens and keys (#13).
HIDDEN_SOURCE = re.compile(r"(?i)(^|[\s>+~,(])(script|style|noscript|template|head|meta|link)(?![\w-])")

def check_selector(selector):
    if not selector.strip() or selector.startswith("-"):
        raise ValueError("Pass a CSS selector, not a CLI flag.")
    if HIDDEN_SOURCE.search(selector):
        raise ValueError("Reading script, style or head elements is not allowed; they can hold tokens.")

def check_allow(allow, url):
    """Per-task domain allowlist: the start URL's host plus any hostnames given. Fixed at start."""
    hosts = {urlsplit(url).hostname.lower()}
    for host in allow or []:
        host = host.strip().lower().rstrip(".") if isinstance(host, str) else ""
        if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+|localhost", host):
            raise ValueError("Allow hostnames like example.com (subdomains included), not URLs or wildcards.")
        hosts.add(host)
    return sorted(hosts)

def state(task):
    text = tracked(task).read_text(encoding="utf-8")
    return json.loads(text) if text else {}

def save_state(task, data):
    tracked(task).write_text(json.dumps(data), encoding="utf-8")

def agent_owned(task):
    if state(task).get("holder") == "user":
        raise ValueError("The user has this task's tab. Wait until they hand it back "
                         "(handoff TASK --to agent / ardia_task_handoff to=agent).")

def group_name(task, url):
    return f"Agent · {urlsplit(url).hostname} · {task[3:7]}"

def open_task(task, url, then=(), one_shot=False, timeout=None):
    """Open url in the task's own background tab and record it. With groups on, the tab gets its
    own named, colored sidebar group; closing the tab removes the group. One-shot reads skip
    both unless groups are opted in, keeping v0.7's single batch."""
    if one_shot and not grouped(one_shot):
        rows = batch(task, [["open", url], *then], timeout)
        if rows[0].get("background") is not True:
            raise RuntimeError("Ardia did not open a background tab.")
        return rows[1:]
    opened, tabs = batch(task, [["open", url], ["tab", "list"]], timeout)
    if opened.get("background") is not True:
        raise RuntimeError("Ardia did not open a background tab.")
    tab = next((t.get("appTabId") for t in tabs.get("tabs", [])
                if isinstance(t, dict) and t.get("openedBy") == task and t.get("appTabId")), None)
    data = {"tab": tab} if tab else {}
    def group():
        try:
            reply = json.loads(ardia("groups", "create", tab, "--name", group_name(task, url),
                                     "--color", GROUP_COLOR, "--unpinned", "--json", timeout=timeout))
            data["group"] = reply["results"][0]["group"]
        except (RuntimeError, ValueError, KeyError, IndexError, TypeError, OSError, subprocess.TimeoutExpired):
            pass  # ponytail: a missing group is cosmetic; the read still runs and close still cleans the tab.
    rows = []
    if tab and grouped(one_shot):
        if then:
            # Overlap: the sidebar call runs beside the read. If the read closes first, Ardia refuses the
            # group for a gone tab, so nothing is left behind.
            side = threading.Thread(target=group)
            side.start()
            try:
                rows = batch(task, list(then), timeout)
            finally:
                side.join()
        else:
            group()
    elif then:
        rows = batch(task, list(then), timeout)
    if data and task_file(task).is_file():
        save_state(task, {**state(task), **data})
    return rows

def close(task, timeout=None):
    f = tracked(task)
    agent_owned(task)
    call(task, "close", timeout=timeout)
    f.unlink()
    return {"closed": task}

def cleanup(task):
    try:
        f = tracked(task)
        call(task, "close", timeout=8)
        f.unlink()
    except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError):
        raise RuntimeError(f"Could not verify cleanup. Tracked task: {task}") from None

def start(url, allow=None, dry_run=False, strict=False, record=False):
    check_url(url)
    hosts = check_allow(allow, url)
    recording = {"record_url": stable_url(url)} if record else {}
    task = reserve()
    save_state(task, {"allow": hosts, "dry_run": bool(dry_run), "strict": bool(strict), **recording})
    try:
        open_task(task, url)
    except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError) as original:
        try:
            cleanup(task)
        except RuntimeError as cleanup_error:
            raise RuntimeError(f"{original}; {cleanup_error}") from original
        raise
    return {"task": task, "allow": hosts, "dry_run": bool(dry_run), "strict": bool(strict)}

def snapshot(task, diff=False):
    agent_owned(task)
    return json.loads(call(task, "snapshot", "-i", *(["--diff"] if diff else []), "--json"))

def read(task, selector="main"):
    check_selector(selector)
    agent_owned(task)
    return json.loads(call(task, "get", "text", selector, "--json"))

def _shown_beside(tab):
    """The tab the window holding `tab` shows now."""
    for window in json.loads(ardia("windows", "--json")):
        if any(t.get("id") == tab for t in window.get("tabs", [])):
            return next((t["id"] for t in window["tabs"] if t.get("active")), None)
    raise ValueError("The task's tab is gone. Close the task and start a new one.")

def handoff(task, to):
    """Show the task's tab to the user, or give it back to the agent. Session, tab,
    page and refs stay as they are; only the shown tab and who may drive it change."""
    data = state(task)
    if to == "user":
        if data.get("record_url"):
            raise ValueError("Finish this recording before handing off. Start a normal task for a handoff.")
        if data.get("holder") != "user":
            if not data.get("tab"):
                raise ValueError("This task has no sidebar tab to show; start a new task.")
            before = _shown_beside(data["tab"])
            ardia("tabs", "activate", data["tab"], "--json")
            data.update(holder="user", return_to=before)
            save_state(task, data)
        return {"task": task, "holder": "user", "tab": data["tab"]}
    if to != "agent":
        raise ValueError("Hand off to user or agent.")
    restored = False
    if data.get("holder") == "user":
        back = data.pop("return_to", None)
        data.pop("holder")
        try:
            # Only undo our own switch: if the user moved elsewhere, leave them there.
            if back and back != data["tab"] and _shown_beside(data["tab"]) == data["tab"]:
                ardia("tabs", "activate", back, "--json")
                restored = True
        except (RuntimeError, ValueError):
            pass
        save_state(task, data)
    return {"task": task, "holder": "agent", "returned_user_to_previous_tab": restored}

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
        return {"success": True, "data": open_task(task, url, [["get", "text", selector]], one_shot=True)[0], "error": None}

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
    steps = [["get", "text", s] for s in selectors.values()]
    if marker:
        steps.append(["get", "text", marker["selector"]])
    if verify_location:
        steps.append(["get", "url"])
    steps.append(["close"])
    try:
        rows = open_task(task, url, steps, one_shot=True)
        if (rows[-1].get("closed") is not True
            or any(not isinstance(r.get("text"), str) for r in rows[:len(selectors)])):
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
    if verify_location and not same_location(url, rows[-2].get("url")):
        return {"label": label, "ok": False, "error": "unexpected_location"}
    if marker:
        observed = rows[len(selectors)].get("text")
        if not isinstance(observed, str) or observed.strip() != marker["text"]:
            return {"label": label, "ok": False, "error": "marker_mismatch"}
    values = {k: r["text"] for k, r in zip(selectors, rows)}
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
