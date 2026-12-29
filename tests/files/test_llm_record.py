"""``make_record``, ``read_reply`` and the scripted ``Model``: the reasoning that is left out of the
text, the usage that is carried over, and the one shape a record has whatever the Model."""

import json

import pytest
from fake_llm import ScriptedModel

from lore_library.knowledge.llm import (
    FAILED,
    TOO_LARGE,
    ModelError,
    ModelRequest,
    ModelResponse,
    ReplyError,
    effective_variant,
    make_record,
    read_reply,
)

REQUEST = ModelRequest("system", "prompt", 100, "low", "plan")
REASONING = "先想一下，再回答。\n" * 20
TAGS = len("<think>") + len("</think>")


def body(message=None, finish="stop", **extra):
    """The bytes of a reply with one choice."""
    return json.dumps({"choices": [{"message": message or {}, "finish_reason": finish}], **extra}).encode()


@pytest.mark.parametrize(
    "message, text, reasoning_chars",
    [
        ({"content": "answer", "reasoning_content": REASONING}, "answer", len(REASONING)),
        ({"content": "answer", "reasoning": REASONING}, "answer", len(REASONING)),
        ({"content": "<think>" + REASONING + "</think>answer"}, "answer", len(REASONING) + TAGS),
        ({"content": " \n<think>" + REASONING + "</think>\n answer"}, "answer", len(REASONING) + TAGS),
        (
            {"content": " \n<think>x</think>answer", "reasoning_content": REASONING},
            "answer",
            len("x") + TAGS,
        ),
        ({"content": "answer", "reasoning_content": "  \n"}, "answer", 0),
        ({"content": "answer", "reasoning_content": "  ", "reasoning": REASONING}, "answer", len(REASONING)),
        ({"content": "answer", "reasoning_content": "", "reasoning": " \n"}, "answer", 0),
        ({"content": "answer"}, "answer", 0),
        ({"content": "a <think>not at the start</think> b"}, "a <think>not at the start</think> b", 0),
    ],
    ids=[
        "reasoning_content",
        "reasoning",
        "in-content",
        "in-content-after-whitespace",
        "in-content-wins",
        "blank-reasoning_content",
        "blank-then-reasoning",
        "both-blank",
        "none",
        "tag-not-at-the-start",
    ],
)
def test_the_text_never_carries_the_reasoning(message, text, reasoning_chars):
    answer, _, counted = read_reply(body(message))
    assert (answer, counted) == (text, reasoning_chars)


def test_the_response_of_the_record_names_the_reply_and_its_usage():
    reply = body({"content": "answer"}, model="glm-5.4", usage={"prompt_tokens": 3, "completion_tokens": 4})
    _, response, _ = read_reply(reply)
    assert response == {
        "content": "answer",
        "finish_reason": "stop",
        "model": "glm-5.4",
        "usage": {
            "input_tokens": 3,
            "output_tokens": 4,
            "reasoning_tokens": None,
            "cached_tokens": None,
            "source": "provider",
        },
    }


@pytest.mark.parametrize(
    "message, content",
    [
        ({"content": "answer", "reasoning_content": REASONING}, "answer"),
        ({"content": " \nanswer \n"}, " \nanswer \n"),
        ({"content": "<think>" + REASONING + "</think> \nanswer\n"}, " \nanswer\n"),
        ({"content": " \n<think>" + REASONING + "</think>\n answer"}, " \n\n answer"),
        ({"content": " \n<think>x</think>answer", "reasoning_content": REASONING}, " \nanswer"),
        ({"content": "a <think>not at the start</think> b"}, "a <think>not at the start</think> b"),
    ],
    ids=[
        "separate-field",
        "as-it-came",
        "in-content",
        "in-content-after-whitespace",
        "in-content-wins",
        "tag-not-at-the-start",
    ],
)
def test_the_recorded_content_is_the_content_with_the_reasoning_cut_out(message, content):
    """Nothing is done to the recorded content but cutting out ``<think>…</think>``: whitespace
    stays, and a separate reasoning field is not recorded."""
    _, response, _ = read_reply(body(message))
    assert response["content"] == content
    assert list(response) == ["content", "finish_reason", "model", "usage"]


