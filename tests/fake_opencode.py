"""Scripted stand-in for the OpenCode CLI, driven through the product's real runtime tool API.

The product starts ``opencode run <prompt> --model M --format json --title NAME [--variant V]``.
This double accepts that command line, replays the next queued step of the script whose ``match``
is the longest prefix of NAME, and prints the JSON event stream the product driver parses (text,
tool_use, step_finish and error events). Every tool call goes to the real loopback runtime API with
the run token, so the session, mode and library checks are exercised. Each invocation also records
its arguments, prompt, working directory and a sanitized view of its environment (key names, an
allowlist of non-secret values and sentinels; see ``child_env``). The run token itself never
reaches the disk: the driver hands it to a loopback sink held in memory by the test process.

A script file is ``{"match": "wiki-01-rules", "steps": [step, ...]}``; one step is consumed per
invocation. A step is a list of actions, or ``{"actions": [...], "reason": "stop", "tokens": {}}``.
Actions, in order:

- ``{"call": ["GET", "/inputs"]}`` / ``{"call": ["POST", "/inputs/read", {body}]}``: a tool call.
- ``{"raw": ["POST", "/wiki", "not json"]}``: a tool call with an unparsable payload.
- ``{"forged": ["GET", "/inputs"]}`` / ``{"untokenized": ["GET", "/inputs"]}``: wrong or no token.
- ``{"http": ["POST", "/v1/libraries/<id>/archive", {headers}]}``: a public API call without token.
- ``{"sleep": 1.5}``, ``{"text": "..."}``, ``{"events": [raw events]}``.
- ``{"crash": 1}``: exit immediately; ``{"exit": 1}``: exit after the printed events.

The token, the model credential and the event shapes are the adapter contract of the product
driver (``lore_library.knowledge.opencode``) and its plugin; this module only replays them.
"""

import json
import socketserver
import stat
import threading
from pathlib import Path

DRIVER = r"""#!/usr/bin/env python3
import hashlib, json, os, socket, sys, time, urllib.error, urllib.request
from pathlib import Path

sys.path.insert(0, __TESTS_DIR__)
import child_env

root = Path(sys.argv[0]).resolve().parent.parent
argv = sys.argv[1:]
title = argv[argv.index("--title") + 1 if "--title" in argv else ""]
prompt = argv[argv.index("run") + 1]
api = os.environ.get("LORE_RUNTIME_API_URL", "").rstrip("/")
obs = root / "obs"
obs.mkdir(parents=True, exist_ok=True)
record = {
    "title": title,
    "argv": argv,
    "prompt": prompt,
    "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
    **child_env.observe(os.environ, os.getcwd(), expected_model_key=__EXPECTED_MODEL_KEY__),
    "calls": [],
}
try:
    with socket.create_connection(("127.0.0.1", __SINK_PORT__), timeout=5) as sink:
        sink.sendall(os.environ.get(child_env.RUN_TOKEN, "").encode())
    record["token_sink"] = "reached"
except OSError as error:
    record["token_sink"] = "unreachable: " + type(error).__name__


def save():
    (obs / (record["started"] + ".json")).write_text(json.dumps(record), encoding="utf-8")


def call(method, path, body=None, headers=None, raw=None, public=False):
    data = raw if raw is not None else (json.dumps(body) if body is not None else None)
    request = urllib.request.Request(
        (api.removesuffix("/runtime") if public else api) + path,
        data=data.encode() if data is not None else None, method=method,
        headers={"content-type": "application/json", **(headers or {})},
    )
    entry = {"method": method, "path": path, "body": body if body is not None else raw,
             "probe": (headers or {}).get("x-ll-test-probe") == "1"}
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            entry["status"] = response.status
            text = response.read().decode()
    except urllib.error.HTTPError as error:
        entry["status"] = error.code
        text = error.read().decode()
    except Exception as error:  # recorded, never hidden: the test asserts on it
        entry["status"] = None
        text = repr(error)
    try:
        entry["response"] = json.loads(text)
    except ValueError:
        entry["response"] = text[:2000]
    record["calls"].append(entry)
    save()
    return entry


def step_for(title):
    best, best_path = None, None
    for path in sorted((root / "scripts").glob("*.json")):
        script = json.loads(path.read_text(encoding="utf-8"))
        if title.startswith(script["match"]) and script["steps"]:
            if best is None or len(script["match"]) > len(best["match"]):
                best, best_path = script, path
    if best is None:
        return []
    step = best["steps"].pop(0)
    best_path.write_text(json.dumps(best), encoding="utf-8")
    return step


record["started"] = "%d-%s" % (time.time_ns(), title)
save()
print(json.dumps({"type": "step_start", "part": {"type": "step-start"}}), flush=True)
step = step_for(title)
if isinstance(step, dict):
    actions, reason, tokens = step.get("actions", []), step.get("reason", "stop"), step.get("tokens", {})
else:
    actions, reason, tokens = step, "stop", {}
texts, code = [], 0
for action in actions:
    (kind, value), = action.items()
    if kind == "sleep":
        time.sleep(value)
    elif kind == "crash":
        save()
        sys.exit(value)
    elif kind == "exit":
        code = value
    elif kind == "text":
        texts.append(value)
    elif kind == "events":
        for event in value:
            print(json.dumps(event), flush=True)
    elif kind in ("call", "probe", "raw", "forged", "untokenized", "http"):
        method, path = value[0], value[1]
        argument = value[2] if len(value) > 2 else None
        headers = {}
        if kind == "http":
            headers = argument or {}
        elif kind == "forged":
            headers = {"authorization": "Bearer forged"}
        elif kind == "untokenized":
            headers = {}
        else:
            headers = {"authorization": "Bearer " + os.environ.get("LORE_RUNTIME_TOKEN", "")}
        if kind != "call" and kind != "http":
            headers["x-ll-test-probe"] = "1"
        entry = call(
            method, path, body=argument if kind in ("call", "probe", "http") else None,
            headers=headers, raw=argument if kind == "raw" else None, public=kind == "http",
        )
        if kind in ("call", "raw"):
            print(json.dumps({"type": "tool_use", "part": {"tool": path.rsplit("/", 1)[-1], "state": {
                "status": "completed", "input": argument}}}), flush=True)
for text in texts:
    print(json.dumps({"type": "text", "part": {"text": text}}), flush=True)
print(json.dumps({"type": "step_finish", "part": {
    "type": "step-finish", "reason": reason, "tokens": tokens}}), flush=True)
save()
sys.exit(code)
"""


