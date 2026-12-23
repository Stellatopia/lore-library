"""What ``HttpModel`` sends, what it returns and how it reports, resends and records a call. The
model is the loopback endpoint of ``fake_llm``; no real model is called."""

import json
import shlex
import time
import traceback

import pytest
from fake_llm import FakeLlmServer, hang_up, say, trickle, write
from llm_harness import FAKE_KEY, closed_port, env_for, model_for

from lore_library.knowledge import llm
from lore_library.knowledge.llm import FAILED, REJECTED, TOO_LARGE, UNAVAILABLE, ModelError, ModelRequest

ASK = ModelRequest(
    system="You compile a policy.",
    prompt="Write about attendance.",
    max_output_tokens=16000,
    label="write:attendance-policy",
)
STATUS_LINE = b"HTTP/1.1 200 OK\r\n"
HEADERS = STATUS_LINE + b"Content-Type: application/json\r\n\r\n"
NO_SLEEP = lambda seconds: None  # noqa: E731  the wait before a resend, not waited


def reply(content="考勤制度", finish="stop", *, message=None, **extra):
    """The body of a reply with one choice."""
    return {
        "choices": [{"message": {"content": content, **(message or {})}, "finish_reason": finish}],
        "model": "glm-5.4",
        **extra,
    }


def refusal(error, status):
    """A step that answers ``status`` with the provider's error object."""
    return say({"error": error}, status=status)


@pytest.fixture
def server():
    with FakeLlmServer() as started:
        yield started


@pytest.fixture
def waits():
    """The waits before a resend, recorded instead of slept."""
    slept = []
    return slept, slept.append


@pytest.fixture
def counting_command(tmp_path):
    """A credential command that prints the fake key and notes in a file that it ran."""

    def make():
        log = tmp_path / "reads"
        script = tmp_path / "token"
        script.write_text(f"#!/bin/sh\necho read >> {log}\nprintf %s {shlex.quote(FAKE_KEY)}\n")
        script.chmod(0o755)
        return {"LORE_LIBRARY_TOKEN_COMMAND": str(script)}, log

    return make


def fails(model, request=ASK):
    """The ``ModelError`` of a call that fails."""
    with pytest.raises(ModelError) as raised:
        model.complete(request)
    return raised.value


# -- the main path -------------------------------------------------------------------


def test_the_request_is_what_the_design_names(server):
    model_for(server, say(reply())).complete(ASK)

    [request] = server.received
    assert request["method"] == "POST"
    assert request["path"] == "/v1/chat/completions"
    assert request["headers"]["authorization"] == f"Bearer {FAKE_KEY}"
    assert request["headers"]["content-type"] == "application/json"
    assert "user-agent" not in request["headers"]
    assert request["body"] == {
        "model": "glm-5.4",
        "messages": [
            {"role": "system", "content": "You compile a policy."},
            {"role": "user", "content": "Write about attendance."},
        ],
        "max_tokens": 16000,
        "temperature": 0.1,
    }


def test_a_trailing_slash_on_the_address_makes_the_same_path(server):
    model = model_for(
        server, say(reply()), env=env_for(server, LORE_LIBRARY_LLM_BASE_URL=server.base_url + "/v1/")
    )
    model.complete(ASK)
    assert server.received[0]["path"] == "/v1/chat/completions"


@pytest.mark.parametrize(
    "variant, setting, sent",
    [("", None, None), ("low", None, "low"), ("", "low", "low"), ("low", "low", "low")],
)
def test_the_reasoning_effort_is_the_one_asked_for(server, variant, setting, sent):
    model = model_for(server, say(reply()), env=env_for(server, LORE_LIBRARY_MODEL_VARIANT=setting))
    model.complete(ModelRequest(ASK.system, ASK.prompt, 16000, variant))
    body = server.received[0]["body"]
    assert body.get("reasoning_effort") == sent
    assert ("reasoning_effort" in body) == (sent == "low")


@pytest.mark.parametrize(
    "asked, limit, sent",
    [
        (16000, None, 16000),
        (16384, None, 16384),
        (32768, None, 16384),
        (40000, None, 16384),
        (500, None, 500),
        (9000, "8000", 8000),
        (9000, "32768", 9000),
        (32768, "32768", 32768),
        (40000, "32768", 32768),
    ],
)
def test_max_tokens_is_the_lesser_of_the_request_and_the_limit(server, asked, limit, sent):
    model = model_for(server, say(reply()), env=env_for(server, LORE_LIBRARY_MODEL_OUTPUT_LIMIT=limit))
    model.complete(ModelRequest(ASK.system, ASK.prompt, asked))
    assert server.received[0]["body"]["max_tokens"] == sent


