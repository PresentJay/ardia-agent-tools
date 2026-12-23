"""Act on a task's own tab (click, type, select, scroll) behind the user's approval.

Safety boundary:
- Actions run only through `ardia browse --session TASK --pin-tab`, which never takes the user's tab,
  and are refused while the user holds the task's tab (handoff).
- Every action is checked against the task's domain allowlist, inside the same Ardia batch that acts.
- A consequential action (submit, pay, send, delete, account or permission change, or anything we
  cannot identify) runs only after the user clicks Allow in a native macOS dialog. The model has no
  argument, flag, environment variable or file that answers it; Deny, closing it, a timeout, or a
  machine without the dialog all mean no action.
- Every attempt is appended to a per-task log with masked values.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
from urllib.parse import quote, urlsplit

import ardia_checks as checks
import ardia_tasks as tasks

ACTIONS = ("click", "type", "select", "scroll")
REF = re.compile(r"@e\d{1,6}\Z")
APPROVAL_SECONDS = 120
MAX_VALUE = 2000

# ---------------------------------------------------------------- page description (isolated world)

# Both snippets run in Ardia's isolated world, so the page's own scripts cannot patch the DOM APIs they
# use. IDENTIFY names what a click at the point would reach; it never reads cookies, storage or the
# values of text fields.
IDENTIFY = r"""const atPoint = (P) => {
let e = document.elementFromPoint(P[0], P[1]);
if (!e) return null;
e = e.closest('a[href],button,input,select,textarea,summary,label,[role],[contenteditable],[onclick]') || e;
if (e.tagName === 'LABEL' && e.control) e = e.control;
return e;
};
const describe = e => {
if (!e) return null;
if (/^(I?FRAME|EMBED|OBJECT)$/.test(e.tagName)) return {frame: true};
const t = s => (s || '').replace(/\s+/g, ' ').trim().slice(0, 160);
const tag = e.tagName.toLowerCase(), type = (e.getAttribute('type') || '').toLowerCase();
const buttonish = tag === 'input' && /^(submit|button|reset|image)$/.test(type);
const label = e.getAttribute('aria-label') || (/^(input|select|textarea)$/.test(tag) ? '' : e.innerText)
  || (buttonish ? e.value : '') || e.getAttribute('title') || e.getAttribute('alt') || e.getAttribute('placeholder')
  || (e.labels && e.labels[0] ? e.labels[0].innerText : '');
const f = e.form || e.closest('form');
const el = {tag, type, role: e.getAttribute('role') || '', text: t(label), id: t(e.id), name: t(e.getAttribute('name')),
  autocomplete: t(e.getAttribute('autocomplete')), href: tag === 'a' ? e.href : '',
  editable: e.isContentEditable === true, formaction: e.getAttribute('formaction') ? e.formAction : '',
  formmethod: (e.getAttribute('formmethod') || '').toLowerCase()};
if (f) el.form = {method: (f.getAttribute('method') || 'get').toLowerCase(), action: f.action,
  fields: [...f.elements].slice(0, 40).map(x => [(x.type || '').toLowerCase(), t(x.name || x.id), t(x.autocomplete)])};
return {el, fp: JSON.stringify([tag, type, el.role, el.text, el.href, f ? f.action : ''])};
};
const identify = P => describe(atPoint(P));
const emptyViewport = () => innerWidth === 0 || innerHeight === 0;
"""

DESCRIBE = IDENTIFY + r"""const P = %s;
return Object.assign({url: location.href, emptyViewport: !!P && emptyViewport()}, P ? identify(P) : {});"""

# A thrown error makes Ardia's --bail batch stop before the action step.
GUARD = IDENTIFY + r"""const allow = %s, P = %s, fp = %s, h = location.hostname;
if (!/^https?:$/.test(location.protocol) || !allow.some(a => h === a || h.endsWith('.' + a)))
  throw new Error('ardia-guard: page left the allowlist');
