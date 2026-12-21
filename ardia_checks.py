"""Explicitly saved, read-only checks. Store expected fields and the last full result."""
import fcntl
import json
import os
import re
import tempfile
from contextlib import contextmanager
from urllib.parse import urlsplit

import ardia_tasks as tasks

CHECK = re.compile(r"[a-z0-9][a-z0-9-]{0,47}\Z")


def directory():
    return tasks.state_dir() / "checks"


def path(name):
    if not isinstance(name, str) or not CHECK.fullmatch(name):
        raise ValueError("Check name must be 1–48 lowercase letters, digits or hyphens.")
    return directory() / (name + ".json")


@contextmanager
def file_lock(file):
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(file.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("A check, recipe or recording is already running.") from None
        yield file


def locked(name):
    return file_lock(path(name))


def write(file, data):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=file.parent, delete=False) as stream:
        temp = stream.name
        try:
            json.dump(data, stream, ensure_ascii=False)
            stream.flush()
            os.replace(temp, file)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)


def save(name, pages):
    normalized = tasks._read_request(pages, allow_marker=True)
    pages = []
    for label, url, fields, marker in normalized:
        page = {"label": label, "url": url,
                "fields": [{"name": name, "selector": selector} for name, selector in fields.items()]}
        if marker:
            page["required_marker"] = marker
        pages.append(page)
    for row in pages:
        url = urlsplit(row["url"])
        if url.query or url.fragment:
            raise ValueError("Saved checks need stable URLs without query strings or fragments.")
    with locked(name) as file:
        if file.exists():
            current = json.loads(file.read_text(encoding="utf-8"))
            if current["pages"] != pages:
                raise ValueError("That name already has different sources. Save under a new name.")
            return {"name": name, "status": "already_saved"}
        write(file, {"pages": pages, "baseline": None})
    return {"name": name, "status": "saved"}


def list_checks():
    return {"checks": sorted(p.stem for p in directory().glob("*.json") if CHECK.fullmatch(p.stem))}


def run(name):
    with locked(name) as file:
        if not file.is_file():
            raise ValueError("Unknown check. List saved checks, or save one with the user's permission.")
        record = json.loads(file.read_text(encoding="utf-8"))
        checks = record["pages"]
        result = tasks.read_plan(checks, verify_location=True)["pages"]
        sources, observed, unread = {}, {}, {}
        for page, row in zip(checks, result):
            label = page["label"]
            sources[label] = page["url"]
            if not row["ok"]:
                unread[label] = {k: row[k] for k in ("error", "task") if k in row}
                failure = unread[label]
                if row["error"] in ("read_failed", "marker_mismatch"):
                    if "required_marker" in page:
                        failure["required_marker"] = page["required_marker"]
                    if row["error"] == "read_failed":
                        failure["fields"] = page["fields"]
                        failure["hint"] = ("Inspect the saved marker first if present, then the field selectors. "
                                           "A read failure does not identify which step failed. "
                                           "If a selector changes, save the revised definition under a new name with permission. "
                                           "Run that new check to create its own first complete baseline. "
                                           "Keep the original name and baseline.")
                    else:
                        failure["hint"] = ("Verify the page identity against the saved marker. "
                                           "Rerun when the intended page is available.")
            elif row["truncated_fields"] or any(not v.strip() for v in row["fields"].values()):
                unread[label] = {"error": "empty_or_truncated"}
            else:
                observed[label] = row["fields"]
        previous = record["baseline"]
        changes = []
        if previous is not None:
            for label, fields in observed.items():
                for field, value in fields.items():
                    old = previous[label][field]
                    if old != value:
                        changes.append({"page": label, "field": field, "before": old, "after": value})
        if unread:
            status = "incomplete"
        else:
            status = "baseline_created" if previous is None else ("changed" if changes else "unchanged")
            if status != "unchanged":
                write(file, {"pages": checks, "baseline": observed})
        answer = {"name": name, "status": status, "sources": sources, "changes": changes, "unread": unread}
        if previous is None:
            answer["observed"] = observed
        return answer
