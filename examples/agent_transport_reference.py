#!/usr/bin/env python3
"""Run scoped fixed-input references: ego lite and a persisted Agent Tools check."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import agent_transport_benchmark as bench
from benchmark_cases import fixture_server
from agent_transport_explore import LABELS, detail


def ego_fixed(executable, fixture, work):
    urls, _, expected, _, _, _ = detail(fixture, "ego", 4)
    before, foreground = fixture.hits.copy(), bench.front_app()
    name = "transport-fixture-" + bench.sha(str(work).encode())[:12]
    # Print only owned result fields and the newly created space ID for scoped teardown.
    script = f"""
const task = await taskSpace({json.dumps(name)});
console.log("OWNED_SPACE " + task.spaceId);
const urls = {json.dumps(urls)};
const labels = {json.dumps(LABELS)};
const values = {{}};
const page = task.page("p1");
for (const [i, url] of urls.entries()) {{
  await page.goto(url);
  await page.waitForSelector("#note");
  values[labels[i]] = await page.evaluate(() => ({{
    title: document.querySelector("h1").textContent,
    note: document.querySelector("#note").textContent
  }}));
}}
console.log("RESULT " + JSON.stringify(values));
"""
    started = time.monotonic()
    output = {}
    try:
        proc = subprocess.run([str(executable), "nodejs", "-e", script], capture_output=True,
                              text=True, timeout=24, cwd=work)
        transcript, code, timeout = proc.stdout + proc.stderr, proc.returncode, False
    except subprocess.TimeoutExpired as exc:
        transcript = ((exc.stdout or b"") + (exc.stderr or b"")).decode(errors="replace")
        code, timeout = None, True
    for line in transcript.splitlines():
        if line.startswith("OWNED_SPACE ") and line[12:].strip().isdigit():
            output["space"] = int(line[12:].strip())
        if line.startswith("RESULT "):
            try:
                output["data"] = json.loads(line[7:])
            except ValueError:
                pass
    visits, error = fixture.footprint("ego", before, 4)
    exact = output.get("data") == expected
    verified = time.monotonic()
    cleanup = False
    if "space" in output:
        close = f'const task = await taskSpace({output["space"]}); const result = await task.finish({{keep: []}}); console.log("FINISHED " + JSON.stringify(result ?? null));'
        try:
            finished = subprocess.run([str(executable), "nodejs", "-e", close], capture_output=True,
                                      text=True, timeout=10, cwd=work)
            cleanup = finished.returncode == 0 and any(line.startswith("FINISHED ")
                                                        for line in (finished.stdout + finished.stderr).splitlines())
        except subprocess.TimeoutExpired:
            pass
    after = bench.front_app()
    return {"version": bench.version([str(executable), "--version"], merge_stderr=True), "pages": 4,
            "verified_ms": bench.ms(started, verified), "full_with_cleanup_ms": bench.ms(started, time.monotonic()),
            "answer_exact": exact, "exit_code": code, "timed_out": timeout, "visit_error": error, "visits": visits,
            "owned_space_created": "space" in output, "scoped_finish_succeeded": cleanup,
            "foreground_app_changed": None if foreground is None or after is None else foreground != after,
            "control_owned_space_inventory": None}


def saved_checks(fixture, work):
    _, _, _, _, plan, _ = detail(fixture, "saved", 2)
    env = dict(os.environ, XDG_STATE_HOME=str(work / "check-state"))
    cmd = str(bench.PRODUCT_CLI)
    rows = []

    def invoke(phase, child_args, text, expected_visits):
        before = fixture.hits.copy()
        started = time.monotonic()
        proc = subprocess.run([cmd, *child_args], input=text, capture_output=True, text=True,
                              timeout=30, cwd=work, env=env)
        payload = json.loads(proc.stdout) if proc.returncode == 0 else {}
        visits, error = fixture.footprint("saved", before, expected_visits)
        ledger = list((Path(env["XDG_STATE_HOME"]) / "ardia-workflow").glob("aw-*"))
        rows.append({"phase": phase, "verified_ms": bench.ms(started, time.monotonic()),
                     "status": payload.get("status"), "changes": len(payload.get("changes", [])),
                     "exit_code": proc.returncode, "visit_error": error, "visits": visits,
                     "tracked_tasks": len(ledger)})
        if ledger:
            for task in ledger:
                subprocess.run([cmd, "close", task.name], capture_output=True, text=True,
                               timeout=10, cwd=work, env=env, check=True)
            raise RuntimeError("Saved check left a tracked browser task.")
        return payload

    saved = invoke("save", ["check-save", "transport-compare"], json.dumps(plan), 0)
    baseline = invoke("baseline", ["check-run", "transport-compare"], "", 2)
    unchanged = invoke("unchanged", ["check-run", "transport-compare"], "", 2)
    fixture.phase = "changed"
    changed = invoke("changed", ["check-run", "transport-compare"], "", 2)
    expected = fixture.expected("saved", "changed")["changes"]
    actual = changed.get("changes", [])
    return {"attempts": rows, "matched": (saved.get("status") == "saved" and
            baseline.get("status") == "baseline_created" and unchanged.get("status") == "unchanged" and
            changed.get("status") == "changed" and actual == expected and not any(r["visit_error"] for r in rows))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ego-cli", type=Path)
    args = parser.parse_args()
    result = {}
    with tempfile.TemporaryDirectory(prefix="ardia-reference-") as tmp, fixture_server() as fixture:
        root = Path(tmp)
        result["saved_checks"] = saved_checks(fixture, root)
        fixture.phase = "baseline"
        if args.ego_cli:
            if not (args.ego_cli.is_file() and os.access(args.ego_cli, os.X_OK)):
                parser.error("provide the existing ego-browser executable")
            result["ego_fixed"] = ego_fixed(args.ego_cli, fixture, root)
    result["ardia_cli"] = bench.version([shutil.which("ardia") or "ardia", "--version"])
    with args.output.open("x") as out:
        json.dump(result, out, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()