@pytest.mark.parametrize("finish", ["stop", "length"])
@pytest.mark.parametrize(
    "message, detail, content, reasoning_chars",
    [
        (
            {"content": " \n<think>" + REASONING},
            "the reasoning in content has no </think>",
            "",
            len("<think>") + len(REASONING),
        ),
        ({"content": " \n "}, "content is empty", " \n ", 0),
        ({"content": None}, "content is empty", "", 0),
        ({"content": ["a", "b"]}, "content is empty", "", 0),
        ({"content": "<think>r</think> \n "}, "content is empty", " \n ", 1 + TAGS),
    ],
    ids=["unclosed-think", "blank", "no-content", "content-not-text", "blank-after-think"],
)
def test_text_that_is_nothing_but_the_reasoning_or_whitespace_is_a_failure(
    message, detail, content, reasoning_chars, finish
):
    with pytest.raises(ReplyError) as raised:
        read_reply(body(message, finish))
    error = raised.value
    assert isinstance(error, ModelError)
    assert error.code == FAILED
    assert error.detail == (f"finish_reason is '{finish}'" if finish == "length" else detail)
    assert (error.response["content"], error.response["finish_reason"], error.reasoning_chars) == (
        content,
        finish,
        reasoning_chars,
    )


def test_a_reply_that_cannot_be_read_raises_without_a_response():
    with pytest.raises(ReplyError, match=r"^runtime-failed: the reply has no choices: \[\]$") as raised:
        read_reply(b"[]", 200)
    assert (raised.value.response, raised.value.reasoning_chars) == (None, 0)


@pytest.mark.parametrize(
    "reported, usage",
    [
        (None, None),
        ([], None),
        ("5", None),
        (
            {},
            {
                "input_tokens": None,
                "output_tokens": None,
                "reasoning_tokens": None,
                "cached_tokens": None,
                "source": "provider",
            },
        ),
        (
            {"prompt_tokens": 5},
            {
                "input_tokens": 5,
                "output_tokens": None,
                "reasoning_tokens": None,
                "cached_tokens": None,
                "source": "provider",
            },
        ),
        (
            {
                "prompt_tokens": 5,
                "completion_tokens": 7,
                "completion_tokens_details": {"reasoning_tokens": 3},
                "prompt_tokens_details": {"cached_tokens": 2},
            },
            {
                "input_tokens": 5,
                "output_tokens": 7,
                "reasoning_tokens": 3,
                "cached_tokens": 2,
                "source": "provider",
            },
        ),
        (
            {
                "prompt_tokens": "5",
                "completion_tokens": 1.5,
                "completion_tokens_details": {"reasoning_tokens": True},
                "prompt_tokens_details": {"cached_tokens": "2"},
            },
            {
                "input_tokens": None,
                "output_tokens": None,
                "reasoning_tokens": None,
                "cached_tokens": None,
                "source": "provider",
            },
        ),
    ],
    ids=["absent", "list", "text", "empty", "one-number", "all-four", "not-numbers"],
)
def test_usage_is_what_the_provider_reported_and_nothing_more(reported, usage):
    assert read_reply(body({"content": "answer"}, usage=reported))[1]["usage"] == usage


def test_the_usage_is_in_the_response_and_the_record():
    usage = {"prompt_tokens": 5, "completion_tokens": 7}
    response = ScriptedModel([body({"content": "answer"}, usage=usage)]).complete(REQUEST)
    assert response.usage == response.record["response"]["usage"]


# -- the scripted Model ---------------------------------------------------------------


