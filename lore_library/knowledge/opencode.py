"""OpenCode driver: one non-interactive `opencode run` per call, with restricted configuration and traces.

XDG directories point into the runtime directory. The configuration requests denial of built-in
tools and a scoped loopback plugin; actual effective restrictions require separate verification. The provider key is injected through the child's
environment and never written to disk. The authorized provider serves one request at a time, so the
caller serializes runs (KnowledgeService holds the lock).
"""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from lore_library.knowledge import runtime as rt

# The model child receives only these values of the service environment and what the run needs.
CHILD_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ")
# The credential command needs the operator's own tool configuration; no other value is passed on.
CREDENTIAL_ENV = (
    *CHILD_ENV,
    "HOME",
    "USER",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
)
USAGE = ("input", "output", "reasoning")
CACHE_USAGE = {"read": "cache_read", "write": "cache_write"}  # reported by the runtime apart from usage


class OpenCodeError(Exception):
    """A run could not be started (binary, credential command or config missing)."""


def _short(value, limit=400):
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + f"... [+{len(value) - limit} chars]"
    if isinstance(value, list):
        return [_short(v, limit) for v in value[:30]]
    if isinstance(value, dict):
        return {k: _short(v, limit) for k, v in list(value.items())[:30]}
    return value


def _credential(settings):
    """The provider key from the authorized command, run with an explicit environment of its own."""
    env = {name: os.environ[name] for name in CREDENTIAL_ENV if name in os.environ}
    try:
        key = subprocess.run(
            list(settings.token_command), env=env, capture_output=True, text=True, timeout=60, check=True
        ).stdout.strip()
    except (subprocess.SubprocessError, OSError):
        raise OpenCodeError("credential command failed") from None
    if not key:
        raise OpenCodeError("credential command returned an empty key")
    return key


def _environment(settings, session):
    """Exactly what one model run needs: no other value of the service environment reaches the child."""
    if not settings.model_ready():
        raise OpenCodeError("OpenCode model configuration is incomplete or invalid")
    key = _credential(settings)
    home = settings.opencode_home
    env = {name: os.environ[name] for name in CHILD_ENV if name in os.environ}
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(home / "config"),
        XDG_DATA_HOME=str(home / "data"),
        XDG_CACHE_HOME=str(home / "cache"),
        XDG_STATE_HOME=str(home / "state"),
        LORE_RUNTIME_API_URL=settings.api_url.rstrip("/") + "/runtime",
        LORE_RUNTIME_TOKEN=session.token,
        LORE_RUNTIME_MODE=session.mode,
        **{rt.KEY_ENV: key},
    )
    return env


def run(settings, session, prompt, name):
    """Run one turn in the private runtime directory and return a trace of what happened."""
    workdir = settings.opencode_home / session.mode
    runs = settings.opencode_home / "runs"
    events_path = runs / f"{time.strftime('%Y%m%dT%H%M%S')}_{session.library_id}_{name}.jsonl"
    cmd = [
        str(settings.opencode_bin),
        "run",
        prompt,
        "--model",
        settings.model,
        "--format",
        "json",
        "--title",
        name,
    ] + (["--variant", settings.variant] if settings.variant else [])
    started = time.time()
    timed_out = False
    with events_path.open("w", encoding="utf-8") as handle:
        proc = subprocess.Popen(
            cmd,
            cwd=str(workdir),
            env=_environment(settings, session),
            stdout=handle,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            _, stderr = proc.communicate(timeout=settings.run_timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            _, stderr = proc.communicate()
    trace = parse_events(events_path)
    trace.update(
        name=name,
        ok=proc.returncode == 0 and not timed_out and trace["error"] is None,
        duration_s=round(time.time() - started, 2),
        exit_code=proc.returncode,
        timed_out=timed_out,
        stderr_tail=(stderr or "")[-1500:],
        events=str(events_path),
    )
    return trace


def parse_events(events_path):
    """One OpenCode JSON event log -> trace: text, tool calls, model steps, usage, finish, error.

    Usage keeps ordinary output apart from reasoning and cache traffic. The finish reason is the
    runtime's last reported step reason, except ``tool-calls`` is a derived label for stop after tool use.
    """
    usage = {name: 0 for name in USAGE}
    cache = {"read": 0, "write": 0}
    texts, tools, reasons = [], [], []
    tools_in_step = 0
    error = None
    for line in Path(events_path).read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        part = event.get("part") or {}
        if event.get("type") == "text" and part.get("text"):
            texts.append(part["text"])
        elif event.get("type") == "tool_use":
            tools_in_step += 1
            state = part.get("state") or {}
            tools.append(
                {
                    "tool": part.get("tool"),
                    "status": state.get("status"),
                    "input": _short(state.get("input"), 300),
                }
            )
        elif event.get("type") == "step_finish":
            reason = part.get("reason") or "unknown"
            reasons.append("tool-calls" if reason == "stop" and tools_in_step else reason)
            tools_in_step = 0
            tokens = part.get("tokens") or {}
            for name in USAGE:
                usage[name] += int(tokens.get(name) or 0)
            for name in cache:
                cache[name] += int((tokens.get("cache") or {}).get(name) or 0)
        elif event.get("type") == "error":
            error = event.get("error")
    return {
        "name": None,
        "ok": None,
        "text": "\n".join(text for text in texts if text.strip()),
        "steps": len(reasons),
        "tool_calls": len(tools),
        "usage": usage,
        "cache": cache,
        "tools": tools,
        "finish_reason": reasons[-1] if reasons else None,
        "error": _short(error) if error else None,
    }


def public(trace):
    """The part of a trace that is safe and useful in an API response."""
    return {
        "name": trace["name"],
        "steps": trace["steps"],
        "tool_calls": trace["tool_calls"],
        "input_tokens": trace["usage"]["input"],
        "output_tokens": trace["usage"]["output"],
        "reasoning_tokens": trace["usage"]["reasoning"],
        "cache_read_tokens": trace["cache"]["read"],
        "cache_write_tokens": trace["cache"]["write"],
        "finish_reason": trace["finish_reason"],
        "duration_s": trace["duration_s"],
    }


def prepare(settings):
    if not settings.model_ready():
        raise OpenCodeError("OpenCode model configuration is incomplete or invalid")
    try:
        settings.prepare()
    except OSError as exc:
        raise OpenCodeError(f"runtime directory is not writable: {exc}") from None
    if not shutil.which(settings.token_command[0]):
        raise OpenCodeError("credential command is not available")
