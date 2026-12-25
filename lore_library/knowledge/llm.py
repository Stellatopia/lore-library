"""Model calls over an OpenAI-compatible HTTP endpoint: one narrow interface and its first implementation.

``Model.complete`` is all that compiling and asking need: one system message and one prompt go in,
the text without its reasoning comes out, and every call, successful or not, is one record the
caller appends to its own. ``HttpModel`` sends the request itself with the standard library, which
keeps a proxy out of the way and hands out the connection, so that a deadline can end an attempt
however slowly the peer answers. The key is read through ``credential.read_key`` before every
attempt; request headers are in no record.
"""

import http.client
import json
import os
import re
import shlex
import socket
import threading
import time
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import Protocol
from urllib.parse import urlsplit

from lore_library.knowledge.credential import read_key

MODEL_ENV = "LORE_LIBRARY_MODEL"
VARIANT_ENV = "LORE_LIBRARY_MODEL_VARIANT"
BASE_URL_ENV = "LORE_LIBRARY_LLM_BASE_URL"
TOKEN_COMMAND_ENV = "LORE_LIBRARY_TOKEN_COMMAND"
OUTPUT_LIMIT_ENV = "LORE_LIBRARY_MODEL_OUTPUT_LIMIT"
TIMEOUT_ENV = "LORE_LIBRARY_MODEL_TIMEOUT_S"

# The four codes are names only: the callers write them into ``failure_reason``.
UNAVAILABLE = "runtime-unavailable"
REJECTED = "runtime-rejected"
FAILED = "runtime-failed"
TOO_LARGE = "model-input-too-large"

VARIANTS = ("", "low")  # the reasoning effort a request or the environment may ask for
LOW = "low"
DEFAULT_OUTPUT_LIMIT = 16384
OUTPUT_CEILING = 32768
DEFAULT_TIMEOUT = 900  # seconds, for one attempt from the start of the connection
TIMEOUT_DIGITS = 9  # digits accepted in LORE_LIBRARY_MODEL_TIMEOUT_S
INPUT_LIMIT = 200_000  # characters of system and prompt together; more is not sent
RESPONSE_LIMIT = 8 * 1024 * 1024  # bytes read of one reply; more is ``runtime-failed``
RETRY_WAITS = (2, 4)  # seconds before the first and the second resend
ATTEMPTS = len(RETRY_WAITS) + 1
DETAIL_CHARS = 300  # characters of a reply that go into ``detail``
COMPLETION_PATH = "/chat/completions"
STOP = "stop"
CONTEXT_FINISH = "model_context_window_exceeded"  # the provider's own "prompt too long"
CONTEXT_CODE = "1261"  # Zhipu's business code for the same
THINK_START = "<think>"
THINK_END = "</think>"
KEY_MARK = "<密钥>"  # what the key is replaced by on the rare chance a reply echoes it

# Fields of the provider's ``usage`` -> the keys of the record. What the provider does not report
# stays None; nothing is made 0.
USAGE_FIELDS = (
    (("prompt_tokens",), "input_tokens"),
    (("completion_tokens",), "output_tokens"),
    (("completion_tokens_details", "reasoning_tokens"), "reasoning_tokens"),
    (("prompt_tokens_details", "cached_tokens"), "cached_tokens"),
)


@dataclass(frozen=True)
class ModelRequest:
    system: str
    prompt: str
    max_output_tokens: int
    variant: str = ""  # "" asks for the configured or the provider's default effort
    label: str = ""  # what the record calls the call, e.g. plan, write:<slug>, ask


@dataclass(frozen=True)
class ModelResponse:
    text: str  # the model's answer, without its reasoning
    usage: dict | None  # the five keys of ``make_record``; None when the provider reported none
    record: dict  # the record of the call, outcome ``ok``


class ModelError(Exception):
    """A call that gave no text.

    ``code`` is one of the four names; ``detail`` is one sentence for a person and carries no key;
    ``record`` is the record of the call, except from ``ModelSettings.from_env``, which runs before
    there is a request.
    """

    def __init__(self, code, detail, record=None):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.record = record


class Model(Protocol):
    def complete(self, request: ModelRequest) -> ModelResponse: ...


