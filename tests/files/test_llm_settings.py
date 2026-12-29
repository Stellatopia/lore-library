"""``ModelSettings.from_env`` and ``HttpModel.from_env``: the six variables, their defaults, and
what a wrong one raises before anything is sent."""

import pytest
from fake_llm import FakeLlmServer, say
from llm_harness import FAKE_KEY, env_for

from lore_library.knowledge.llm import UNAVAILABLE, HttpModel, ModelError, ModelSettings

GIVEN = {
    "LORE_LIBRARY_MODEL": "zhipuai-coding-plan/glm-5.4",
    "LORE_LIBRARY_LLM_BASE_URL": "https://llm.example.invalid/v1/",
    "LORE_LIBRARY_TOKEN_COMMAND": "/bin/echo " + FAKE_KEY,
    "LORE_LIBRARY_MODEL_VARIANT": "low",
    "LORE_LIBRARY_MODEL_OUTPUT_LIMIT": "32768",
    "LORE_LIBRARY_MODEL_TIMEOUT_S": "30",
}
WRONG = {
    "LORE_LIBRARY_MODEL": ["", "glm-5.4", "zhipuai-coding-plan/", "/glm-5.4", " ", "a/glm 5.4", "a/glm\t5.4"],
    "LORE_LIBRARY_LLM_BASE_URL": [
        "",
        "llm.example.invalid/v1",
        "ftp://llm.example.invalid/v1",
        "http://[::1/v1",
        "https://user:secret@llm.example.invalid/v1",
        "https://user@llm.example.invalid/v1",
        "https://llm.example.invalid/v1?x=1",
        "https://llm.example.invalid/v1#top",
        "https://llm.example.invalid:bad/v1",
        "https://llm.example.invalid:0/v1",
        "https:///v1",
        "https://llm.example.invalid/v1 model",
    ],
    "LORE_LIBRARY_TOKEN_COMMAND": ["", "   ", '"/bin/echo'],
    "LORE_LIBRARY_MODEL_VARIANT": ["", "high", "LOW", "low "],
    "LORE_LIBRARY_MODEL_OUTPUT_LIMIT": [
        "",
        "abc",
        "0",
        "-1",
        "32769",
        "1.5",
        " 1",
        "9" * 5000,
        "0" * 5000,
    ],
    "LORE_LIBRARY_MODEL_TIMEOUT_S": ["", "abc", "0", "-5", "1.5", " 900", "9" * 5000],
}
WRONG_VALUES = [(name, value) for name, values in WRONG.items() for value in values]
MISSING = [(name, None) for name in list(GIVEN)[:3]]  # the variant and the two limits may be left out


def test_six_variables_make_the_settings():
    settings = ModelSettings.from_env(GIVEN)
    assert settings == ModelSettings(
        model="glm-5.4",
        variant="low",
        base_url="https://llm.example.invalid/v1",
        token_command=("/bin/echo", FAKE_KEY),
        output_limit=32768,
        timeout_s=30,
    )


def test_the_variant_and_the_two_limits_have_defaults_when_not_given():
    settings = ModelSettings.from_env(env_for())
    assert (settings.variant, settings.output_limit, settings.timeout_s) == ("", 16384, 900)
    assert (settings.model, settings.base_url) == ("glm-5.4", "https://llm.example.invalid/v1")


@pytest.mark.parametrize("limit", ["1", "0001", "016384", "32768"])
def test_the_output_limit_is_read_as_a_number_of_tokens(limit):
    assert ModelSettings.from_env({**GIVEN, "LORE_LIBRARY_MODEL_OUTPUT_LIMIT": limit}).output_limit == int(
        limit
    )


@pytest.mark.parametrize("seconds", ["1", "900", "000000003", "999999999"])
def test_the_timeout_is_read_as_a_number_of_seconds(seconds):
    assert ModelSettings.from_env({**GIVEN, "LORE_LIBRARY_MODEL_TIMEOUT_S": seconds}).timeout_s == int(
        seconds
    )


@pytest.mark.parametrize("variable, value", WRONG_VALUES + MISSING, ids=repr)
def test_a_wrong_or_missing_variable_raises_and_is_named(variable, value):
    env = dict(GIVEN)
    if value is None:
        del env[variable]
    else:
        env[variable] = value

    with pytest.raises(ModelError) as raised:
        ModelSettings.from_env(env)
    error = raised.value
    assert (error.code, error.record) == (UNAVAILABLE, None)
    assert error.detail.startswith(variable + " ")
    assert FAKE_KEY not in str(error)
    assert error.detail in str(error)


def test_an_output_limit_over_the_ceiling_is_refused_with_the_range():
    with pytest.raises(ModelError) as raised:
        ModelSettings.from_env({**GIVEN, "LORE_LIBRARY_MODEL_OUTPUT_LIMIT": "32769"})
    assert raised.value.code == UNAVAILABLE
    assert raised.value.detail == "LORE_LIBRARY_MODEL_OUTPUT_LIMIT must be an integer from 1 to 32768"


def test_the_variables_are_checked_in_the_order_of_the_table():
    env = {name: values[0] for name, values in WRONG.items()}
    for variable in GIVEN:
        with pytest.raises(ModelError, match=f"^{UNAVAILABLE}: {variable} "):
            ModelSettings.from_env(env)
        env[variable] = GIVEN[variable]
    assert ModelSettings.from_env(env).timeout_s == 30


def test_a_wrong_configuration_is_reported_before_any_request():
    server = FakeLlmServer(say({"choices": []}))
    with server, pytest.raises(ModelError) as raised:
        HttpModel.from_env(env_for(server, LORE_LIBRARY_MODEL="glm-5.4"))
    assert raised.value.record is None
    assert server.received == []


def test_the_process_environment_is_read_when_none_is_given(monkeypatch):
    for name in GIVEN:
        monkeypatch.setenv(name, GIVEN[name])
    assert HttpModel.from_env().settings == HttpModel.from_env(GIVEN).settings
