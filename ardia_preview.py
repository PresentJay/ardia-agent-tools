"""A fixed, read-only preview inspection in a task-owned hidden tab."""
import json

import ardia_tasks as tasks

# Fixed expression, not model- or page-supplied code. Never click, submit or fetch links.
MEASURE = """JSON.stringify({
  width: document.documentElement.clientWidth,
  height: document.documentElement.clientHeight,
  scroll_width: document.documentElement.scrollWidth,
  has_viewport_meta: !!document.querySelector('meta[name="viewport"]'),
  title: document.title.slice(0, 200),
  location: location.origin + location.pathname,
  headings: Array.from(document.querySelectorAll('h1,h2')).slice(0, 8).map(e=>e.innerText.trim().slice(0,150)),
  controls: Array.from(document.querySelectorAll('a[href],button,[role="button"]'))
    .filter(e=>e.getClientRects().length && getComputedStyle(e).visibility==='visible')
    .slice(0,30).map(e=>({
      label:(e.getAttribute('aria-label')||e.innerText||'').trim().slice(0,100),
      path:e.tagName==='A' && /^https?:$/.test(e.protocol) ? (e.origin+e.pathname).slice(0,300) : null
    }))
})"""


def inspect(url, width=390, height=844):
    tasks.check_url(url)
    if type(width) is not int or type(height) is not int or not (320 <= width <= 1920 and 400 <= height <= 1600):
        raise ValueError("Use a viewport between 320×400 and 1920×1600.")
    with tasks.temporary_task() as task:
        tasks.call(task, "open", url)
        tasks.call(task, "set", "viewport", str(width), str(height))
        tasks.call(task, "wait", "body")
        raw = json.loads(tasks.call(task, "eval", MEASURE, "--isolated", "--json"))
        value = raw["data"].get("result", raw["data"]) if isinstance(raw.get("data"), dict) else raw.get("data")
        if isinstance(value, str):
            value = json.loads(value)
        if not isinstance(value, dict) or not {"width", "height", "scroll_width", "headings", "controls"} <= value.keys():
            raise ValueError("Ardia did not return a preview result.")
        return {"requested_viewport": {"width": width, "height": height}, **value,
                "horizontal_overflow": value["scroll_width"] > value["width"],
                "boundary": "Visible DOM at a resized tab viewport; no links were followed or clicks tested."}
