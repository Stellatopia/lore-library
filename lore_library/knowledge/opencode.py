"""OpenCode driver: one non-interactive `opencode run` per call, with restricted configuration and traces.

XDG directories point into the runtime directory. The configuration requests denial of built-in
tools and a scoped loopback plugin; actual effective restrictions require separate verification.
The provider key is injected through the child's
environment and never written to disk. The authorized provider serves one request at a time, so the
caller serializes runs (KnowledgeService holds the lock).
"""

import json
import os
import shutil
import signal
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
# Fixed for the pinned runtime, independent of the service environment: no project configuration
# (instruction files found from the working directory upward) and no public catalog fetch. They are
# not a network boundary; a run is refused unless the catalog is already installed.
NATIVE_FLAGS = {"OPENCODE_DISABLE_PROJECT_CONFIG": "1", "OPENCODE_DISABLE_MODELS_FETCH": "1"}
# The configuration directory holds exactly the generated configuration, the provisioned SDK and
# the one file the pinned runtime writes there itself when it starts.
CONFIG_ENTRIES = frozenset({"opencode.json", "package.json", "package-lock.json", "node_modules"})
RUNTIME_GITIGNORE = b"node_modules\npackage.json\npackage-lock.json\nbun.lock\n.gitignore"
CLEANUP_WAIT = 10  # seconds given to an owned process group to disappear
PROC_STAT = Path("/proc/self/stat")  # exists only on Linux; elsewhere the process table comes from ps
PS_COMMAND = ("ps", "-axo", "pgid=,stat=")  # every process with its process group and state letter
PS_TIMEOUT = 5  # seconds for one ps: a slow or missing ps must not hold the cleanup long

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
        **NATIVE_FLAGS,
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
    verify(settings)
    env = _environment(settings, session)
    verify(settings)  # the layout is checked again between the credential read and the launch
    started = time.time()
    timed_out = False
    with events_path.open("w", encoding="utf-8") as handle:
        proc = subprocess.Popen(
            cmd,
            cwd=str(workdir),
            env=env,
            stdout=handle,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,  # the model process and its descendants form one owned group
        )
        try:
            _, stderr = proc.communicate(timeout=settings.run_timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _, stderr = _terminate_owned(proc)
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


def _terminate_owned(proc):
    """Kill and reap an owned model process group; return the output gathered so far.

    Only the group created for this run is signaled. Descendants that outlive the direct child are
    included, so a pipe they inherited closes and the read below cannot block on them.
    """
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    group = str(proc.pid)
    deadline = time.monotonic() + CLEANUP_WAIT
    while time.monotonic() < deadline and _group_alive(group):
        time.sleep(0.05)
    try:
        return proc.communicate(timeout=CLEANUP_WAIT)
    except subprocess.TimeoutExpired:
        proc.kill()
        return proc.communicate(timeout=CLEANUP_WAIT)


def _group_alive(group):
    """Whether any member of the process group still runs (a reaped-pending zombie does not).

    Linux answers from ``/proc``. A system without it (macOS) asks ``ps``. ``os.killpg`` cannot answer
    there: a zombie still accepts a signal until its parent reaps it, and the group leader is such a
    zombie until ``communicate`` below reaps it.
    """
    if PROC_STAT.exists():
        return _group_alive_proc(group)
    return _group_alive_ps(group)


def _group_alive_proc(group):
    """The answer from ``/proc``: every process with its process group and state."""
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
        except OSError:
            continue
        fields = stat[stat.rfind(")") + 1 :].split()
        if len(fields) > 3 and fields[2] == group and fields[0] != "Z":
            return True
    return False


def _group_alive_ps(group):
    """The answer from ``ps`` on a system without ``/proc``.

    A ``ps`` that is missing or fails leaves the question open: the group then counts as alive, so the
    caller keeps waiting until its own deadline rather than reading a group as gone too early.
    """
    try:
        listing = subprocess.run(
            PS_COMMAND, capture_output=True, text=True, timeout=PS_TIMEOUT, check=True
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return True
    return _running_in_ps(listing, group)


def _running_in_ps(listing, group):
    """Whether ``ps -axo pgid=,stat=`` output names a member of ``group`` that is not a zombie.

    The state letter is ``Z`` for a zombie on Linux and macOS; what follows it (``+``, ``s``) are
    modifiers. A line without a state counts as running.
    """
    for line in listing.splitlines():
        fields = line.split()
        if fields[:1] == [group] and (len(fields) < 2 or not fields[1].startswith("Z")):
            return True
    return False


def _regular_file(path, what):
    if path.is_symlink():
        raise OpenCodeError(f"runtime asset is a symbolic link, not trusted: {what}")
    if not path.is_file():
        raise OpenCodeError(f"runtime asset is missing: {what}")


def _real_directory(path, what):
    if path.is_symlink():
        raise OpenCodeError(f"runtime directory is a symbolic link, not trusted: {what}")
    if not path.is_dir():
        raise OpenCodeError(f"runtime directory is missing: {what}")


def _json_object(path, what):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise OpenCodeError(f"runtime asset is not readable JSON: {what}") from None
    if not isinstance(value, dict):
        raise OpenCodeError(f"runtime asset is not a JSON object: {what}")
    return value


def verify(settings, *, generating=False):
    """Refuse a model launch unless the service-owned runtime is exactly what it must be.

    Runs before the credential read and before every launch. Nothing here is repaired or deleted:
    an unexpected, changed or escaping asset is an operator problem, and the run is refused.
    ``generating`` admits assets that ``prepare`` is about to write for the first time.
    """
    if not settings.model_ready():
        raise OpenCodeError("OpenCode model configuration is incomplete or invalid")
    home = settings.opencode_home
    for directory in (
        home,
        home / "plugin",
        home / "cache",
        home / "cache" / "opencode",
        home / "config",
        home / "data",
        home / "state",
        home / "generate",
        home / "ask",
        home / "runs",
    ):
        if generating and not directory.exists() and not directory.is_symlink():
            continue
        _real_directory(directory, directory.name)
    config = settings.config_dir
    _real_directory(config, config)
    # The runtime writes ``.gitignore`` there itself; its content is checked below.
    unexpected = sorted(
        item.name
        for item in config.iterdir()
        if item.name not in CONFIG_ENTRIES and item.name != ".gitignore"
    )
    if unexpected:
        raise OpenCodeError(f"unexpected entry in the runtime configuration directory: {unexpected[0]}")
    written = config / ".gitignore"
    if written.is_symlink() or written.exists():
        _regular_file(written, "the runtime-written .gitignore")
        if written.read_bytes() != RUNTIME_GITIGNORE:
            raise OpenCodeError("the runtime-written .gitignore holds unexpected content")

    plugin = home / "plugin" / "index.js"
    config_file = config / "opencode.json"
    generated = (
        (plugin, (rt.PLUGIN_SOURCE / "index.js").read_bytes(), "the product plugin"),
        (
            config_file,
            json.dumps(settings.opencode_config(), indent=2).encode(),
            "the generated configuration",
        ),
    )
    for path, content, what in generated:
        if path.is_symlink() or path.exists():
            _regular_file(path, what)
            if path.read_bytes() != content:
                raise OpenCodeError(f"{what} was changed after it was generated: {path.name}")
        elif not generating:
            raise OpenCodeError(f"runtime asset is missing: {what}")

    catalog = settings.catalog_file
    _regular_file(catalog, "the preinstalled model catalog")
    try:
        models = json.loads(catalog.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise OpenCodeError("the preinstalled model catalog is not readable JSON") from None
    if (
        not isinstance(models, dict)
        or not models
        or not all(
            isinstance(provider, dict) and isinstance(provider.get("models"), dict) and provider["models"]
            for provider in models.values()
        )
    ):
        raise OpenCodeError("the preinstalled model catalog is empty or malformed")

    sdk = config / "node_modules"
    _real_directory(sdk, "the plugin SDK")
    for name in ("package.json", "package-lock.json"):
        _regular_file(config / name, f"the plugin SDK {name}")
        _json_object(config / name, f"the plugin SDK {name}")
    # Installed packages may link to each other; a link that resolves outside the SDK escapes it.
    boundary = sdk.resolve()
    for current, directories, files in os.walk(sdk, followlinks=False):
        for name in directories + files:
            item = Path(current) / name
            if item.is_symlink() and not item.resolve().is_relative_to(boundary):
                raise OpenCodeError(f"plugin SDK link escapes the SDK directory: {item.name}")
    package = _json_object(sdk / "@opencode-ai" / "plugin" / "package.json", "the plugin SDK package")
    if package.get("name") != "@opencode-ai/plugin" or package.get("version") != rt.RUNTIME_VERSION:
        raise OpenCodeError(
            f"the plugin SDK must be @opencode-ai/plugin {rt.RUNTIME_VERSION}: "
            f"{package.get('name')} {package.get('version')}"
        )
    _regular_file(sdk / "@opencode-ai" / "plugin" / "dist" / "index.js", "the plugin SDK entrypoint")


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
    verify(settings, generating=True)
    try:
        settings.prepare()
    except OSError as exc:
        raise OpenCodeError(f"runtime directory is not writable: {exc}") from None
    verify(settings)
    if not shutil.which(settings.token_command[0]):
        raise OpenCodeError("credential command is not available")