def test_a_successful_call_is_one_record(server):
    usage = {
        "prompt_tokens": 18342,
        "completion_tokens": 2140,
        "completion_tokens_details": {"reasoning_tokens": 120},
        "prompt_tokens_details": {"cached_tokens": 40},
    }
    model = model_for(
        server,
        say(reply('{"title": "考勤"}', usage=usage)),
        env=env_for(server, LORE_LIBRARY_MODEL_VARIANT="low"),
    )
    response = model.complete(ASK)

    assert response.text == '{"title": "考勤"}'
    assert response.usage == {
        "input_tokens": 18342,
        "output_tokens": 2140,
        "reasoning_tokens": 120,
        "cached_tokens": 40,
        "source": "provider",
    }
    record = response.record
    assert list(record) == [
        "label",
        "outcome",
        "request",
        "response",
        "reasoning_chars",
        "elapsed_ms",
        "attempts",
        "attempt_log",
    ]
    assert record == {
        "label": "write:attendance-policy",
        "outcome": "ok",
        "request": {
            "model": "glm-5.4",
            "reasoning_effort": "low",
            "max_tokens": 16000,
            "system": "You compile a policy.",
            "prompt": "Write about attendance.",
        },
        "response": {
            "content": '{"title": "考勤"}',
            "finish_reason": "stop",
            "model": "glm-5.4",
            "usage": response.usage,
        },
        "reasoning_chars": 0,
        "elapsed_ms": record["elapsed_ms"],
        "attempts": 1,
        "attempt_log": [
            {
                "n": 1,
                "result": "ok",
                "status": 200,
                "provider_code": None,
                "elapsed_ms": record["attempt_log"][0]["elapsed_ms"],
            }
        ],
    }
    assert isinstance(record["elapsed_ms"], int)
    assert FAKE_KEY not in json.dumps(record)


@pytest.mark.parametrize(
    "content, recorded, reasoning_chars",
    [
        (" \nanswer", " \nanswer", 0),  # the reply begins with whitespace
        ("<think>r</think>\n answer", "\n answer", 16),  # whitespace follows the reasoning
    ],
    ids=["leading-whitespace", "after-the-reasoning"],
)
def test_the_text_begins_with_the_answer_while_the_record_keeps_the_whitespace(
    server, content, recorded, reasoning_chars
):
    response = model_for(server, say(reply(content))).complete(ASK)
    assert response.text == "answer"
    assert response.record["response"]["content"] == recorded
    assert response.text != response.record["response"]["content"]
    assert response.record["reasoning_chars"] == reasoning_chars


# -- the four kinds of error ---------------------------------------------------------


@pytest.mark.parametrize("finish", ["length", "sensitive", "tool_calls", "network_error"])
def test_any_other_finish_reason_is_a_failure_that_is_not_resent(server, finish):
    model = model_for(server, say(reply("The policy", finish)), sleep=NO_SLEEP)
    error = fails(model)
    assert (error.code, error.detail) == (FAILED, f"finish_reason is '{finish}'")
    assert error.record["response"]["finish_reason"] == finish
    assert (error.record["attempts"], len(server.received)) == (1, 1)


@pytest.mark.parametrize(
    "step, what",
    [
        (say(b'{"choices": [\xff\xfe]}'), "the reply is not UTF-8"),
        (write(b"NOT HTTP\r\n\r\n"), "the reply is malformed (BadStatusLine: NOT HTTP)"),
        (say("<html>gateway</html>", content_type="text/html"), "the reply is not JSON"),
        (say({"error": {"code": "1301", "message": "no choice here"}}), "the reply has no choices"),
    ],
)
def test_a_reply_that_cannot_be_read_fails_once(server, step, what):
    model = model_for(server, step, sleep=NO_SLEEP)
    error = fails(model)
    assert error.code == FAILED
    assert what in error.detail
    assert FAKE_KEY not in error.detail
    assert (error.record["attempts"], len(server.received)) == (1, 1)
    assert "response" not in error.record


