#!/usr/bin/env python3
"""Paired before/after checks using synthetic pages in isolated Ardia background tabs."""
import argparse
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import time

from benchmark import client, stats
from compare_cli import tab_count

ROOT = Path(__file__).resolve().parents[1]
# name: (number of pages, extra cards, delay in seconds, missing field, single-page tool)
CASES = {
    "single_light": (1, 0, 0, False, True),
    "single_dense": (1, 180, 0, False, True),
    "four_light": (4, 0, 0, False, False),
    "two_dense": (2, 180, 0, False, False),
    "two_dense_delayed": (2, 360, .15, False, False),
    "partial_missing": (3, 0, 0, True, False),
}


def value(case, trial, page, field):
    return f"{case} / revision {trial} / page {page} / {field}"


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        parts = self.path.split("/")
        if len(parts) != 4 or parts[1] not in CASES:
            self.send_error(404)
            return
        _, case, trial, page = parts
        page = int(page)
        _, cards, delay, missing, _ = CASES[case]
        time.sleep(delay)
        items = "".join(f'<article><h2>Record {i}</h2><a href="#item-{i}">Details</a>'
                        f'<p>Synthetic benchmark metadata for record {i}</p></article>' for i in range(cards))
        fields = "".join(f'<p id="{f}">{value(case, trial, page, f)}</p>'
                         for f in ("marker", "status") if not (missing and page == 1 and f == "status"))
        body = f'<!doctype html><html lang="en"><title>Ardia fixture</title><main>{items}{fields}</main></html>'.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def invoke(call, name, args):
    return json.loads(call("tools/call", {"name": name, "arguments": args})["content"][0]["text"])


def exact(call, root, case, trial):
    count, _, _, missing, single = CASES[case]
    pages = [{"label": f"p{i}", "url": f"{root}/{i}",
              "fields": [{"name": f, "selector": f"#{f}"} for f in ("marker", "status")]} for i in range(count)]
    if single:
        try:
            out = invoke(call, "ardia_read_page", {"url": pages[0]["url"], "selector": "#marker"})
        except RuntimeError:
            return False
        return out.get("success") is True and out.get("data", {}).get("text") == value(case, trial, 0, "marker")
    out = invoke(call, "ardia_read_plan", {"pages": pages})["pages"]
    expected = [
        ({"label": p["label"], "ok": False, "error": "read_failed"} if missing and i == 1
         else {"label": p["label"], "ok": True, "truncated_fields": [],
               "fields": {f: value(case, trial, i, f) for f in ("marker", "status")}})
        for i, p in enumerate(pages)
    ]
    return [{k: v for k, v in row.items() if k != "hint"} for row in out] == expected


def run(server, state, baseline, rounds):
    results = {}
    with ExitStack() as stack:
        clients = {name: stack.enter_context(client(path, state / name))
                   for name, path in (("before", baseline), ("after", ROOT))}
        for case in CASES:
            rows = {name: [] for name in clients}
            for trial in range(-1, rounds):
                root = f"http://127.0.0.1:{server.server_port}/{case}/{trial}"
                for name in (list(clients)[::(-1 if trial % 2 else 1)]):
                    call = clients[name]
                    start = time.perf_counter()
                    ok = exact(call, root, case, trial)
                    elapsed = (time.perf_counter() - start) * 1000
                    assert tab_count(root) == 0, (case, name, "fixture tab left open")
                    assert invoke(call, "ardia_tasks_list", {}) == {"tasks": []}, (case, name, "tracker not empty")
                    if trial >= 0:
                        rows[name].append((ok, elapsed))
            results[case] = {name: {"exact": sum(ok for ok, _ in samples), "rounds": rounds,
                                    "successful_ms": stats(good) if (good := [ms for ok, ms in samples if ok]) else None}
                             for name, samples in rows.items()}
            print(json.dumps({case: results[case]}), flush=True)
    return all(row["after"]["exact"] == rounds for row in results.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-dir", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=8, choices=range(2, 21), metavar="2..20")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ardia-dense-state-") as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            ok = run(server, Path(tmp), args.baseline_dir.resolve(), args.rounds)
        finally:
            server.shutdown()
            thread.join()
    raise SystemExit(0 if ok else 1)