class _TokenSink(socketserver.BaseRequestHandler):
    def handle(self):
        self.server.owner.received.append(self.request.recv(4096).decode())


class Fake:
    """The scripted driver: its executable, its pending scripts and what it observed.

    Run tokens live only in ``tokens()`` (memory) and in the child's environment.
    """

    def __init__(self, directory, *, model_key):
        self.root = Path(directory)
        self.bin = self.root / "bin" / "opencode"
        self.scripts = self.root / "scripts"
        self.obs = self.root / "obs"
        for name in (self.bin.parent, self.scripts, self.obs):
            name.mkdir(parents=True, exist_ok=True)
        self.received = []
        self._sink = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _TokenSink)
        self._sink.daemon_threads = True
        self._sink.owner = self
        threading.Thread(target=self._sink.serve_forever, daemon=True).start()
        self.bin.write_text(
            DRIVER.replace("__TESTS_DIR__", repr(str(Path(__file__).resolve().parent)))
            .replace("__EXPECTED_MODEL_KEY__", json.dumps(model_key))
            .replace("__SINK_PORT__", str(self._sink.server_address[1])),
            encoding="utf-8",
        )
        self.bin.chmod(self.bin.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def close(self):
        self._sink.shutdown()
        self._sink.server_close()

    def tokens(self):
        """Every live run token handed over by the driver so far, in memory only."""
        return [token for token in self.received if token]

    def clear(self):
        """Forget queued steps and earlier observations, and the tokens they used."""
        self.received.clear()
        for directory in (self.scripts, self.obs):
            for path in directory.iterdir():
                path.unlink()

    def script(self, match, *steps):
        """Queue one step per upcoming run whose title starts with ``match``."""
        index = len(list(self.scripts.iterdir()))
        path = self.scripts / f"{index:03d}-{match}.json"
        path.write_text(json.dumps({"match": match, "steps": list(steps)}), encoding="utf-8")
        return path

    def observations(self):
        """One record per invocation, oldest first."""
        records = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.obs.iterdir())]
        return sorted(records, key=lambda record: int(record["started"].split("-", 1)[0]))

    def titles(self):
        return [record["title"] for record in self.observations()]

    def prompts(self, match):
        return [record["prompt"] for record in self.observations() if record["title"].startswith(match)]

    def calls(self, path=None):
        """Every runtime or public API call made by the driver, in order."""
        found = [call for record in self.observations() for call in record["calls"]]
        return [call for call in found if path is None or call["path"] == path]

    def tool_names(self):
        return [call["path"].rsplit("/", 1)[-1] for call in self.calls() if "/runtime" not in call["path"]]
