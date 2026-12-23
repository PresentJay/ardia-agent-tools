"""Replay verified, repeatable action sequences using the saved-check store primitives."""
import hashlib
import json
import subprocess
from urllib.parse import urlsplit

import ardia_actions as actions
import ardia_checks as checks
import ardia_tasks as tasks

MAX_STEPS = 12
OBSERVE = """const expected = %s, selector = %s;
if (expected && location.href !== expected) return null;
const matches = document.querySelectorAll(selector);
const node = matches[0];
if (matches.length !== 1 || !node.getClientRects().length
    || getComputedStyle(node).visibility !== 'visible'
    || node.closest('form,input,select,textarea,[contenteditable]')
    || node.querySelector('form,input,select,textarea,[contenteditable]')) return null;
return {url: location.href, text: (node.innerText || '').slice(0, %d)};
"""


def path(name):
    file = checks.path(name)
    return file.parent / "recipes" / file.name


def _observe(task, selector, expected=None):
    script = OBSERVE % (json.dumps(expected), json.dumps(selector), tasks.MAX_TEXT + 1)
    (row,) = tasks.batch(task, [["eval", actions._wrap(script), "--isolated"]])
    value = row.get("result") or {}
    text = value.get("text", "").strip()
    if not text or len(value["text"]) > tasks.MAX_TEXT or actions.sensitive_kind(text):
        raise ValueError("The observation needs one visible, non-sensitive text element at the expected URL.")
    return tasks.stable_url(value["url"]), hashlib.sha256(text.encode()).hexdigest()


def _load(file):
    return json.loads(file.read_text(encoding="utf-8"))


def save(name, task, selector):
    selector = tasks._short(selector, 512, "observation CSS selector")
    tasks.check_selector(selector)
    tasks.agent_owned(task)
    with checks.file_lock(path(name)) as file, checks.file_lock(tasks.task_file(task)):
        state = tasks.state(task)
        if not state.get("record_url") or state.get("dry_run"):
            raise ValueError("Start a recording task and complete the flow before saving it.")
        rows = actions.actions_log(task, recording=True)["actions"]
        if not 1 <= len(rows) <= MAX_STEPS or any(row["result"] != "done" or not row.get("replay") for row in rows):
            raise ValueError("Record 1–12 successful, repeatable clicks or untargeted scrolls. Start a fresh recording if a step failed.")
        url, baseline = _observe(task, selector)
        if not actions.host_allowed(urlsplit(url).hostname, state["allow"]):
            raise ValueError("The observation is outside the task's allowlist.")
        strict = actions.strict_mode(state) or any(row.get("strict") for row in rows)
        definition = {"start": state["record_url"], "allow": state["allow"], "strict": strict,
                      "observe": {"url": url, "selector": selector}, "steps": [row["replay"] for row in rows]}
        if file.exists():
            if _load(file)["definition"] != definition:
                raise ValueError("That recipe name already has a different flow. Choose a new name.")
            return {"name": name, "status": "already_saved"}
        checks.write(file, {"definition": definition, "baseline": baseline})
    return {"name": name, "status": "saved"}


def list_recipes():
    return {"recipes": sorted(p.stem for p in path("list").parent.glob("*.json") if checks.CHECK.fullmatch(p.stem))}


def run(name, *, hook=False):
    with checks.file_lock(path(name)) as file:
        if not file.is_file():
            raise ValueError("Unknown recipe. List recipes or record and save a flow.")
        record = _load(file)
        state = record.get("state")
        if state in ("running", "blocked"):
            return {"name": name, "status": "paused", "reason": "A prior run may have acted. Inspect it and record a new recipe before repeating."}
        if hook and state == "stopped":
            return {"name": name, "status": "paused"}
        definition = record["definition"]
        start = definition["start"]
        extra_hosts = [host for host in definition["allow"] if host != urlsplit(start).hostname]
        repairs = []
        record["state"] = "running"
        checks.write(file, record)
        try:
            task = tasks.start(start, extra_hosts, strict=definition["strict"])["task"]
        except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            record["state"] = "stopped"
            checks.write(file, record)
            return {"name": name, "status": "stopped", "reason": str(exc)[:300]}
        try:
            for index, step in enumerate(definition["steps"], start=1):
                result = actions.act(task, step["action"], step["selector"], step.get("value"), replay=step)
                if not result["ok"]:
                    state = "blocked" if result["result"] == "unknown" else "stopped"
                    reason = result.get("reason") or result.get("approval") or result["result"]
                    answer = {"name": name, "status": state, "step": index, "reason": reason}
                    break
                if result.get("repaired_selector"):
                    repairs.append({"step": index, "before": step["selector"], "after": result["repaired_selector"],
                                    "role": step["identity"][0], "text": step["identity"][1]})
            else:
                try:
                    _, observed = _observe(task, definition["observe"]["selector"], definition["observe"]["url"])
                except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired):
                    state = "stopped"
                    answer = {"name": name, "status": state, "reason": "Could not verify the recipe observation."}
                else:
                    state = None
                    changed = observed != record["baseline"]
                    for repair in repairs:
                        definition["steps"][repair["step"] - 1]["selector"] = repair["after"]
                    record.update(definition=definition, baseline=observed)
                    status = "changed" if changed else "unchanged"
                    if repairs and not changed:
                        status = "repaired" if hook else "changed"
                    answer = {"name": name, "status": status,
                              "observation_changed": changed, "repairs": repairs}
        finally:
            tasks.cleanup(task)
        record["state"] = state
        checks.write(file, record)
        if state and repairs:
            answer.update(repairs=repairs, repairs_saved=False)
        return answer