def test_an_empty_content_is_a_failure(server):
    error = fails(model_for(server, say(reply(" \n")), sleep=NO_SLEEP))
    assert (error.code, error.detail) == (FAILED, "content is empty")
    assert error.record["response"]["content"] == " \n"  # the content as it came: nothing is stripped


def test_a_4xx_is_rejected_with_what_the_provider_said(server):
    provider = {"code": "1211", "message": "no such model"}
    model = model_for(server, refusal(provider, 404), sleep=NO_SLEEP)
    error = fails(model)
    assert error.code == REJECTED
    assert error.detail == "HTTP 404: " + json.dumps({"error": provider})
    row = error.record["attempt_log"]
    assert len(row) == 1
    assert {key: row[0][key] for key in ("n", "result", "status", "provider_code")} == {
        "n": 1,
        "result": REJECTED,
        "status": 404,
        "provider_code": "1211",
    }


def test_a_302_is_rejected_and_the_redirect_is_not_followed(server):
    def elsewhere(handler):
        port = handler.server.server_address[1]
        say("", status=302, headers=[("Location", f"http://127.0.0.1:{port}/elsewhere")])(handler)

    error = fails(model_for(server, elsewhere, sleep=NO_SLEEP))
    assert (error.code, error.detail) == (REJECTED, "HTTP 302")
    assert [request["path"] for request in server.received] == ["/v1/chat/completions"]


@pytest.mark.parametrize("size, sent", [(200_000, True), (200_001, False)])
def test_the_input_limit_counts_system_and_prompt_together(server, counting_command, size, sent):
    setting, log = counting_command()
    model = model_for(server, say(reply()), env=env_for(server, **setting))
    request = ModelRequest("s" * 10, "p" * (size - 10), 100)
    if sent:
        assert model.complete(request).text == "考勤制度"
        return
    error = fails(model, request)
    assert error.code == TOO_LARGE
    assert error.record == {
        "label": "",
        "outcome": "failed",
        "request": {
            "model": "glm-5.4",
            "reasoning_effort": None,
            "max_tokens": 100,
            "system": request.system,
            "prompt": request.prompt,
        },
        "error": {"code": TOO_LARGE, "detail": error.detail},
        "reasoning_chars": 0,
        "elapsed_ms": error.record["elapsed_ms"],
        "attempts": 0,
        "attempt_log": [],
    }
    assert server.received == [] and not log.exists()


def test_the_providers_own_prompt_too_long_is_named_so(server):
    by_finish = fails(model_for(server, say(reply("", "model_context_window_exceeded")), sleep=NO_SLEEP))
    by_code = fails(
        model_for(server, refusal({"code": "1261", "message": "Prompt 超长"}, 400), sleep=NO_SLEEP)
    )
    assert by_finish.code == by_code.code == TOO_LARGE
    assert by_finish.detail == "finish_reason is 'model_context_window_exceeded'"
    assert by_code.detail.startswith("HTTP 400:")
    assert by_finish.record["attempts"] == by_code.record["attempts"] == 1


# -- resends -------------------------------------------------------------------------


def test_two_failures_then_a_reply_make_three_attempts(server, waits):
    slept, sleep = waits
    model = model_for(
        server,
        say("", status=500),
        refusal({"code": "1302", "message": "slow down"}, 429),
        say(reply("third")),
        sleep=sleep,
    )
    response = model.complete(ASK)

    assert response.text == "third"
    assert slept == [2, 4]
    record = response.record
    assert record["attempts"] == 3
    assert [(row["n"], row["result"], row["status"]) for row in record["attempt_log"]] == [
        (1, UNAVAILABLE, 500),
        (2, UNAVAILABLE, 429),
        (3, "ok", 200),
    ]
    assert record["attempt_log"][1]["provider_code"] == "1302"
    assert record["elapsed_ms"] >= sum(row["elapsed_ms"] for row in record["attempt_log"])


def test_three_failures_are_the_end(server, waits):
    slept, sleep = waits
    model = model_for(server, *([say("", status=503)] * 3), sleep=sleep)
    error = fails(model)
    assert (error.code, error.record["attempts"], slept) == (UNAVAILABLE, 3, [2, 4])
    assert error.detail == "HTTP 503"
    assert "response" not in error.record


