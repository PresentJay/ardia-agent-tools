#!/usr/bin/env python3
"""Rotate three Ardia browser-tool approaches on four public GitHub release fixtures."""
import concurrent.futures as cf
from contextlib import suppress
import argparse, json, subprocess, sys, tempfile, time, uuid
from pathlib import Path
parser=argparse.ArgumentParser(description="Compare optimized native Ardia, v0.3.0 and v0.4.0 candidate on four public GitHub releases")
parser.add_argument("--candidate-dir",type=Path,required=True)
parser.add_argument("--baseline-dir",type=Path,required=True)
args=parser.parse_args()
root=args.candidate_dir.resolve()
baseline=args.baseline_dir.resolve()
sys.path.insert(0,str(root/"examples"))
from benchmark import client, stats
from compare_cli import raw, tab_count
data = [
 ("fastapi","fastapi/fastapi","0.115.0","0.115.0","Highlights"),
 ("pydantic","pydantic/pydantic","v2.10.0","v2.10.0 2024-11-20","What's Changed"),
 ("httpx","encode/httpx","0.28.1","Version 0.28.1","0.28.1 (6th December, 2024)"),
 ("requests","psf/requests","v2.32.3","v2.32.3","2.32.3 (2024-05-29)"),
]
sel = {"title":"main h1", "first_section":".markdown-body :is(h2, h3, h4)"}
def native(page):
    ident="ardia-live-"+uuid.uuid4().hex
    steps=[["open",page["url"]],*(["get","text",f["selector"]] for f in page["fields"]),["close"]]
    closed=False
    try:
        rows=json.loads(raw(ident,"--no-changes","batch","--bail","--json",*(json.dumps(s) for s in steps)))
        if len(rows)!=len(steps) or not all(r.get("success") for r in rows):return {}
        if not rows[0]["result"].get("background"): return {}
        closed=rows[-1]["result"].get("closed") is True
        if not closed:return {}
        return dict(zip(sel,[r["result"]["text"] for r in rows[1:-1]]))
    except (subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return {}
    finally:
        if not closed:
            with suppress(Exception): raw(ident,"close")
def tool(c,name,args):
    return json.loads(c("tools/call",{"name":name,"arguments":args})["content"][0]["text"])
rows=[]
with tempfile.TemporaryDirectory(prefix="ardia-live-state-") as tmp, client(root,Path(tmp)/"candidate") as c, client(baseline,Path(tmp)/"baseline") as b, cf.ThreadPoolExecutor(max_workers=2) as pool:
    arms=("native","released","candidate")
    for rep in range(-1,6):
        marker="ardia-proof-"+uuid.uuid4().hex
        pages=[{"label":name,"url":f"https://github.com/{repo}/releases/tag/{tag}#{marker}",
                "fields":[{"name":n,"selector":s} for n,s in sel.items()]} for name,repo,tag,*_ in data]
        gold=[dict(zip(sel,entry[3:])) for entry in data]
        order=arms[rep%3:]+arms[:rep%3]
        for arm in (order if rep < 3 else order[::-1]):
            t=time.monotonic()
            if arm=="native": out=list(pool.map(native,pages))
            else: out=[p.get("fields",{}) for p in tool(c if arm=="candidate" else b,"ardia_read_plan",{"pages":pages})["pages"]]
            ms=(time.monotonic()-t)*1000
            assert tab_count(marker)==0, "Ardia fixture tab left"
            assert tool(c,"ardia_tasks_list",{})==tool(b,"ardia_tasks_list",{})=={"tasks":[]}
            row={"arm":arm,"rep":rep,"ms":round(ms,1),"exact":out==gold,"matched":sum(a==b for a,b in zip(out,gold))}
            if not row["exact"]:
                row["mismatch"]=[(d[0],{k:str(v)[:110] for k,v in a.items()}) for a,b,d in zip(out,gold,data) if a!=b]
            print(json.dumps(row),flush=True)
            if rep>=0:rows.append(row)
print(json.dumps({a:{"exact":sum(r["exact"] for r in rows if r["arm"]==a),
                    "ms":stats([r["ms"] for r in rows if r["arm"]==a])} for a in arms}))
