#!/usr/bin/env python3
"""Reproducible workflow checks in real Ardia. Prints synthetic data or public verdicts only."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import statistics
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from benchmark import client

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = ["Heading Alpha", "Heading Beta", "Heading Gamma"]


def tabs():
    obj = json.loads(subprocess.check_output(["ardia", "tabs", "--json"]))
    flat = json.loads(subprocess.check_output(["ardia", "tabs", "--json", "--flat"]))
    if isinstance(flat, dict):
        flat = flat["tabs"]
    return {w["id"]: (w.get("focused"), w.get("activeTab")) for w in obj["windows"]}, {
        t["id"]: t.get("url", "") for t in flat
    }


def call(relay, tool, **args):
    t = time.monotonic()
    result = relay("tools/call", {"name": tool, "arguments": args})
    elapsed = round((time.monotonic()-t)*1000, 1)
    if result.get("isError"):
        raise AssertionError((tool, result))
    return json.loads(result["content"][0]["text"]), elapsed


def page(label, url, **fields):
    return {"label": label, "url": url, "fields": [{"name": k, "selector": v} for k, v in fields.items()]}


def run(repeats, public):
    state = {"phase": 0}
    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path == "/left" and state["phase"] == 3:
                self.send_response(302)
                self.send_header("Location", "/login")
                self.end_headers()
                return
            left = self.path in {"/left", "/login"}
            heading = ("Left" if left else VERSIONS[min(state["phase"], 2)])
            # Login reproduces identical selectors. URL verification must reject its text.
            inline_login = self.path == "/left" and state["phase"] == 4
            if self.path == "/login" or inline_login:
                heading = "Sign in"
            marker = "" if inline_login or self.path == "/login" else '<p id="release-marker">Release record</p>'
            nav = '<button aria-label="Menu">☰</button><a href="/guide">Guide</a>'
            w = 480 if self.path == "/wide" else 180
            body = f'<!doctype html><meta name="viewport" content="width=device-width"><title>Preview</title><style>main{{width:{w}px}}</style><main><h1>{heading}</h1>{nav}{marker}<p id="status">Ready</p></main>'
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())

    rows = {}
    with ExitStack() as stack:
        temp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        http = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Fixture))
        threading.Thread(target=http.serve_forever, daemon=True).start()
        stack.callback(http.shutdown)
        origin = f"http://127.0.0.1:{http.server_port}"
        before, old_tabs = tabs()

        def check(tool, **args):
            # Fresh MCP process for every call. Local check state must survive.
            with client(ROOT, temp) as relay:
                result, elapsed = call(relay, tool, **args)
            rows.setdefault(tool, []).append(elapsed)
            return result

        for rep in range(repeats):
            state["phase"] = 0
            plan = [page("left", origin+"/left", heading="h1", status="#status"),
                    page("right", origin+"/right", heading="h1", status="#status")]
            result = check("ardia_read_plan", pages=plan)
            assert [p["fields"]["heading"] for p in result["pages"]] == ["Left", VERSIONS[0]], result
            name = f"release-{rep}"
            assert check("ardia_check_save", name=name, pages=plan)["status"] == "saved"
            assert name in check("ardia_checks_list")["checks"]
            assert check("ardia_check_run", name=name)["status"] == "baseline_created"
            assert check("ardia_check_run", name=name)["status"] == "unchanged"
            state["phase"] = 1
            changed = check("ardia_check_run", name=name)
            assert changed["changes"] == [{"page":"right","field":"heading","before":VERSIONS[0],"after":VERSIONS[1]}], changed
            state["phase"] = 3
            gap = check("ardia_check_run", name=name)
            assert gap["status"] == "incomplete" and gap["unread"]["left"]["error"] == "unexpected_location", gap
            assert gap["changes"][0]["before"] == VERSIONS[1] and gap["changes"][0]["after"] == VERSIONS[2], gap
            state["phase"] = 2
            recovery = check("ardia_check_run", name=name)
            assert recovery["status"] == "changed" and recovery["changes"] == gap["changes"], recovery
            guarded = [{**plan[0], "required_marker": {"selector": "#release-marker", "text": "Release record"}}]
            guard_name = f"guard-{rep}"
            assert check("ardia_check_save", name=guard_name, pages=guarded)["status"] == "saved"
            assert check("ardia_check_run", name=guard_name)["status"] == "baseline_created"
            state["phase"] = 4  # Login view at the original URL, with the same h1 and #status.
            inline = check("ardia_check_run", name=guard_name)
            assert inline["status"] == "incomplete" and "left" in inline["unread"], inline
            left_marker = page("left", origin+"/left", marker="#release-marker")
            partial = check("ardia_read_plan", pages=[plan[1], left_marker])
            assert partial["pages"][0]["ok"] and partial["retry_plan"] == {"pages": [left_marker]}, partial
            state["phase"] = 2
            retried = check("ardia_read_plan", **partial["retry_plan"])
            assert len(retried["pages"]) == 1 and retried["pages"][0]["fields"] == {"marker": "Release record"}, retried
            assert check("ardia_check_run", name=guard_name)["status"] == "unchanged"
            for path, width, overflow in (("/right", 390, False), ("/wide", 390, True), ("/wide", 1280, False)):
                qa = check("ardia_preview_inspect", url=origin+path, width=width)
                assert qa["width"] == width and qa["horizontal_overflow"] == overflow and qa["headings"] == [VERSIONS[2]], qa
                assert [c["label"] for c in qa["controls"]] == ["Menu", "Guide"], qa
        if public:
            results = check("ardia_read_plan", pages=[
                page("GitHub release", "https://github.com/PresentJay/dbt-plan/releases/tag/v0.18.6",
                     title="main h1", guidance=".markdown-body h2#upgrade + div, .markdown-body h2#upgrade + p, .markdown-body"),
                page("PyPI wheel", "https://pypi.org/project/dbt-plan/0.18.6/", title="h1", wheel='a[href$="dbt_plan-0.18.6-py3-none-any.whl"]'),
                page("Action v1", "https://raw.githubusercontent.com/PresentJay/dbt-plan/v1/action.yml", manifest="pre"),
            ])["pages"]
            evidence = {r["label"]: r.get("fields", {}) for r in results}
            assert "0.18.6" in evidence["GitHub release"].get("title",""), evidence
            assert "dbt_plan-0.18.6-py3-none-any.whl" in evidence["PyPI wheel"].get("wheel",""), evidence
            assert "name: dbt-plan" in evidence["Action v1"].get("manifest",""), evidence
        assert check("ardia_tasks_list") == {"tasks": []}
        after, new_tabs = tabs()
        assert after == before, "Ardia selected/focused window or tab changed"
        assert old_tabs.keys() <= new_tabs.keys(), "A pre-existing tab disappeared"
        assert not any(u.startswith(origin) for k,u in new_tabs.items() if k not in old_tabs), "Fixture tabs remain"
        print(json.dumps({"fixture_rounds": repeats, "public_sources": 3 if public else 0,
             "original_tabs_preserved": True, "ardia_focus_unchanged": True, "tracked_tabs_remaining": 0,
             "calls": {tool: {"n":len(ms),"median_ms":round(statistics.median(ms),1)}
                       for tool,ms in rows.items()}}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--public", action="store_true")
    args = parser.parse_args()
    run(args.repeats, args.public)