def test_the_scripted_model_makes_the_record_of_its_call():
    model = ScriptedModel(
        [body({"content": "answer", "reasoning_content": REASONING})], model="scripted", max_tokens=60
    )
    response = model.complete(REQUEST)

    assert isinstance(response, ModelResponse) and response.text == "answer"
    assert response.record == {
        "label": "plan",
        "outcome": "ok",
        "request": {
            "model": "scripted",
            "reasoning_effort": "low",
            "max_tokens": 60,
            "system": "system",
            "prompt": "prompt",
        },
        "response": {"content": "answer", "finish_reason": "stop", "model": None, "usage": None},
        "reasoning_chars": len(REASONING),
        "elapsed_ms": 0,
        "attempts": 0,
        "attempt_log": [],
    }
    assert model.requests == [REQUEST]


def test_the_scripted_model_takes_the_variant_from_its_setting_when_the_request_has_none():
    model = ScriptedModel([body({"content": "answer"})], variant="low")
    assert model.complete(ModelRequest("s", "p", 10)).record["request"]["reasoning_effort"] == "low"
    with pytest.raises(ValueError, match="variant"):
        model.complete(ModelRequest("s", "p", 10, "high"))


def test_a_scripted_error_is_raised_with_the_record_of_the_call():
    model = ScriptedModel([ModelError(TOO_LARGE, "synthetic refusal")])
    with pytest.raises(ModelError, match="synthetic refusal") as raised:
        model.complete(REQUEST)
    record = raised.value.record
    assert (raised.value.code, record["error"], record["outcome"], record["attempts"]) == (
        TOO_LARGE,
        {"code": TOO_LARGE, "detail": "synthetic refusal"},
        "failed",
        0,
    )
    assert "response" not in record


def test_a_scripted_reply_that_cannot_be_used_is_raised_as_the_error_of_the_call():
    model = ScriptedModel([body({"content": "cut", "reasoning": REASONING}, "length")])
    with pytest.raises(ModelError) as raised:
        model.complete(REQUEST)
    record = raised.value.record
    assert (raised.value.code, record["error"]["code"], record["outcome"]) == (FAILED, FAILED, "failed")
    assert record["response"]["finish_reason"] == "length" and record["reasoning_chars"] == len(REASONING)


def test_a_scripted_model_without_an_answer_left_is_a_fault_of_the_test():
    with pytest.raises(AssertionError, match="no answer left"):
        ScriptedModel([]).complete(REQUEST)


# -- make_record and effective_variant ------------------------------------------------


def test_make_record_copies_the_attempt_log_and_leaves_out_what_did_not_happen():
    rows = [{"n": 1, "result": "ok", "status": 200, "provider_code": None, "elapsed_ms": 9}]
    record = make_record(
        ModelRequest("s", "p", 10, "", "ask"),
        model="glm-5.4",
        max_tokens=10,
        response={"content": "a"},
        reasoning_chars=2,
        elapsed_ms=11,
        attempts=1,
        attempt_log=rows,
    )
    rows[0]["result"] = "changed"
    assert record["attempt_log"] == [
        {"n": 1, "result": "ok", "status": 200, "provider_code": None, "elapsed_ms": 9}
    ]
    assert record["label"] == "ask" and record["request"]["reasoning_effort"] is None
    assert "error" not in record
    assert make_record(REQUEST, model="m", max_tokens=1, error=ModelError(FAILED, "why")) == {
        "label": "plan",
        "outcome": "failed",
        "request": {
            "model": "m",
            "reasoning_effort": "low",
            "max_tokens": 1,
            "system": "system",
            "prompt": "prompt",
        },
        "error": {"code": FAILED, "detail": "why"},
        "reasoning_chars": 0,
        "elapsed_ms": 0,
        "attempts": 0,
        "attempt_log": [],
    }


@pytest.mark.parametrize(
    "variant, default, effective", [("low", "", "low"), ("", "low", "low"), ("", "", "")]
)
def test_the_effective_variant_is_the_one_asked_for_or_the_configured_one(variant, default, effective):
    assert effective_variant(ModelRequest("s", "p", 1, variant), default) == effective


@pytest.mark.parametrize("variant", ["high", "LOW", None])
def test_another_variant_is_refused_before_anything_is_sent(variant):
    with pytest.raises(ValueError, match="variant"):
        effective_variant(ModelRequest("s", "p", 1, variant))
