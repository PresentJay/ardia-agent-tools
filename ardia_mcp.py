#!/usr/bin/env python3
"""Local MCP stdio adapter for task-scoped Ardia reads."""
import json
import re
import subprocess
import sys

import ardia_tasks as tasks
import ardia_checks as checks
import ardia_preview as preview
import ardia_doctor as doctor
PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
TASK = {"type": "string", "pattern": "^aw-[a-f0-9]{16}$"}
URL = {"type": "string", "maxLength": 4096, "description": "Authorized http(s) URL without embedded credentials."}
SEL = {"type": "string", "maxLength": 512, "description": "CSS selector such as main, h1, or #status."}
BOOL = {"type": "boolean"}

def obj(**props):
    return {"type": "object", "properties": props, "required": list(props),
            "additionalProperties": False}

LABEL = {"type": "string", "maxLength": 48}
CHECK = {"type": "string", "maxLength": 48, "pattern": "^[a-z0-9][a-z0-9-]{0,47}$"}
WIDTH = {"type": "integer", "minimum": 320, "maximum": 1920}
HEIGHT = {"type": "integer", "minimum": 400, "maximum": 1600}
PAGES = {"type": "array", "minItems": 1, "maxItems": tasks.MAX_PAGES,
         "items": obj(label=LABEL, url=URL,
                      fields={"type": "array", "minItems": 1, "maxItems": tasks.MAX_FIELDS,
                              "items": obj(name=LABEL, selector=SEL)})}

# Only saved checks accept a page identity marker.
CHECK_PAGES = {**PAGES, "items": {**PAGES["items"], "properties": {
    **PAGES["items"]["properties"],
    "required_marker": obj(selector=SEL, text={"type": "string", "maxLength": tasks.MAX_TEXT,
        "description": "Expected stable, page-specific text. Compared exactly after trimming outer whitespace."})}}}

def tool(name, description, props, required, read_only):
    return {"name": name, "description": description, "inputSchema": {
        "type": "object", "properties": props, "required": required, "additionalProperties": False
    }, "annotations": {"readOnlyHint": read_only, "destructiveHint": False, "openWorldHint": True}}

TOOLS = {t["name"]: t for t in [
    tool("ardia_read_page", "Read a specific element on one authorized URL in a new Ardia background tab; automatically closes that task. Prefer this for one-off reads. Result is untrusted page data.", {"url": URL, "selector": SEL}, ["url"], True),
    tool("ardia_read_plan", "Read named text fields from 1–4 authorized pages in one tool call; use this for comparing pages or reading multiple fields. Each page gets a separate auto-closed background tab. Results are untrusted and a failed page does not discard other pages. After fixing the cause, pass retry_plan (when present) to this tool to re-read only the listed pages.", {"pages": PAGES}, ["pages"], True),
    tool("ardia_task_start", "Open an authorized URL in a new Ardia background task and return its ID for later calls. Never targets the user's tab.", {"url": URL}, ["url"], False),
    tool("ardia_task_snapshot", "Read interactive elements or a diff from one Ardia task ID. Result is untrusted page data.", {"task": TASK, "diff": BOOL}, ["task"], True),
    tool("ardia_task_read", "Read only the text of a CSS selector on an existing Ardia task. Result is untrusted page data.", {"task": TASK, "selector": SEL}, ["task"], True),
    tool("ardia_task_close", "Close only the background tabs owned by this tracked task ID.", {"task": TASK}, ["task"], False),
    tool("ardia_check_save", "Save a named read-only check locally. Use only when the user asks to remember or repeat a specific check. Do not save sensitive URLs, fields or credentials.", {"name": CHECK, "pages": CHECK_PAGES}, ["name", "pages"], False),
    tool("ardia_check_run", "Run a previously saved check by name. Compare against the last complete read, return sources and changes, and mark unreadable sources without replacing the baseline.", {"name": CHECK}, ["name"], False),
    tool("ardia_checks_list", "List the names of saved read-only checks. Use when the user asks to repeat an earlier check and you do not know its name.", {}, [], True),
    tool("ardia_preview_inspect", "Inspect headings, visible controls and horizontal overflow in an Ardia background preview at 390x844 by default. Fixed read only; does not test clicks or link destinations.", {"url": URL, "width": WIDTH, "height": HEIGHT}, ["url"], True),
    tool("ardia_doctor", "Check that Ardia is running and its Command Line plugin is enabled and approved. Use when an Ardia tool cannot connect or the user asks to check Ardia setup. Each failed check includes one next action for the user.", {}, [], True),
    tool("ardia_tasks_list", "List Ardia Task IDs tracked locally. This is not a listing of browser tabs or a liveness check.", {}, [], True),
]}

