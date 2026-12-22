"""Calls to a real model. CI does not run them: ``LORE_LIBRARY_TEST_LLM_DIRECT=1`` turns them on,
and the executor of #139 runs each tier before the pull request is opened.

- ``llm_basic``: the local Qwen3 1.7B on Ollama's OpenAI-compatible endpoint, free and without a
  credential. The variables are given on the command line, as the issue shows.
- ``llm_integration``: the GLM endpoint, model and credential command of ``glm.env``.

Each test makes one call, prints one line about the reply and asserts only that the model finished
with ``stop``. The line carries no key: it is read from the reply and from the record.
"""

import json
import os
import time

import pytest

from lore_library.knowledge import llm
from lore_library.knowledge.llm import HttpModel, ModelRequest

needs_direct = pytest.mark.skipif(
    os.environ.get("LORE_LIBRARY_TEST_LLM_DIRECT") != "1",
    reason="LORE_LIBRARY_TEST_LLM_DIRECT is not 1: real model calls are off",
)
PROMPT = ModelRequest(
    system="You answer briefly and plainly.",
    prompt="Name three colours, one per line, and nothing else.",
    max_output_tokens=16000,
)


def answer(monkeypatch, tier, variant):
    """One real call. Prints what the issue wants known of the reply and returns its record."""
    model = HttpModel.from_env()
    bodies = []
    read = llm.read_reply

    def keeping(raw, status=200, **how):
        """``read_reply`` as ``HttpModel`` calls it, after keeping the body as it arrived."""
        bodies.append(raw)
        return read(raw, status, **how)

    monkeypatch.setattr(llm, "read_reply", keeping)

    label = f"{tier}:{variant or 'default'}"
    started = time.monotonic()
    response = model.complete(ModelRequest(PROMPT.system, PROMPT.prompt, 16000, variant, label))
    record = response.record
    reply = json.loads(bodies[0])
    message = reply["choices"][0]["message"]
    content = message.get("content")
    reasoning_in = [name for name in ("reasoning_content", "reasoning") if message.get(name)]
    if isinstance(content, str) and content.lstrip().startswith("<think>"):
        reasoning_in.append("content")
    print(
        f"\n[{label}] asked={record['request']['model']} replied={reply.get('model')}"
        f" reasoning_effort={record['request']['reasoning_effort']}"
        f" elapsed_ms={record['elapsed_ms']} attempts={record['attempts']}"
        f" finish_reason={record['response']['finish_reason']}"
        f" usage={json.dumps(reply.get('usage'), ensure_ascii=False)}"
        f" reasoning_in={reasoning_in or 'none'} reasoning_chars={record['reasoning_chars']}"
        f" wall_s={time.monotonic() - started:.1f} text={response.text[:60]!r}"
    )
    return record


@needs_direct
@pytest.mark.llm_basic
@pytest.mark.parametrize("variant", ["", "low"])
def test_local_qwen_answers(monkeypatch, variant):
    record = answer(monkeypatch, "qwen", variant)
    assert record["response"]["finish_reason"] == "stop"


@needs_direct
@pytest.mark.llm_integration
@pytest.mark.parametrize("variant", ["low", ""])
def test_glm_answers(monkeypatch, variant):
    record = answer(monkeypatch, "glm", variant)
    assert record["response"]["finish_reason"] == "stop"
