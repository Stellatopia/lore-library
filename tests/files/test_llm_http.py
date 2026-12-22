"""What ``HttpModel`` sends, what it returns and how it reports and records a call. The model is
the loopback endpoint of ``fake_llm``; no real model is called."""

import json

import pytest
from fake_llm import FakeLlmServer, say
from llm_harness import FAKE_KEY, env_for, model_for

from lore_library.knowledge.llm import ModelRequest

ASK = ModelRequest(
    system="You compile a policy.",
    prompt="Write about attendance.",
    max_output_tokens=16000,
    label="write:attendance-policy",
)


def ok(content="考勤制度", **extra):
    """The body of a successful reply."""
    return {
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "model": "glm-5.4",
        **extra,
    }


@pytest.fixture
def server():
    with FakeLlmServer() as started:
        yield started


@pytest.fixture
def waits():
    """The waits before a resend, recorded instead of slept."""
    slept = []
    return slept, slept.append


# -- the main path -------------------------------------------------------------------


def test_the_request_is_what_the_design_names(server):
    model = model_for(server, say(ok()))
    response = model.complete(ASK)

    assert response.text == "考勤制度"
    assert response.usage is None  # the reply reported none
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
        server, say(ok()), env=env_for(server, LORE_LIBRARY_LLM_BASE_URL=server.base_url + "/v1/")
    )
    model.complete(ASK)
    assert server.received[0]["path"] == "/v1/chat/completions"


@pytest.mark.parametrize(
    "variant, setting, sent",
    [("", None, None), ("low", None, "low"), ("", "low", "low"), ("low", "low", "low")],
)
def test_the_reasoning_effort_is_the_one_asked_for(server, variant, setting, sent):
    model = model_for(server, say(ok()), env=env_for(server, LORE_LIBRARY_MODEL_VARIANT=setting))
    model.complete(ModelRequest(ASK.system, ASK.prompt, 16000, variant))
    body = server.received[0]["body"]
    assert body.get("reasoning_effort") == sent
    assert ("reasoning_effort" in body) == (sent == "low")


@pytest.mark.parametrize(
    "asked, limit, sent",
    [
        (16000, None, 16000),
        (40000, None, 16000),
        (500, None, 500),
        (9000, "8000", 8000),
        (9000, "32000", 9000),
    ],
)
def test_max_tokens_is_the_lesser_of_the_request_and_the_limit(server, asked, limit, sent):
    model = model_for(server, say(ok()), env=env_for(server, LORE_LIBRARY_MODEL_OUTPUT_LIMIT=limit))
    model.complete(ModelRequest(ASK.system, ASK.prompt, asked))
    assert server.received[0]["body"]["max_tokens"] == sent


def test_a_successful_call_is_one_record(server):
    model = model_for(
        server,
        say(
            ok(
                '{"title": "考勤"}',
                usage={
                    "prompt_tokens": 18342,
                    "completion_tokens": 2140,
                    "completion_tokens_details": {"reasoning_tokens": 120},
                    "prompt_tokens_details": {"cached_tokens": 40},
                },
            )
        ),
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