@dataclass(frozen=True)
class ModelSettings:
    model: str  # what is sent: the part of LORE_LIBRARY_MODEL after the slash
    variant: str  # "" or "low", from LORE_LIBRARY_MODEL_VARIANT
    base_url: str  # without trailing slashes
    token_command: tuple[str, ...]
    output_limit: int = DEFAULT_OUTPUT_LIMIT
    timeout_s: int = DEFAULT_TIMEOUT

    @classmethod
    def from_env(cls, env=None):
        """The settings from six variables of ``env``, ``os.environ`` by default.

        A variable that is missing or wrong raises ``ModelError`` before anything else this module
        reports: no key has been read and no request sent. ``code`` is ``runtime-unavailable``,
        ``detail`` names the variable and ``record`` is None.
        """
        env = os.environ if env is None else env
        model = env.get(MODEL_ENV, "").strip()
        provider, separator, name = model.partition("/")
        if not (separator and provider and name):
            raise _misconfigured(MODEL_ENV, "must be provider/model")
        if any(character.isspace() for character in model):  # as ``RuntimeSettings.model_ready``
            raise _misconfigured(MODEL_ENV, "must be provider/model without whitespace")
        base_url = env.get(BASE_URL_ENV, "").strip()
        if not _is_endpoint(base_url):
            raise _misconfigured(
                BASE_URL_ENV, "must be an http or https address without user, query or fragment"
            )
        command = env.get(TOKEN_COMMAND_ENV, "")
        if not command.strip():
            raise _misconfigured(TOKEN_COMMAND_ENV, "must name the command that prints the key")
        try:
            token_command = tuple(shlex.split(command))
        except ValueError:  # a quote is not closed
            raise _misconfigured(TOKEN_COMMAND_ENV, "is not a readable command") from None
        variant = env.get(VARIANT_ENV, "")
        if VARIANT_ENV in env and variant != LOW:
            raise _misconfigured(VARIANT_ENV, "must be low")
        output_limit = _limit(env, OUTPUT_LIMIT_ENV, DEFAULT_OUTPUT_LIMIT, len(str(OUTPUT_CEILING)))
        if output_limit is None or output_limit > OUTPUT_CEILING:
            raise _misconfigured(OUTPUT_LIMIT_ENV, f"must be an integer from 1 to {OUTPUT_CEILING}")
        timeout_s = _limit(env, TIMEOUT_ENV, DEFAULT_TIMEOUT, TIMEOUT_DIGITS)
        if timeout_s is None:
            raise _misconfigured(TIMEOUT_ENV, "must be an integer greater than 0")
        return cls(
            model=name,
            variant=variant,
            base_url=base_url.rstrip("/"),
            token_command=token_command,
            output_limit=output_limit,
            timeout_s=timeout_s,
        )


def _misconfigured(variable, rule):
    return ModelError(UNAVAILABLE, f"{variable} {rule}")


def _is_endpoint(address):
    """An http or https address with a host, without whitespace, user, query or fragment."""
    endpoint = _split(address)
    if endpoint is None:  # an address urlsplit cannot read, such as an unmatched "["
        return False
    try:
        port = endpoint.port
    except ValueError:
        return False
    return (
        not any(character.isspace() for character in address)
        and endpoint.scheme in {"http", "https"}
        and bool(endpoint.hostname)
        and endpoint.username is None
        and endpoint.password is None
        and not endpoint.query
        and not endpoint.fragment
        and (port is None or port > 0)
    )


def _split(address):
    """What ``urlsplit`` makes of an address, or None when it cannot read the address."""
    try:
        return urlsplit(address)
    except ValueError:
        return None


def _limit(env, variable, default, width):
    """The integer a variable names, ``default`` when it is not given; None when it is not one."""
    return default if env.get(variable) is None else _whole_number(env[variable], width)


def _whole_number(raw, width):
    """The value of ``raw`` when it is a decimal integer above 0 with at most ``width`` digits, else None.

    Leading zeros are dropped before the length is looked at and the number is converted only
    once it is short enough; ``RuntimeSettings.from_env`` reads the output limit the same way.
    """
    if raw is None or re.fullmatch(r"[0-9]+", raw) is None:
        return None
    digits = raw.lstrip("0")
    if not digits or len(digits) > width:
        return None
    return int(digits)