if (P && (identify(P) || {}).fp !== fp) throw new Error('ardia-guard: target changed or moved');
%s
return 'ok';"""

# Exact visible text and role provide a fallback when a locator disappears. The DOM path is only
# a locator. The guard resolves identity and verifies the hit target again just before dispatch.
RECIPE_TARGET = r"""const identity = e => {
  if (!e || !e.getClientRects().length || getComputedStyle(e).visibility !== 'visible') return null;
  const el = (describe(e) || {}).el;
  if (!el || !el.text || el.text.length >= 160 || el.form || el.formaction || el.type === 'submit'
      || e.matches('input:not([type="button"]),select,textarea,[contenteditable],[download]')
      || (e.getAttribute('target') || document.querySelector('base[target]')?.target || '_self') !== '_self')
    return null;
  const role = el.role || ({a: 'link', button: 'button', summary: 'button'})[el.tag];
  if (!role) return null;
  if (el.href) {
    const href = new URL(el.href);
    if (!/^https?:$/.test(href.protocol) || href.username || href.password || /[?#]/.test(el.href)) return null;
  }
  return [role, el.text, el.tag, el.type, el.href];
};
const selectorOf = e => {
  if (/^[A-Za-z][\w-]{0,63}$/.test(e.id)
      && document.querySelectorAll('#' + e.id).length === 1) return '#' + e.id;
  const path = [];
  while (e !== document.documentElement) {
    const parent = e.parentElement;
    if (!parent) return null;
    path.unshift(':nth-child(' + ([...parent.children].indexOf(e) + 1) + ')');
    e = parent;
  }
  return ':root > ' + path.join(' > ');
};
const resolve = (step, recover) => {
  if (location.href !== step.url) throw new Error('ardia-guard: recipe page address changed');
  if (step.action === 'scroll') return {selector: null};
  const matches = document.querySelectorAll(step.selector);
  const same = e => JSON.stringify(identity(e)) === JSON.stringify(step.identity);
  if (matches.length === 1 && same(matches[0])) return {selector: step.selector, element: matches[0]};
  if (matches.length || !recover) throw new Error('ardia-guard: recipe selector is ambiguous or points elsewhere');
  const candidates = [...document.querySelectorAll('a[href],button,summary,input,[role]')].filter(e => {
    const key = identity(e);
    return key && key[0] === step.identity[0] && key[1] === step.identity[1];
  });
  if (candidates.length !== 1 || !same(candidates[0]))
    throw new Error('ardia-guard: recipe text and role did not identify one matching target');
  const selector = selectorOf(candidates[0]);
  if (!selector) throw new Error('ardia-guard: recipe target has no document locator');
  return {selector, element: candidates[0]};
};
"""


def _wrap(body):
    return "(() => {\n" + body + "\n})()"


# ---------------------------------------------------------------- detection

# English as words, Korean as substrings. Ambiguous confirmations (OK, Yes, Continue) count: a dialog's
# OK is often the consequential step.
WORDS = re.compile(r"(?i)\b(submit|send|post|publish|tweet|reply|comment|share|upload|pay|payment|purchase|buy|"
                   r"order|checkout|check out|subscribe|unsubscribe|donate|transfer|withdraw|book|reserve|confirm|"
                   r"ok|okay|yes|accept|agree|approve|continue|proceed|place|sign ?up|register|create|save|update|"
                   r"apply|delete|remove|destroy|erase|discard|archive|cancel|deactivate|close account|revoke|"
                   r"grant|invite|permission|permissions|role|admin|owner|merge|deploy|log ?out|sign ?out|reset|"
                   r"password|enable|disable|public|private|visibility)\b")
KOREAN = re.compile("제출|전송|보내|게시|등록|작성|올리기|공유|결제|구매|주문|구독|송금|이체|예약|확인|동의|승인|계속|"
                    "가입|저장|적용|삭제|제거|취소|해지|탈퇴|초대|권한|관리자|로그아웃|변경|업로드|신청")
URL_WORDS = re.compile(r"(?i)/(checkout|payment|pay|billing|purchase|order|cart|delete|remove|destroy|logout|"
                       r"signout|unsubscribe|admin|settings|account|security|permissions?|members?|transfer)\b")
SAFE_ROLES = {"tab", "treeitem", "option", "menuitemradio"}


def _words(*texts):
    found = []
    for text in texts:
        for m in WORDS.finditer(text or ""):
            found.append(m.group(0).lower())
        found += KOREAN.findall(text or "")
    return sorted(set(found))


def host_allowed(host, allow):
    host = (host or "").lower()
    return any(host == a or host.endswith("." + a) for a in allow)


def strict_mode(state):
    """Strict mode asks before every click. A task started strict stays strict (no tool or argument
    turns it off), and ARDIA_AGENT_TOOLS_STRICT=1 can only add strictness, never remove it."""
    return bool(state.get("strict")) or os.environ.get("ARDIA_AGENT_TOOLS_STRICT") == "1"


def classify(action, info, value=None, strict=False):
    """Return the reasons an action needs the user's approval; empty means it may run.
    Unknown or unidentifiable targets always need approval."""
    if action == "scroll":
        return []
    if strict and action == "click":
        return ["strict mode: every click asks", *classify(action, info, value)]
    el = info.get("el")
    if info.get("frame"):
        return ["target is inside a frame and cannot be identified"]
    if not el:
        return ["could not identify the target"]
    reasons = []
    form = el.get("form") or {}
    if action == "type":
        # Typing is not consequential by itself (a text box labelled "Password" is fine); Enter can submit.
        return ["text contains Enter, which can submit"] if value and ("\n" in value or "\r" in value) else []
    keywords = _words(el.get("text"), el.get("id"), el.get("name"))
    if action == "click":   # where a click goes matters; a select or text box does not submit its form
        keywords = sorted(set(keywords) | set(_words(urlsplit(el.get("href") or "").path,
                                                      urlsplit(el.get("formaction") or form.get("action") or "").path)))
    if keywords:
        reasons.append("label or address mentions " + ", ".join(f"“{k}”" for k in keywords[:4]))
    tag, kind, role = el.get("tag"), el.get("type"), el.get("role")
    if action == "select":
        return reasons
    # click
    submits = (tag == "button" and kind in ("", "submit") and form) or (tag == "input" and kind in ("submit", "image"))
    if submits:
        method = (el.get("formmethod") or form.get("method") or "get").upper()
        target = urlsplit(el.get("formaction") or form.get("action") or "")
        reasons.append(f"submits a form ({method} {target.path or '/'})")
    buttonlike = tag == "button" or role == "button" or (tag == "input" and kind in ("submit", "image", "button"))
    if buttonlike and any(f[0] == "password" or f[2].startswith("cc-") or f[2] == "one-time-code"
                          for f in form.get("fields", [])):
        reasons.append("form holds a password, card or one-time code")
    if role == "switch":
        reasons.append("toggle switches often save at once")
    if tag == "a" and (el.get("href") or "").lower().startswith("javascript:"):
        reasons.append("link runs page script")
    plain_link = tag == "a" and (el.get("href") or "").startswith(("http://", "https://"))
    if not plain_link and URL_WORDS.search(urlsplit(info.get("url") or "").path):
        reasons.append("page address looks like checkout, account or admin")
    known = plain_link or tag in ("button", "summary", "input", "select", "textarea", "label") \
        or role in SAFE_ROLES or role in ("button", "link", "checkbox", "radio", "menuitem", "switch")
    if not known:
        reasons.append("target is not a recognizable link or button")
    elif not el.get("text") and tag not in ("input",) and kind not in ("checkbox", "radio"):
        reasons.append("target has no visible label")
    return reasons


def refuse_reason(info, allow):
    """Refuse outright: the page or the place a click would go is outside the allowlist."""
    page = urlsplit(info.get("url") or "")
    if page.scheme not in ("http", "https") or not host_allowed(page.hostname, allow):
        return f"page {page.hostname or info.get('url')} is outside this task's allowlist"
    el = info.get("el") or {}
    for dest in (el.get("href"), el.get("formaction") or (el.get("form") or {}).get("action")):
        u = urlsplit(dest or "")
        if u.scheme in ("http", "https") and not host_allowed(u.hostname, allow):
            return f"target goes to {u.hostname}, outside this task's allowlist"
    return None

# ---------------------------------------------------------------- masking

SENSITIVE_NAME = re.compile(r"(?i)pass|pwd|secret|token|otp|one.?time|verif|\bcode\b|\bpin\b|cvv|cvc|csc|card|"
                            r"cc-?(num|exp)|iban|ssn|social|account.?n|routing|주민|비밀번호|인증|카드|계좌|보안")


def _luhn(digits):
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def sensitive_kind(value, el=None):
    el = el or {}
    auto = el.get("autocomplete") or ""
    if el.get("type") == "password" or auto in ("current-password", "new-password"):
        return "password"
    if auto.startswith("cc-"):
        return "card"
    if auto == "one-time-code":
        return "one-time code"
    if SENSITIVE_NAME.search(" ".join(el.get(k) or "" for k in ("name", "id", "text", "autocomplete"))):
        return "sensitive field"
    v = value or ""
    digits = re.sub(r"[\s-]", "", v)
    if digits.isdigit() and 12 <= len(digits) <= 19 and _luhn(digits):
        return "card number"
    if re.fullmatch(r"\d{4,8}", v.strip()):
        return "code-like number"
    if re.fullmatch(r"[A-Za-z0-9_\-.=+/]{24,}", v.strip()) and re.search(r"\d", v) and re.search(r"[A-Za-z]", v):
        return "token-like text"
    return None


def mask(value, el=None):
    if value is None:
        return None
    kind = sensitive_kind(value, el)
    return f"[masked {kind}, {len(value)} chars]" if kind else value[:200]

# ---------------------------------------------------------------- approval (user only)

_approval_lock = threading.Lock()   # ponytail: one dialog at a time across concurrent MCP calls.


def _clean(text, limit=200):
    return re.sub(r"[\x00-\x1f\x7f\u2028\u2029]+", " ", str(text or ""))[:limit]


def approve(summary):
    """Ask the user in a native macOS dialog. Returns "approved", "denied", "timeout" or "no_approval_ui".
    Nothing the agent controls is read here: no environment variable, argument or file can answer it.
    Default button and Return are Deny."""
    if sys.platform != "darwin":
        return "no_approval_ui"
    script = ['on run argv',
              f'display dialog (item 1 of argv) with title "Ardia Agent Tools: approve this action?" '
              f'buttons {{"Deny", "Allow"}} default button "Deny" cancel button "Deny" '
              f'giving up after {APPROVAL_SECONDS} with icon caution',
              'end run']
    args = ["/usr/bin/osascript"]
    for line in script:
        args += ["-e", line]
    with _approval_lock:
        try:
            p = subprocess.run([*args, "--", summary], text=True, capture_output=True, timeout=APPROVAL_SECONDS + 15)
        except (OSError, subprocess.TimeoutExpired):
            return "no_approval_ui"
    out = p.stdout.strip()
    if p.returncode == 0 and out == "button returned:Allow, gave up:false":
        return "approved"
    if "gave up:true" in out:
        return "timeout"
    if p.returncode == 1 and "-128" in p.stderr:
        return "denied"
    return "no_approval_ui"


def summary_text(entry, reasons, *, redact=lambda text: text):
    value = entry.get("value")
    return "\n".join([
        f"An AI agent wants to {entry['action'].upper()} on {_clean(redact(urlsplit(entry['url']).hostname), 80)}.",
        "",
        f"Target: “{_clean(redact(entry.get('label')), 120)}” ({_clean(redact(entry.get('target')), 80)})",
        *( [f"Value: {_clean(value, 120)}"] if value is not None else [] ),
        f"Page: {_clean(redact(entry['url']), 200)}",
        f"Why you are asked: {_clean('; '.join(reasons), 300)}",
        "",
        "Labels come from the web page. Allow only if you asked for exactly this.",
    ])

# ---------------------------------------------------------------- log

def log_file(task):
    return tasks.task_file(task).with_name(task + ".actions.jsonl")


def _log(task, entry):
    f = log_file(task)
    with open(f, "a", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
        out.write(json.dumps(entry, ensure_ascii=False) + "\n")


def actions_log(task, *, recording=False):
    """The task's action log; still readable after the task closes. ponytail: unbounded JSONL, rotate if it grows."""
    f = log_file(task)
    rows = [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line] if f.is_file() else []
    if not recording:
        for row in rows:
            row.pop("replay", None)
    return {"task": task, "actions": rows}

# ---------------------------------------------------------------- acting

def _steps(task, steps, timeout=None):
    """One Ardia batch with change reports (unlike reads); raises on the first failed step."""
    rows = json.loads(tasks.call(task, "batch", "--bail", "--json", *(json.dumps(s) for s in steps), timeout=timeout))
    if not isinstance(rows, list) or len(rows) != len(steps) or any(r.get("success") is not True for r in rows):
        raise RuntimeError("Unexpected Ardia batch result.")
    return [r.get("result") or {} for r in rows]


def _js(value):
    return json.dumps(value, ensure_ascii=True)


def _plain_url(url):
    u = urlsplit(url or "")
    authority = u.netloc.rsplit("@", 1)[-1]
    return f"{u.scheme}://{authority}{u.path}" if u.scheme else (url or "")


def _check_args(action, target, value):
    if action not in ACTIONS:
        raise ValueError(f"Action must be one of {', '.join(ACTIONS)}.")
    if action == "scroll":
        if value not in (None, "up", "down", "left", "right"):
            raise ValueError("Scroll value must be up, down, left or right.")
        if target is not None and not REF.fullmatch(target):
            tasks.check_selector(target)
        return
    if not target:
        raise ValueError(f"{action} needs a target: a ref like @e12 from a snapshot, or a CSS selector.")
    if not REF.fullmatch(target):
        tasks.check_selector(target)
    if len(target) > 512:
        raise ValueError("Target is too long.")
    if action in ("type", "select"):
        if not isinstance(value, str) or len(value) > MAX_VALUE:
            raise ValueError(f"{action} needs a value up to {MAX_VALUE} characters.")
    elif value is not None:
        raise ValueError("click takes no value.")


def _command(action, target, value):
    if action == "click":
        return ["click", target]
    if action == "type":
        return ["fill", target, "--", value]
    if action == "select":
        return ["select", target, "--", value]
    return ["scroll", value or "down", "600", *(["-s", target] if target else [])]


def _outcome(row):
    """What the action changed, without page values: address, title and non-GET requests."""
    changes = (row or {}).get("changes") or {}
    writes = [f"{n.get('method')} {_plain_url(n.get('url'))}" for n in changes.get("network") or []
              if isinstance(n, dict) and str(n.get("method", "GET")).upper() != "GET"]
    return {"url": _plain_url(changes.get("url")) or None, "title": changes.get("title"), "requests": writes}


def _describe_target(task, action, target, recording):
    point = None
    if action != "scroll":
        _, box = _steps(task, [["scrollintoview", target], ["get", "box", target]])
        if not all(isinstance(box.get(k), (int, float)) for k in ("x", "y", "width", "height")):
            raise RuntimeError("Ardia did not report where the target is.")
        point = [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2]
    describe_js = DESCRIBE % _js(point)
    if recording and action == "click":
        describe_js = IDENTIFY + RECIPE_TARGET + r"""const P = %s, e = atPoint(P), key = identity(e), original = %s;
let selector = key ? selectorOf(e) : null;
try {
  const matches = document.querySelectorAll(original);
  if (key && matches.length === 1 && matches[0] === e) selector = original;
} catch (_) {}
return {url: location.href, emptyViewport: emptyViewport(), ...identify(P), identity: key, selector};""" % (_js(point), _js(target))
    (described,) = _steps(task, [["eval", _wrap(describe_js), "--isolated"]])
    info = described.get("result")
    return point, info if isinstance(info, dict) else {}


def act(task, action, target=None, value=None, dry_run=False, *, replay=None):
    if tasks.state(task).get("record_url"):
        with checks.file_lock(tasks.task_file(task)):
            return _act(task, action, target, value, dry_run, recording=True)
    return _act(task, action, target, value, dry_run, replay=replay)


def _act(task, action, target, value, dry_run, *, recording=False, replay=None):
    if replay and (action not in ("click", "scroll") or (action == "scroll" and target is not None)):
        raise ValueError("Recipes can replay only repeatable clicks or untargeted scrolls.")
    if action == "scroll" and value is None and target in ("up", "down", "left", "right"):
        target, value = None, target              # `act TASK scroll down`
    _check_args(action, target, value)
    tasks.agent_owned(task)                       # refused while the user holds the tab
    st = tasks.state(task)
    allow = st.get("allow") or []
    dry = bool(dry_run or st.get("dry_run"))
    strict = strict_mode(st)
    has_value = action in ("type", "select")
    protected = has_value
    entry = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "task": task, "action": action, "target": target,
             "label": None, "url": None,
             "value": f"[masked unverified value, {len(value)} chars]" if has_value else value,
             **({"strict": True} if strict else {})}

    def redact(text):
        if protected and value and isinstance(text, str):
            encoded = quote(value, safe="", errors="surrogatepass")
            if encoded != value:
                text = text.replace(encoded, "[masked]")
            return text.replace(value, "[masked]")
        return text

    def finish(result, ok=False, **extra):
        entry.update(result=result, **extra)
        for field in ("target", "label", "url", "reason"):
            if field in entry:
                entry[field] = redact(entry[field])
        _log(task, entry)
        return {"ok": ok, **{k: v for k, v in entry.items() if k not in ("time", "replay")}}

    repaired = None
    try:
        if replay:
            js = IDENTIFY + RECIPE_TARGET + "return resolve(" + _js(replay) + ", true).selector;"
            (located,) = _steps(task, [["eval", _wrap(js), "--isolated"]])
            target = located.get("result")
            _check_args(action, target, value)
            if target != replay["selector"]:
                repaired = target
            entry["target"] = target
        point, info = _describe_target(task, action, target, recording)
        if info.get("emptyViewport") and not refuse_reason(info, allow):
            # Ardia only sets a viewport on a tab this session opened and never showed.
            tasks.call(task, "set", "viewport", "800", "600")
            point, info = _describe_target(task, action, target, recording)
            if info.get("emptyViewport"):
                return finish("refused", reason="The background tab has no usable viewport.")
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        reason = "Ardia could not verify the input target." if has_value else str(exc)[:300] or "timed out"
        return finish("refused" if replay else "failed", reason=reason)
    el = info.get("el") or {}
    entry.update(label=el.get("text") or None, url=_plain_url(info.get("url")))
    if has_value and el and info.get("fp"):
        entry["value"] = mask(value, el)
        protected = entry["value"] != value[:200]

    refused = refuse_reason(info, allow)
    if refused:
        return finish("refused", reason=refused)
    reasons = [redact(reason) for reason in classify(action, info, value, strict)]
    if replay and classify(action, info, value):
        return finish("refused", reason="The target now needs a kind of approval that a repeatable step cannot use.")
    if dry:
        return finish("dry_run", ok=True, needs_approval=bool(reasons), reasons=reasons)
    if reasons:
        entry.update(reasons=reasons, approval=approve(summary_text(entry, reasons, redact=redact)))
        if entry["approval"] != "approved":
            return finish("not_run", hint="The user did not approve this action, so it did not run. "
                                          "Do not retry unless the user asks you to.")
    recipe_guard = ""
    if replay:
        recipe_guard = RECIPE_TARGET + (
            "const resolved = resolve(%s, true);\n"
            "if (resolved.selector !== %s || (P && resolved.element !== atPoint(P))) "
            "throw new Error('ardia-guard: recipe target changed after review');"
        ) % (_js(replay), _js(target))
    guard = ["eval", _wrap(GUARD % (_js(allow), _js(point), _js(info.get("fp")), recipe_guard)), "--isolated"]
    try:
        _, row = _steps(task, [guard, _command(action, target, value)])
    except subprocess.TimeoutExpired:
        return finish("unknown", reason="Ardia timed out after the action started; check the page before going on.")
    except (RuntimeError, ValueError, OSError) as exc:
        text = str(exc)
        if "ardia-guard:" in text:
            reason = "The input target changed or could not be verified." if has_value else text.split("ardia-guard:", 1)[1].strip()[:120]
            return finish("unknown" if replay else "refused", reason=reason)
        return finish("unknown" if replay else "failed",
                      reason="Ardia could not complete the input action." if has_value else text[:300])
    outcome = _outcome(row)
    if protected:
        outcome.update(url=redact(outcome["url"]), title=redact(outcome["title"]),
                       requests=[redact(request) for request in outcome["requests"]])
    if replay and outcome["requests"]:
        return finish("unknown", reason="Ardia observed a non-GET request. Inspect the page before attempting another flow.")
    if recording and not classify(action, info, value) and not outcome["requests"]:
        url = info.get("url") or ""
        selector = info.get("selector")
        identity = info.get("identity")
        supported = (action == "scroll" and target is None) or (
            action == "click" and selector and identity and not sensitive_kind(identity[1]))
        if supported and url == _plain_url(url) and host_allowed(urlsplit(url).hostname, allow):
            entry["replay"] = {"url": url, "action": action, "selector": selector}
            if action == "click":
                entry["replay"]["identity"] = identity
            else:
                entry["replay"]["value"] = value
    return finish("done", ok=True, outcome=outcome, **({"repaired_selector": repaired} if repaired else {}))
