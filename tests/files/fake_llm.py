"""A model endpoint on the loopback interface that answers with scripted replies, and a ``Model``
that answers from scripted bodies. Neither reaches a real model.
"""

import json
import socket
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from lore_library.knowledge.llm import (
    DEFAULT_OUTPUT_LIMIT,
    ModelError,
    ModelResponse,
    ReplyError,
    effective_variant,
    make_record,
    read_reply,
)


def say(body="", status=200, *, content_type="application/json", headers=()):
    """Answer ``status`` with ``body`` (bytes, text or a JSON object) in one piece."""
    if isinstance(body, dict):
        data = json.dumps(body).encode("utf-8")
    else:
        data = body.encode("utf-8") if isinstance(body, str) else body

    def step(handler):
        handler.send_response(status)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(data)))
        for name, value in headers:
            handler.send_header(name, value)
        handler.end_headers()
        handler.wfile.write(data)
        handler.wfile.flush()

    return step


def trickle(data, *, piece, fast=0, every=0.25):
    """Write ``data`` as it arrives on the wire: the first ``fast`` bytes at once, then ``piece``
    bytes every ``every`` seconds. A slow status line, slow headers and a slow body are one
    choice each of ``fast`` and ``piece``."""
    data = data.encode("utf-8") if isinstance(data, str) else data

    def step(handler):
        handler.wfile.write(data[:fast])
        handler.wfile.flush()
        for offset in range(fast, len(data), piece):
            time.sleep(every)
            handler.wfile.write(data[offset : offset + piece])
            handler.wfile.flush()

    return step


def write(data):
    """Write ``data`` to the wire as it is: a status line that cannot be read is made with it."""
    data = data.encode("utf-8") if isinstance(data, str) else data

    def step(handler):
        handler.wfile.write(data)
        handler.wfile.flush()

    return step


def hang_up(handler):
    """Close the connection without answering."""
    handler.connection.shutdown(socket.SHUT_RDWR)
    handler.close()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.received.append(
            {
                "method": self.command,
                "path": self.path,
                "headers": {name.lower(): value for name, value in self.headers.items()},
                "body": json.loads(raw) if raw else None,
            }
        )
        try:
            if self.server.script:
                self.server.script.pop(0)(self)
            else:
                say({"error": {"code": "script-exhausted", "message": "no step left"}}, status=500)(self)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the caller gave up on this attempt: its deadline passed

    def log_message(self, format, *args):
        pass  # the tests keep their output to themselves


class FakeLlmServer:
    """A model endpoint bound to 127.0.0.1 on a free port when it is made.

    ``script`` is the list of steps, one per request in order; a step is a function that takes the
    handler and writes to it (``say``, ``trickle``, ``hang_up``). ``received`` is every request as
    it arrived: method, path, headers by lower-case name and the JSON body.
    """

    def __init__(self, *script):
        self.script = list(script)
        self.received = []
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.script = self.script
        self._server.received = self.received
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exception):
        self.close()

    def close(self):
        self._server.shutdown()
        self._server.server_close()


class ScriptedModel:
    """A ``Model`` that answers each call with the next item of ``answers``.

    An item is the body a provider sends with a 200, or the ``ModelError`` to raise (one without a
    record gets the record of the call). ``model`` and ``max_tokens`` are what it reports as sent,
    ``variant`` the effort a request without one asks for. Its records come from ``make_record``
    and its replies from ``read_reply``, the ones ``HttpModel`` uses.
    """

    def __init__(self, answers=(), *, model="scripted-model", max_tokens=DEFAULT_OUTPUT_LIMIT, variant=""):
        self.answers = list(answers)
        self.model = model
        self.max_tokens = max_tokens
        self.variant = variant
        self.requests = []  # every request as sent, the variant included

    def complete(self, request):
        sent = replace(request, variant=effective_variant(request, self.variant))
        if len(self.requests) == len(self.answers):
            raise AssertionError("ScriptedModel has no answer left")
        self.requests.append(sent)

        def record(error=None, **what):
            return make_record(
                sent,
                model=self.model,
                max_tokens=min(request.max_output_tokens, self.max_tokens),
                error=error,
                **what,
            )

        answer = self.answers[len(self.requests) - 1]
        if isinstance(answer, ModelError):
            raise (
                answer
                if answer.record is not None
                else ModelError(answer.code, answer.detail, record(answer))
            )
        try:
            text, response, reasoning_chars = read_reply(answer)
        except ReplyError as error:
            raise ModelError(
                error.code,
                error.detail,
                record(error, response=error.response, reasoning_chars=error.reasoning_chars),
            ) from None
        return ModelResponse(
            text, response["usage"], record(response=response, reasoning_chars=reasoning_chars)
        )