def effective_variant(request, default=""):
    """The reasoning effort a request asks for: its own, else the configured one.

    A ``variant`` other than "" and "low" is a mistake of the caller: ``ValueError`` is raised
    before anything is sent and there is no record.
    """
    if request.variant not in VARIANTS:
        raise ValueError(f"variant must be one of {VARIANTS}, not {request.variant!r}")
    return request.variant or default


def make_record(
    request,
    *,
    model,
    max_tokens,
    response=None,
    error=None,
    reasoning_chars=0,
    elapsed_ms=0,
    attempts=0,
    attempt_log=(),
):
    """The one record of a call, written alike by every Model.

    ``model`` and ``max_tokens`` are the values that were sent. ``response`` is the record's
    ``response`` and is left out when no readable reply arrived. ``error`` is the ``ModelError``
    of a failed call and is left out of a successful one. ``reasoning_chars`` counts the reasoning,
    which is not recorded. ``elapsed_ms`` covers the whole call, the waits before a resend included;
    ``attempts`` counts the requests actually sent and ``attempt_log`` has one row for each.
    Request headers are nowhere in it.
    """
    record = {
        "label": request.label,
        "outcome": "failed" if error is not None else "ok",
        "request": {
            "model": model,
            "reasoning_effort": request.variant or None,
            "max_tokens": max_tokens,
            "system": request.system,
            "prompt": request.prompt,
        },
    }
    if response is not None:
        record["response"] = response
    if error is not None:
        record["error"] = {"code": error.code, "detail": error.detail}
    record["reasoning_chars"] = reasoning_chars
    record["elapsed_ms"] = elapsed_ms
    record["attempts"] = attempts
    record["attempt_log"] = [dict(row) for row in attempt_log]
    return record


class ReplyError(ModelError):
    """A reply arrived and cannot be used; raised by ``read_reply``, before a record exists.

    ``response`` and ``reasoning_chars`` are what the record of the failed call still carries.
    """

    def __init__(self, code, detail, response=None, reasoning_chars=0):
        super().__init__(code, detail)
        self.response = response
        self.reasoning_chars = reasoning_chars


