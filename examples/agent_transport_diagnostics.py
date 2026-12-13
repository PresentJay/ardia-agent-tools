"""Allowlisted Codex stderr timing metadata for the paired experiment."""
import re


LOG = ("error,codex_otel.trace_safe=info,codex_core::session::startup_prewarm=info,"
       "codex_core::responses_retry=warn")
EVENT = re.compile(
    r'^\S+\s+INFO\s+codex_otel\.trace_safe:.*?\bevent\.name="codex\.'
    r'(startup_phase|websocket_connect|websocket_request|api_request|sse_event|turn_ttft)"'
)
ENUMS = {
    "phase": r'\bstartup\.phase="?((?:startup_prewarm|exec|session|mcp|workspace|turn)[a-z_0-9]*)',
    "outcome": r'\bstartup\.status="?(ready|ok|success|failed|timed_out|not_scheduled|completed|cancelled|resolved|not_needed|error|unavailable)\b',
    "success": r'\bsuccess="?(true|false)\b',
    "event_kind": r'\bevent\.kind="?(response\.completed)\b',
}
COUNTERS = {
    "duration_ms": "duration_ms", "first_output_ms": "ttft_ms",
    "http_status": r"http\.response\.status_code",
    "input_tokens": "input_token_count", "cached_input_tokens": "cached_token_count",
    "cache_write_input_tokens": "cache_write_token_count",
    "output_tokens": "output_token_count", "reasoning_output_tokens": "reasoning_token_count",
}


def event(line, observed_ms):
    match = EVENT.match(line)
    if not match:
        return None
    row = {"event": match[1], "at_ms": observed_ms}
    for key, pattern in ENUMS.items():
        value = re.search(pattern, line)
        if value:
            row[key] = value[1]
    for key, field in COUNTERS.items():
        value = re.search(rf'(?<![\w.]){field}=(?:Some\()?(\d+)\b', line)
        if value:
            row[key] = int(value[1])
    return row


def websocket_sampling(events):
    """Pair send and completion after warmup on the observed sequential WebSocket path."""
    requests, resolved, pending = [], False, None
    for entry in events:
        if entry.get("phase") in {"startup_prewarm_total", "startup_prewarm_resolve"}:
            resolved = True
        if not resolved:
            continue
        if entry["event"] == "websocket_request":
            # The log is acknowledgement of local send, not the server's acceptance.
            pending = {"sent_ms": entry["at_ms"], "completed_ms": None, "first_output_ms": None}
            requests.append(pending)
        elif entry.get("event_kind") == "response.completed" and pending is not None:
            pending["completed_ms"] = entry["at_ms"]
            pending["first_output_ms"] = entry.get("first_output_ms")
            pending["tokens"] = {key: entry.get(key) for key in COUNTERS if key.endswith("_tokens")}
            pending = None
    return requests