@pytest.mark.parametrize(
    "step, detail",
    [
        (hang_up, "the connection was lost before the reply was complete (RemoteDisconnected)"),
        (write(STATUS_LINE + b"Content-Length: 5\r\n\r\n{}"), "the connection was lost"),
    ],
    ids=["no-reply", "cut-short"],
)
def test_a_connection_lost_before_the_reply_is_complete_is_resent(server, waits, step, detail):
    slept, sleep = waits
    model = model_for(server, step, say(reply("second")), sleep=sleep)
    record = model.complete(ASK).record
    assert record["attempts"] == 2 and slept == [2]
    assert record["attempt_log"][0]["result"] == UNAVAILABLE
    assert record["attempt_log"][1]["result"] == "ok"


def test_a_refused_connection_is_resent_to_the_end(waits):
    slept, sleep = waits
    address = f"http://127.0.0.1:{closed_port()}/v1"
    error = fails(model_for(env=env_for(LORE_LIBRARY_LLM_BASE_URL=address), sleep=sleep))
    assert (error.code, error.record["attempts"], slept) == (UNAVAILABLE, 3, [2, 4])
    assert "ConnectionRefusedError" in error.detail


@pytest.mark.parametrize(
    "step",
    [
        trickle(HEADERS + b"x" * 200, fast=len(HEADERS), piece=16),  # the body arrives slowly
        trickle(STATUS_LINE + b"\r\n" + b"{}", piece=3),  # the status line arrives slowly
        trickle(STATUS_LINE + b"X-Pad: " + b"a" * 80 + b"\r\n\r\n{}", fast=len(STATUS_LINE), piece=16),
    ],
    ids=["body", "status-line", "headers"],
)
def test_the_deadline_covers_a_peer_that_trickles(server, waits, step):
    slept, sleep = waits
    model = model_for(server, step, sleep=sleep, env=env_for(server, LORE_LIBRARY_MODEL_TIMEOUT_S="1"))
    started = time.monotonic()
    error = fails(model)
    assert time.monotonic() - started < 2
    assert (error.code, error.detail) == (UNAVAILABLE, "timed out after 1 s")
    assert (error.record["attempts"], slept, len(server.received)) == (1, [], 1)


# -- what a reply may not exceed ------------------------------------------------------


@pytest.mark.parametrize(
    "size",
    [llm.RESPONSE_LIMIT + 1, llm.RESPONSE_LIMIT + 2, llm.RESPONSE_LIMIT + 2**20],
    ids=["one-byte-over", "two-bytes-over", "a-mib-over"],
)
def test_a_reply_over_8_mib_fails(server, waits, size):
    """The reply is not read past the limit and is not resent, however much more was announced."""
    slept, sleep = waits
    step = say(b"x" * size)
    error = fails(model_for(server, step, sleep=sleep))
    assert error.code == FAILED
    assert error.detail == (
        f"HTTP 200: the reply is over 8 MiB and was not read to the end (Content-Length: {size}); "
        f"start: {'x' * 300}"
    )
    assert (error.record["attempts"], slept, len(server.received)) == (1, [], 1)
    assert "response" not in error.record


def test_a_reply_over_8_mib_names_the_status_and_only_a_content_length_that_came(server, waits):
    """A reply that is refused and announces no length is still over the limit, and still not resent."""
    slept, sleep = waits
    body = b"y" * (llm.RESPONSE_LIMIT + 1)
    step = write(STATUS_LINE.replace(b"200 OK", b"500 Oops") + b"\r\n" + body)
    error = fails(model_for(server, step, sleep=sleep))
    assert (error.code, error.detail) == (
        FAILED,
        f"HTTP 500: the reply is over 8 MiB and was not read to the end; start: {'y' * 300}",
    )
    assert (error.record["attempts"], slept, len(server.received)) == (1, [], 1)
    assert "response" not in error.record


def test_two_server_failures_then_a_reply_make_three_attempts(server, waits):
    slept, sleep = waits
    model = model_for(server, say("", status=500), say("", status=503), say(reply("third")), sleep=sleep)
    response = model.complete(ASK)

    assert response.text == "third"
    assert slept == [2, 4]
    record = response.record
    assert record["attempts"] == 3
    assert [(row["n"], row["result"], row["status"]) for row in record["attempt_log"]] == [
        (1, UNAVAILABLE, 500),
        (2, UNAVAILABLE, 503),
        (3, "ok", 200),
    ]
    assert record["elapsed_ms"] >= sum(row["elapsed_ms"] for row in record["attempt_log"])