def read_reply(raw, status=200, *, key=None):
    """The body of a successful reply -> (the text without the reasoning, the record's ``response``,
    the number of characters of the reasoning).

    ``raw`` is the body as it arrived and ``status`` its HTTP status. ``key`` is the key the request
    carried: should the body be one that cannot be read and echo it, ``detail`` does not. A reply
    that cannot be used raises ``ReplyError``: only a ``stop`` with text left after the reasoning is
    a success.
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ReplyError(FAILED, _unusable(status, "the reply is not UTF-8", raw, key)) from None
    try:
        reply = json.loads(text)
    except ValueError:
        raise ReplyError(FAILED, _unusable(status, "the reply is not JSON", text, key)) from None
    choices = reply.get("choices") if isinstance(reply, dict) else None
    first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
    message = first.get("message") if first is not None else None
    if not isinstance(message, dict):
        raise ReplyError(FAILED, _unusable(status, "the reply has no choices", text, key)) from None
    content = message.get("content")
    text, shown, reasoning_chars, closed = _without_reasoning(
        content if isinstance(content, str) else "", message
    )
    finish = first.get("finish_reason")
    response = {
        "content": shown,
        "finish_reason": finish,
        "model": reply.get("model"),
        "usage": _usage(reply.get("usage")),
    }
    if finish == CONTEXT_FINISH:
        raise ReplyError(TOO_LARGE, f"finish_reason is '{finish}'", response, reasoning_chars)
    if finish != STOP:
        raise ReplyError(FAILED, f"finish_reason is '{finish}'", response, reasoning_chars)
    if not closed:
        raise ReplyError(FAILED, f"the reasoning in content has no {THINK_END}", response, reasoning_chars)
    if not text.strip():
        raise ReplyError(FAILED, "content is empty", response, reasoning_chars)
    return text, response, reasoning_chars


def _unusable(status, what, shown, key=None):
    """``detail`` of a reply whose body cannot be read: which kind of unusable reply it is, then the
    first 300 characters of the body. A reply that is not 2xx also carries its status."""
    detail = f"{what}: {_opening(shown, key)}"
    return detail if 200 <= status < 300 else f"HTTP {status}: {detail}"


def _opening(shown, key=None):
    """The first 300 characters of a reply's body, with the key replaced should the peer have echoed
    the request it refused. ``shown`` is text or the bytes as they arrived."""
    if isinstance(shown, bytes):
        shown = shown.decode("utf-8", errors="replace")
    if key:
        shown = shown.replace(key, KEY_MARK)
    return shown[:DETAIL_CHARS]


def _without_reasoning(content, message):
    """The reply's ``content`` -> (the text, the ``content`` of the record, characters of the
    reasoning, whether the reasoning ended).

    The reasoning is in ``content`` when that begins with ``<think>``: everything up to and
    including the first ``</think>``. Otherwise it is in the separate field ``reasoning_content``,
    or ``reasoning``; one that holds whitespace only counts as none. The text is the content without
    the whitespace at its beginning and, when the reasoning is in it, without the whitespace that
    follows the reasoning; nothing else is taken off, not even at the end. The recorded content is
    the reply's with nothing done to it but the ``<think>…</think>`` cut out, so it begins and ends
    with the whitespace the reply came with and is not always the text; a separate reasoning field
    is not part of it.
    """
    bare = content.lstrip()
    if not bare.startswith(THINK_START):
        reasoning_field = next(
            (message[name] for name in ("reasoning_content", "reasoning") if _has_text(message.get(name))),
            None,
        )
        return bare, content, len(reasoning_field) if reasoning_field else 0, True
    start = len(content) - len(bare)
    end = bare.find(THINK_END)
    if end < 0:
        return "", "", len(bare), False
    cut = start + end + len(THINK_END)
    return content[cut:].lstrip(), content[:start] + content[cut:], cut - start, True


def _has_text(value):
    return isinstance(value, str) and bool(value.strip())


def _usage(reported):
    """The provider's ``usage`` -> the five keys of the record, or None when none was reported."""
    if not isinstance(reported, dict):
        return None
    usage = {}
    for path, key in USAGE_FIELDS:
        value = reported
        for name in path:
            value = value.get(name) if isinstance(value, dict) else None
        usage[key] = value if type(value) is int else None
    usage["source"] = "provider"
    return usage


@dataclass(frozen=True)
class _Outcome:
    """What came of one attempt. ``code`` is None when the attempt gave a usable reply."""

    code: str | None = None
    detail: str = ""
    text: str = ""  # the text of a usable reply, without its reasoning and without leading whitespace
    response: dict | None = None  # the record's ``response``, when a readable reply arrived
    reasoning_chars: int = 0
    retry: bool = False  # whether the same request is to be sent again
    status: int | None = None
    provider_code: str | None = None
    elapsed_ms: int = 0


