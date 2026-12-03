"""Shared helper for one-shot, isolated `claude -p` subprocess calls.

Stages 3-5 (haiku_filter, sonnet_prioritize, opus_digest) each need the same
thing: a detached, stateless Claude Code call — prompt via stdin (never a CLI
arg; Windows' ~32K-char command-line limit bites well before a full paper's
text would), no tool access (pure judgment/writing calls, nothing here needs
to read a file or browse the web), no session persistence, and stripped of
every token-cost source a pure text-in/text-out call doesn't need.

Token overhead, worth stating explicitly since it's not obvious: an early
version of this kind of call used `--allowedTools ""`, which denies
*permission* to invoke a tool but doesn't stop the CLI from shipping every
built-in tool's full JSON schema as part of the request anyway — that alone
was measured at ~90% of the token bill for a task that needs no tools at all.
`--tools ""` (a different, easy-to-confuse flag) actually removes the tool
list from the request. `--system-prompt` with a minimal custom prompt drops
the rest of Claude Code's coding-agent identity/tool-use instructions, and
`--strict-mcp-config` (with no `--mcp-config` given) drops any MCP server
tool schemas too. Net effect measured on a real ~4000-char prompt: roughly
32-49K tokens/call down to 6-7K.

This module also detects Claude Code's own usage-limit-exhausted errors
("hit your session/weekly/Opus limit") so callers can stop a batch gracefully
instead of burning through the rest of a queue logging one failure per item.
"""
from __future__ import annotations

import json
import re
import subprocess

DEFAULT_TIMEOUT_S = 120

# Stable strings per Claude Code's error reference — a strict substring match
# on purpose, not a generic non-zero-exit catch-all, so an ordinary call
# failure never gets misreported as an account-wide usage outage.
LIMIT_PATTERNS = [
    re.compile(r"hit your session limit", re.IGNORECASE),
    re.compile(r"hit your weekly limit", re.IGNORECASE),
    re.compile(r"hit your Opus limit", re.IGNORECASE),
]
RESET_TEXT_RE = re.compile(r"resets?\s+([^\n\r]+)", re.IGNORECASE)


class UsageLimitHit(Exception):
    """Raised when a claude -p call's combined stdout+stderr matches Claude
    Code's own usage-limit-exhausted signature. Deliberately NOT swallowed
    like an ordinary call failure — callers should let this propagate up to
    whatever's driving the batch, so it can stop cleanly with whatever
    already completed saved, rather than logging one failure per remaining
    item in the queue."""
    def __init__(self, raw_message: str, reset_text: str | None):
        self.raw_message = raw_message
        self.reset_text = reset_text
        super().__init__(raw_message)


def detect_usage_limit(combined_text: str) -> dict | None:
    """Returns {"raw_message": str, "reset_text": str|None} if a usage-limit
    signature is found in combined_text (stdout+stderr concatenated), else None."""
    if not combined_text:
        return None
    for pattern in LIMIT_PATTERNS:
        match = pattern.search(combined_text)
        if not match:
            continue
        line = next((l for l in combined_text.splitlines() if pattern.search(l)), match.group(0))
        reset_match = RESET_TEXT_RE.search(line)
        return {
            "raw_message": line.strip(),
            "reset_text": reset_match.group(1).strip() if reset_match else None,
        }
    return None


def run_claude(prompt_text: str, model: str, system_prompt: str, timeout_s: int = DEFAULT_TIMEOUT_S) -> dict | None:
    """One isolated `claude -p` call. Returns --output-format json's terminal
    "result" event (a dict with "result" and "usage" keys, among others), or
    None on an ordinary failure (timeout, non-zero exit, unparseable output)
    — callers should treat None as "couldn't complete this call," never as an
    exception to propagate. Raises UsageLimitHit instead, on purpose, when
    the failure is specifically an account usage-limit signature."""
    cmd = [
        "claude", "-p", "--model", model, "--output-format", "json",
        "--tools", "", "--strict-mcp-config", "--no-session-persistence",
        "--system-prompt", system_prompt,
    ]
    try:
        result = subprocess.run(
            cmd, input=prompt_text, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout_s,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    combined = f"{result.stdout or ''}\n{result.stderr or ''}"
    hit = detect_usage_limit(combined)
    if hit:
        raise UsageLimitHit(hit["raw_message"], hit["reset_text"])
    if result.returncode != 0:
        return None
    try:
        payload = json.loads(result.stdout)
        final = next((e for e in payload if e.get("type") == "result"), {}) if isinstance(payload, list) else payload
    except (json.JSONDecodeError, StopIteration):
        return None
    return final or None


def total_tokens(usage: dict | None) -> int | None:
    """Sums every token bucket the CLI reports for one call (fresh input,
    cache write, cache read, output) into a single "tokens used this call"
    figure — the same components Claude Code's own /cost sums, without
    converting to dollars (that conversion is model-dependent and left to
    the caller, since $/token differs by model)."""
    if not usage:
        return None
    return (
        (usage.get("input_tokens") or 0)
        + (usage.get("cache_creation_input_tokens") or 0)
        + (usage.get("cache_read_input_tokens") or 0)
        + (usage.get("output_tokens") or 0)
    )


def extract_json_object(raw_text: str | None) -> dict | None:
    """Finds the first balanced {...} span in raw_text (models sometimes wrap
    output in a markdown fence despite being told not to) and parses it.
    Returns None if no valid JSON object could be recovered."""
    if not raw_text:
        return None
    text = raw_text.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        obj = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def claude_available() -> bool:
    import shutil
    return shutil.which("claude") is not None


def run_parallel(items, call, workers: int = 3):
    """Yields (item, result) as calls finish, `workers` at a time. `call(item)`
    runs in a thread; consume results (and write to SQLite) in the caller's
    thread. On UsageLimitHit, pending calls are cancelled and the exception is
    re-raised after the ones already running finish."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(call, it): it for it in items}
        try:
            for fut in as_completed(futures):
                yield futures[fut], fut.result()
        except BaseException:
            for f in futures:
                f.cancel()
            raise