def test_a_200_without_choices_says_what_came(server):
    error = fails(model_for(server, say({"error": {"code": "1301", "message": "empty"}}), sleep=NO_SLEEP))
    assert error.detail == 'the reply has no choices: {"error": {"code": "1301", "message": "empty"}}'


@pytest.mark.parametrize("outcome", ["failed", "ok"], ids=["without-choices", "a-success"])
def test_the_business_code_of_a_200_reply_is_in_the_attempt_log(server, outcome):
    """The business code is recorded whatever the status: a 200 that carries one is no exception."""
    if outcome == "failed":
        step = say({"error": {"code": "1301", "message": "empty"}})
    else:
        step = say(reply("考勤制度", error={"code": "1301", "message": "all the same"}))
    model = model_for(server, step, sleep=NO_SLEEP)
    if outcome == "failed":
        record = fails(model).record
    else:
        record = model.complete(ASK).record
    [row] = record["attempt_log"]
    assert (row["status"], row["provider_code"]) == (200, "1301")
    assert (record["attempts"], len(server.received)) == (1, 1)


# -- the record of a failed call -----------------------------------------------------


def test_a_failed_call_is_one_record(server):
    step = say(
        reply("The attendance policy", "length", message={"reasoning_content": "r" * 8120}, usage=None)
    )
    error = fails(model_for(server, step, sleep=NO_SLEEP))
    record = error.record
    assert list(record) == [
        "label",
        "outcome",
        "request",
        "response",
        "error",
        "reasoning_chars",
        "elapsed_ms",
        "attempts",
        "attempt_log",
    ]
    assert record == {
        "label": "write:attendance-policy",
        "outcome": "failed",
        "request": {
            "model": "glm-5.4",
            "reasoning_effort": None,
            "max_tokens": 16000,
            "system": "You compile a policy.",
            "prompt": "Write about attendance.",
        },
        "response": {
            "content": "The attendance policy",
            "finish_reason": "length",
            "model": "glm-5.4",
            "usage": None,
        },
        "error": {"code": FAILED, "detail": "finish_reason is 'length'"},
        "reasoning_chars": 8120,
        "elapsed_ms": record["elapsed_ms"],
        "attempts": 1,
        "attempt_log": [
            {
                "n": 1,
                "result": FAILED,
                "status": 200,
                "provider_code": None,
                "elapsed_ms": record["attempt_log"][0]["elapsed_ms"],
            }
        ],
    }


def test_a_resent_call_that_fails_is_one_record(server, waits):
    _, sleep = waits
    busy = '{"error":{"code":"1316","message":"too busy"}}'
    model = model_for(server, *([say(busy, status=429)] * 3), sleep=sleep)
    error = fails(model, ModelRequest(ASK.system, ASK.prompt, 16000, label="plan"))
    record = error.record
    assert (error.code, error.detail) == (UNAVAILABLE, f"HTTP 429: {busy}")
    assert list(record) == [
        "label",
        "outcome",
        "request",
        "error",
        "reasoning_chars",
        "elapsed_ms",
        "attempts",
        "attempt_log",
    ]
    rows = record["attempt_log"]
    assert [(row["n"], row["result"], row["status"], row["provider_code"]) for row in rows] == [
        (1, UNAVAILABLE, 429, "1316"),
        (2, UNAVAILABLE, 429, "1316"),
        (3, UNAVAILABLE, 429, "1316"),
    ]
    assert all(isinstance(row["elapsed_ms"], int) for row in rows)
    assert record["error"] == {"code": error.code, "detail": error.detail}
    assert record["attempts"] == 3 and record["reasoning_chars"] == 0
    assert record["request"]["reasoning_effort"] is None


# -- the key ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command, detail",
    [
        ("/bin/false", "credential command failed"),
        ("/bin/echo", "credential command returned an empty key"),
        ("/nonexistent/command", "credential command failed"),
    ],
)
def test_a_key_that_cannot_be_read_fails_before_any_request(server, counting_command, command, detail):
    setting, log = counting_command()
    error = fails(model_for(server, say(reply()), env=env_for(server, LORE_LIBRARY_TOKEN_COMMAND=command)))
    assert (error.code, error.detail) == (UNAVAILABLE, detail)
    assert error.record["attempts"] == 0 and error.record["attempt_log"] == []
    assert "response" not in error.record
    assert server.received == [] and not log.exists()


