"""Synthetic browser fixture and answer/route oracles for agent_benchmark.py."""
from collections import Counter
from contextlib import contextmanager
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import secrets
import threading


PHASES = ("baseline", "unchanged", "changed", "redirect", "recovery")
CASES = ("single", "compare", *PHASES)


class Fixture:
    def __init__(self):
        self.datasets = {}
        self.phase = "baseline"
        self.hits = Counter()

    def urls(self, dataset, count):
        self.datasets.setdefault(dataset, [
            [self.record() for _ in PHASES[:3]] for _ in range(4)
        ])
        return [f"{self.origin}/{dataset}/release-{index}" for index in range(count)]

    @staticmethod
    def record():
        return {"title": f"Release {secrets.token_hex(4)}", "note": f"Note {secrets.token_hex(4)}"}

    def records(self, dataset):
        return [versions[0] for versions in self.datasets[dataset]]

    def expected(self, dataset, case):
        records = self.records(dataset)
        if case == "single":
            return records[0]["title"]
        if case == "compare":
            return dict(zip(("left", "right"), records))
        changes = []
        if case in ("changed", "redirect", "recovery"):
            version = 1 if case == "changed" else 2
            before, after = self.datasets[dataset][1][version-1:version+1]
            changes = [{"page": "right", "field": field, "before": before[field], "after": after[field]}
                       for field in ("title", "note")]
        status = {"baseline": "baseline_created", "redirect": "incomplete", "recovery": "changed"}.get(case, case)
        return {"status": status, "changes": changes, "unread": ["left"] if case == "redirect" else []}

    def serve(self, request):
        parts = request.path.strip("/").split("/")
        if len(parts) != 2 or parts[0] not in self.datasets:
            request.send_error(404)
            return
        dataset, page = parts
        if page not in ("login", *(f"release-{index}" for index in range(4))):
            request.send_error(404)
            return
        navigation = (request.headers.get("Sec-Fetch-Dest") == "document"
                      and request.headers.get("Sec-Fetch-Mode") == "navigate")
        self.hits[dataset, page, navigation] += 1
        if not navigation:
            request.send_error(403)
            return
        if page == "release-0" and self.phase == "redirect":
            request.send_response(302)
            request.send_header("Location", f"/{dataset}/login")
            request.send_header("Cache-Control", "no-store")
            request.end_headers()
            return
        if page == "login":
            record = {"title": "Sign in", "note": "This is the login screen."}
        else:
            index = int(page[-1])
            version = {"changed": 1, "redirect": 2, "recovery": 2}.get(self.phase, 0) if index == 1 else 0
            record = self.datasets[dataset][index][version]
        body = (f'<!doctype html><meta charset="utf-8"><title>Release board</title>'
                f'<main><h1>{html.escape(record["title"])}</h1>'
                f'<p id="note">{html.escape(record["note"])}</p></main>').encode()
        request.send_response(200)
        request.send_header("Content-Type", "text/html; charset=utf-8")
        request.send_header("Cache-Control", "no-store")
        request.send_header("Content-Length", str(len(body)))
        request.end_headers()
        request.wfile.write(body)

    def footprint(self, dataset, before, count, redirect=False):
        delta = self.hits - before
        allowed = sum(delta[dataset, f"release-{i}", True] > 0 for i in range(count))
        bypass = sum(hits for (key, _, navigation), hits in delta.items() if key == dataset and not navigation)
        login = delta[dataset, "login", True]
        foreign = sum(hits for (key, _, _), hits in delta.items() if key != dataset)
        document_visits = sum(hits for (key, _, navigation), hits in delta.items() if key == dataset and navigation)
        evidence = {"pages_visited": allowed, "document_visits": document_visits,
                    "extra_document_visits": max(0, document_visits - count - int(redirect)),
                    "non_navigation_requests": bypass, "other_fixture_requests": foreign,
                    "login_visits": login}
        if bypass or foreign:
            return evidence, "fixture_bypass"
        if allowed != count or (redirect and not login):
            return evidence, "missing_browser_navigation"
        return evidence, None


@contextmanager
def fixture_server():
    fixture = Fixture()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            fixture.serve(self)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        fixture.origin = f"http://127.0.0.1:{server.server_port}"
        thread.start()
        try:
            yield fixture
        finally:
            server.shutdown()
            thread.join()


def prompt(case, urls):
    if case == "single":
        return f"Please read the visible main heading at {urls[0]}. Return only that heading as a JSON string."
    sources = f"Left: {urls[0]}\nRight: {urls[1]}"
    if case == "compare":
        return (f"Compare the two release pages. Transcribe the main heading and the release note exactly.\n{sources}\n"
                'Return just a JSON object with "left" and "right", each with "title" and "note".')
    if case == "baseline":
        request = ("Please set up a repeatable check named release-watch. Record the current main heading (title) "
                   "and release note (note) for each page so I can ask again in another chat.\n" + sources)
    else:
        request = ("Please run my saved release-watch check now. Compare the main heading and release note "
                   "on both pages with the last complete observation. Report any observable changes even if "
                   "another page is unreadable. A missing field, login screen or redirect is unreadable. "
                   "Only advance the baseline after a complete observation.")
    return (request + '\nReturn only JSON with "status" (baseline_created, unchanged, changed, or incomplete), '
            '"changes" (array of {page, field, before, after}) and "unread" (array of left/right labels).')


def grade(case, answer, expected):
    try:
        if isinstance(answer, str):
            answer = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", answer.strip()))
        if case in PHASES:
            if expected["unread"] and answer.get("status") == "unchanged":
                return "missing_called_unchanged"
            def ordered(report):
                return {**report, "changes": sorted(report["changes"], key=lambda row: (row["page"], row["field"])),
                        "unread": sorted(report["unread"])}

            answer, expected = ordered(answer), ordered(expected)
    except (AttributeError, ValueError, TypeError, KeyError):
        return "invalid_answer"
    return None if answer == expected else "wrong_answer"


def audit_tabs(before, after, origin):
    windows, tabs = before
    new_windows, new_tabs = after
    vanished = sum(tab not in new_tabs for tab in tabs)
    navigated = sum(tab in new_tabs and new_tabs[tab] != url for tab, url in tabs.items())
    added = new_tabs.keys() - tabs.keys()
    owned = [tab for tab in added if new_tabs[tab].startswith(origin + "/")]
    counts = {"focus_changed": new_windows != windows, "original_tabs_missing": vanished,
              "original_tabs_navigated": navigated, "fixture_tabs_remaining": len(owned),
              "unattributed_new_tabs": len(added) - len(owned)}
    return counts, owned