class _CutOff:
    """Ends an attempt when its time is up, by shutting the connection's socket down.

    A socket's timeout bounds one socket operation only: a peer that sends a byte at a time can
    drag an attempt out for as long as it likes while the status line, the headers or the body are
    waited for. So a timer starts with the connection and shuts the socket down from another
    thread; the read then fails the way a lost connection does, and ``expired`` tells the two apart.

    The socket is kept here and the timer is not tied to ``close()``: for a reply that ends the
    connection, http.client closes the connection object once the headers are read and hands the
    socket to the response, before the body arrives.
    """

    def __init__(self, *args, timeout, **kwargs):
        super().__init__(*args, timeout=timeout, **kwargs)
        self._timeout_s = timeout
        self._timer = None
        self._socket = None
        self.expired = False

    def connect(self):
        timer = threading.Timer(self._timeout_s, self._on_deadline)
        timer.daemon = True
        timer.start()
        try:
            super().connect()
            self._socket = self.sock
            if self.expired:  # the time passed while the host name was resolved
                raise TimeoutError
        except BaseException:
            timer.cancel()
            raise
        self._timer = timer

    def end_deadline(self):
        """Call when the attempt is over, whatever came of it."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _on_deadline(self):
        self.expired = True
        # Until ``connect()`` has returned, the socket is the connection's own: during a TLS
        # handshake it is the plain one the secure one is wrapped over, and it shuts down as well.
        target = self._socket if self._socket is not None else self.sock
        if target is not None:
            with suppress(OSError):
                target.shutdown(socket.SHUT_RDWR)


class _HTTPConnection(_CutOff, http.client.HTTPConnection): ...


class _HTTPSConnection(_CutOff, http.client.HTTPSConnection): ...


class HttpModel:
    """The model of ``settings``, called over HTTP with the standard library and through no proxy.

    ``sleep`` is the wait before a resend, ``time.sleep`` unless a test replaces it. The lock that
    lets one call run at a time belongs to the service; an ``HttpModel`` holds none.
    """

    def __init__(self, settings: ModelSettings, *, sleep=time.sleep):
        self.settings = settings
        self._sleep = sleep

    @classmethod
    def from_env(cls, env=None):
        """The model configured in ``env``, ``os.environ`` by default."""
        return cls(ModelSettings.from_env(env))

    def complete(self, request: ModelRequest):
        sent = replace(request, variant=effective_variant(request, self.settings.variant))
        model = self.settings.model
        max_tokens = min(request.max_output_tokens, self.settings.output_limit)
        started = time.monotonic()
        attempt_log = []

        def record(error=None, **what):
            return make_record(
                sent,
                model=model,
                max_tokens=max_tokens,
                error=error,
                elapsed_ms=_elapsed_ms(started),
                attempts=len(attempt_log),
                attempt_log=attempt_log,
                **what,
            )

        def failed(code, detail, **what):
            """The error of a call that failed, carrying the record of the call."""
            error = ModelError(code, detail)
            return ModelError(code, detail, record(error, **what))

        if len(request.system) + len(request.prompt) > INPUT_LIMIT:
            raise failed(TOO_LARGE, f"system and prompt together are longer than {INPUT_LIMIT} characters")
        for n in range(1, ATTEMPTS + 1):
            try:
                key = read_key(self.settings.token_command)
            except ModelError as error:  # read_key raises without a record
                raise failed(error.code, error.detail) from None
            outcome = self._send(sent, key, max_tokens)
            attempt_log.append(
                {
                    "n": n,
                    "result": outcome.code or "ok",
                    "status": outcome.status,
                    "provider_code": outcome.provider_code,
                    "elapsed_ms": outcome.elapsed_ms,
                }
            )
            if outcome.code is None:
                return ModelResponse(
                    outcome.text,
                    outcome.response["usage"],
                    record(response=outcome.response, reasoning_chars=outcome.reasoning_chars),
                )
            if not outcome.retry or n == ATTEMPTS:
                raise failed(
                    outcome.code,
                    outcome.detail,
                    response=outcome.response,
                    reasoning_chars=outcome.reasoning_chars,
                )
            self._sleep(RETRY_WAITS[n - 1])

    def _send(self, request, key, max_tokens):
        """One attempt. The result says what came of it; only a fault of the program itself raises."""
        begun = time.monotonic()
        settings = self.settings
        address = urlsplit(settings.base_url)
        connection = (_HTTPSConnection if address.scheme == "https" else _HTTPConnection)(
            address.hostname, address.port, timeout=settings.timeout_s
        )
        body = json.dumps(_payload(request, settings.model, max_tokens)).encode("utf-8")
        try:
            connection.request("POST", address.path + COMPLETION_PATH, body=body, headers=_headers(body, key))
            reply = connection.getresponse()
            raw = reply.read(RESPONSE_LIMIT + 1)
            if len(raw) > RESPONSE_LIMIT:  # not read past the limit, whatever more the reply announced
                pass
            elif reply.length:  # the connection ended before the bytes the reply announced: http.client
                raise http.client.IncompleteRead(raw, reply.length)  # does not raise for a bounded read
        except (OSError, http.client.HTTPException) as error:
            code, detail, retry = _lost(connection, error, settings.timeout_s)
            return _Outcome(code=code, detail=detail, retry=retry, elapsed_ms=_elapsed_ms(begun))
        finally:
            connection.end_deadline()
            connection.close()
        elapsed_ms = _elapsed_ms(begun)
        if connection.expired:  # the read may end as a hang-up does, without an exception
            return _timed_out(settings.timeout_s, elapsed_ms)
        if len(raw) > RESPONSE_LIMIT:
            return _too_large(reply, raw, key, elapsed_ms)
        if not 200 <= reply.status < 300:
            return _refused(reply.status, raw, key, elapsed_ms)
        provider_code = _provider_code(raw.decode("utf-8", errors="replace"))  # whatever the status
        try:
            text, response, reasoning_chars = read_reply(raw, reply.status, key=key)
        except ReplyError as error:
            return _Outcome(
                code=error.code,
                detail=error.detail,
                response=error.response,
                reasoning_chars=error.reasoning_chars,
                status=reply.status,
                provider_code=provider_code,
                elapsed_ms=elapsed_ms,
            )
        return _Outcome(
            text=text,
            response=response,
            reasoning_chars=reasoning_chars,
            status=reply.status,
            provider_code=provider_code,
            elapsed_ms=elapsed_ms,
        )


def _headers(body, key):
    """The request headers. There is no User-Agent: the standard library sends none."""
    return {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Content-Length": str(len(body)),
    }


def _payload(request, model, max_tokens):
    """The JSON body that is sent. ``reasoning_effort`` is there only when the effort is low."""
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": request.system},
            {"role": "user", "content": request.prompt},
        ],
        "max_tokens": max_tokens,
        "temperature": 0.1,
    }
    if request.variant == LOW:
        payload["reasoning_effort"] = LOW
    return payload


def _timed_out(timeout_s, elapsed_ms=0):
    """The outcome of an attempt that ran out of time. It is not resent."""
    return _Outcome(code=UNAVAILABLE, detail=f"timed out after {timeout_s} s", elapsed_ms=elapsed_ms)


def _lost(connection, error, timeout_s):
    """(code, detail, resend?) of an attempt that raised while connecting, sending or reading."""
    if connection.expired or isinstance(error, TimeoutError):
        return UNAVAILABLE, f"timed out after {timeout_s} s", False
    described = _describe(error)
    if isinstance(error, (ConnectionError, http.client.IncompleteRead)):
        return UNAVAILABLE, f"the connection was lost before the reply was complete ({described})", True
    if isinstance(error, http.client.HTTPException):
        return FAILED, f"the reply is malformed ({described})", False
    return UNAVAILABLE, f"the request could not be completed ({described})", True


def _describe(error):
    """An exception for ``detail``: its class and the first 300 characters of its text."""
    text = str(error).strip()
    return type(error).__name__ + (f": {text[:DETAIL_CHARS]}" if text else "")


def _too_large(reply, raw, key, elapsed_ms):
    """The outcome of a reply over the limit: it is not read to the end and it is not resent, whatever
    its status."""
    announced = reply.getheader("Content-Length")
    length = f" (Content-Length: {announced})" if announced is not None else ""
    return _Outcome(
        code=FAILED,
        detail=(
            f"HTTP {reply.status}: the reply is over 8 MiB and was not read to the end{length}; "
            f"start: {_opening(raw, key)}"
        ),
        status=reply.status,
        elapsed_ms=elapsed_ms,
    )


def _refused(status, raw, key, elapsed_ms):
    """The outcome of a reply whose status is not 2xx."""
    text = raw.decode("utf-8", errors="replace")
    provider_code = _provider_code(text)
    detail = f"HTTP {status}"
    if text.strip():  # the business code is in attempt_log's provider_code, not written here again
        detail += f": {_opening(text, key)}"
    if status == 429 or status >= 500:  # a 429 is retried like a 5xx: at most six seconds more
        code, retry = UNAVAILABLE, True
    elif status == 400 and provider_code == CONTEXT_CODE:
        code, retry = TOO_LARGE, False
    else:  # any other 4xx, and a 3xx: the redirect is not followed
        code, retry = REJECTED, False
    return _Outcome(
        code=code,
        detail=detail,
        retry=retry,
        status=status,
        provider_code=provider_code,
        elapsed_ms=elapsed_ms,
    )


def _provider_code(text):
    """The business code in the body's ``error.code``, as a string, or None."""
    try:
        body = json.loads(text)
    except ValueError:
        return None
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) and code.strip() else str(code) if isinstance(code, int) else None


def _elapsed_ms(started):
    return int((time.monotonic() - started) * 1000)