def test_a_key_with_a_control_character_is_refused_before_it_reaches_a_header(server):
    """http.client refuses such a header value when the request is written, in an error whose text
    is the whole value, key included."""
    error = fails(
        model_for(server, env=env_for(server, LORE_LIBRARY_TOKEN_COMMAND=f"/bin/echo {FAKE_KEY}\x7f"))
    )
    assert (error.code, error.detail) == (
        UNAVAILABLE,
        "credential command returned a key that is not one ASCII word",
    )
    assert (error.record["attempts"], server.received) == (0, [])
    assert FAKE_KEY not in error.detail + json.dumps(error.record)


def test_the_key_is_read_again_for_every_resend(server, counting_command):
    setting, log = counting_command()
    model = model_for(
        server, *([say("", status=500)] * 2 + [say(reply())]), sleep=NO_SLEEP, env=env_for(server, **setting)
    )
    assert model.complete(ASK).record["attempts"] == 3
    assert log.read_text().splitlines() == ["read"] * 3


def test_the_key_is_in_no_record_no_error_and_no_log(server, counting_command, caplog):
    setting, _ = counting_command()
    too_long = ModelRequest("s" * (llm.INPUT_LIMIT + 1), "", 10)

    def texts(step, request=ASK):
        try:
            record = (
                model_for(server, step, sleep=NO_SLEEP, env=env_for(server, **setting))
                .complete(request)
                .record
            )
            return json.dumps(record, ensure_ascii=False)
        except ModelError as error:
            return "".join(traceback.format_exception(error)) + json.dumps(error.record, ensure_ascii=False)

    for step in (
        say(reply()),
        say("", status=500),
        refusal({"code": "1211", "message": "no such model"}, 404),
        say("<html>gateway</html>"),
        write(b"NOT HTTP\r\n\r\n"),
        hang_up,
        say(reply("The policy", "length")),
        say(f"Authorization: Bearer {FAKE_KEY}", status=403, content_type="text/plain"),
        say(f"Bearer {FAKE_KEY}<html>", content_type="text/html"),
    ):
        assert FAKE_KEY not in texts(step), step
    assert FAKE_KEY not in texts(say(reply()), too_long)
    assert FAKE_KEY not in caplog.text


@pytest.mark.parametrize("status", [404, 401, None], ids=["404", "401", "over-8-mib"])
def test_a_reply_that_echoes_the_key_does_not_carry_it_into_the_detail(server, counting_command, status):
    """The body goes into ``detail`` as the peer sent it, except for the key: a gateway that echoes
    the request it refused must not put the key into the record."""
    setting, _ = counting_command()
    opening = f"Bearer {llm.KEY_MARK}"
    if status is None:  # over the limit, so that the attempt is not resent whatever the status
        echoed = opening.replace(llm.KEY_MARK, FAKE_KEY)
        step = say(echoed + "x" * llm.RESPONSE_LIMIT, status=500)
        detail = (
            f"HTTP 500: the reply is over 8 MiB and was not read to the end "
            f"(Content-Length: {len(echoed) + llm.RESPONSE_LIMIT}); "
            f"start: {opening}{'x' * (300 - len(opening))}"
        )
    else:
        step = say(f"Authorization: Bearer {FAKE_KEY} was refused", status=status, content_type="text/plain")
        detail = f"HTTP {status}: Authorization: {opening} was refused"
    error = fails(model_for(server, step, sleep=NO_SLEEP, env=env_for(server, **setting)))
    assert error.detail == detail
    assert llm.KEY_MARK in detail  # the mark the architect decided on, and no other
    assert llm.KEY_MARK == "<密钥>"
    assert FAKE_KEY not in error.detail + json.dumps(error.record)


# -- the surroundings ---------------------------------------------------------------


def test_the_request_does_not_go_through_a_proxy(server, monkeypatch):
    dead = f"http://127.0.0.1:{closed_port()}"
    for name in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, dead)
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    assert model_for(server, say(reply())).complete(ASK).text == "考勤制度"


@pytest.mark.parametrize("variant", ["high", "max", "LOW", " low"])
def test_another_variant_is_the_callers_mistake(server, counting_command, variant):
    setting, log = counting_command()
    model = model_for(server, say(reply()), env=env_for(server, **setting))
    with pytest.raises(ValueError, match="variant") as raised:
        model.complete(ModelRequest(ASK.system, ASK.prompt, 100, variant))
    assert not hasattr(raised.value, "record")
    assert server.received == [] and not log.exists()