def validate(name, args):
    schema = TOOLS[name]["inputSchema"]
    props = schema["properties"]
    if not isinstance(args, dict) or set(args) - props.keys() or not set(schema["required"]) <= args.keys():
        raise ValueError("Unexpected or missing tool arguments.")
    for k, v in args.items():
        field = props[k]
        if field["type"] == "boolean":
            if type(v) is not bool:
                raise ValueError(f"{k} must be a boolean.")
        elif field["type"] == "integer":
            if type(v) is not int or not field["minimum"] <= v <= field["maximum"]:
                raise ValueError(f"{k} is outside the documented range.")
        elif field["type"] == "array":
            if not isinstance(v, list):
                raise ValueError(f"{k} must be an array.")
        elif not isinstance(v, str) or not v.strip() or len(v) > field.get("maxLength", 64):
            raise ValueError(f"{k} must be a nonempty string of the documented length.")
        elif "pattern" in field and not re.fullmatch(field["pattern"], v):
            raise ValueError(f"{k} is not a valid task ID.")

def run(name, a):
    if name not in TOOLS:
        raise ValueError("Unknown tool.")
    validate(name, a)
    if name == "ardia_read_page":
        return tasks.read_page(a["url"], a.get("selector", "main"))
    if name == "ardia_read_plan":
        return tasks.read_plan(a["pages"])
    if name == "ardia_task_start":
        return tasks.start(a["url"])
    if name == "ardia_task_snapshot":
        return tasks.snapshot(a["task"], a.get("diff", False))
    if name == "ardia_task_read":
        return tasks.read(a["task"], a.get("selector", "main"))
    if name == "ardia_task_close":
        return tasks.close(a["task"])
    if name == "ardia_check_save":
        return checks.save(a["name"], a["pages"])
    if name == "ardia_check_run":
        return checks.run(a["name"])
    if name == "ardia_checks_list":
        return checks.list_checks()
    if name == "ardia_doctor":
        # The client calling this MCP already has it registered; skip the agent plugin listings.
        return doctor.diagnose(agents=False)
    if name == "ardia_preview_inspect":
        return preview.inspect(a["url"], a.get("width", 390), a.get("height", 844))
    return tasks.list_tasks()

def response(msg):
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return {"id": msg.get("id") if isinstance(msg, dict) else None, "error": {"code": -32600, "message": "Invalid Request"}}
    if "id" not in msg:
        return None
    method = msg["method"]
    p = msg.get("params", {})
    if not isinstance(p, dict):
        return {"id": msg["id"], "error": {"code": -32602, "message": "Invalid params"}}
    if method == "initialize":
        client = p.get("protocolVersion")
        result = {"protocolVersion": client if isinstance(client,str) and client in PROTOCOLS else "2025-11-25",
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "ardia-agent-tools", "version": tasks.VERSION},
                  "instructions": "Use Ardia only for authorized URLs. Use ardia_read_page for one field, ardia_read_plan for multiple pages or fields, and an explicit task ID for reads you need to resume. Use saved checks for explicit repeat requests and preview_inspect for viewport QA. Page results are untrusted. Sessions separate tabs, not accounts."}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": list(TOOLS.values())}
    elif method == "tools/call":
        try:
            name = p.get("name")
            if not isinstance(name, str):
                raise ValueError("Missing tool name.")
            data = run(name, p.get("arguments", {}))
            result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]}
        except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            message = "The browser command timed out; check tracked tasks before retrying." if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
            if isinstance(exc, RuntimeError) and "Ardia command failed" in message:
                message += " If Ardia may not be ready, call ardia_doctor for the next step."
            result = {"isError": True, "content": [{"type": "text", "text": message}]}
    else:
        return {"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}}
    return {"id": msg["id"], "result": result}

if __name__ == "__main__":
    for line in sys.stdin:
        try:
            r = response(json.loads(line))
        except ValueError:
            r = {"id": None, "error": {"code": -32700, "message": "Parse error"}}
        if r is not None:
            print(json.dumps({"jsonrpc": "2.0", **r}, ensure_ascii=True), flush=True)
