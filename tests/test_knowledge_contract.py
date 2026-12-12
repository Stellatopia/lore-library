"""Knowledge pipeline contract validity and the OpenCode event-log reader.

No model is called here. The served-route oracle lives in ``test_t10_contract``; behavior of
resolution, generation, retrieval, answers and the runtime boundary lives in the other modules.
"""

import json
import pathlib

import jsonschema
from openapi_spec_validator import validate as validate_spec

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONTRACT = json.loads((ROOT / "specs/contracts/knowledge-pipeline.openapi.json").read_text())
METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}


def deref(node):
    if isinstance(node, dict):
        if set(node) == {"$ref"}:
            value = CONTRACT
            for segment in node["$ref"][2:].split("/"):
                value = value[segment]
            return deref(value)
        return {key: deref(item) for key, item in node.items()}
    if isinstance(node, list):
        return [deref(item) for item in node]
    return node


def examples(media):
    if "example" in media:
        yield media["example"]
    for example in media.get("examples", {}).values():
        yield example["value"]


def test_knowledge_contract_is_valid_openapi_31_with_conforming_examples():
    assert CONTRACT["openapi"] == "3.1.0"
    validate_spec(CONTRACT)
    count = 0
    for item in CONTRACT["paths"].values():
        for method, operation in item.items():
            if method not in METHODS:
                continue
            for content in operation.get("requestBody", {}).get("content", {}).values():
                for example in examples(content):
                    jsonschema.validate(example, deref(content["schema"]))
                    count += 1
            for response in operation["responses"].values():
                content = response.get("content", {})
                for media in content.values():
                    for example in examples(media):
                        jsonschema.validate(example, deref(media["schema"]))
                        count += 1
    assert count >= 10  # every operation declares at least one validated example


def test_opencode_event_log_becomes_a_trace(tmp_path):
    """The driver's view of one OpenCode run: text, tool calls, model calls, tokens and errors."""
    from lore_library.knowledge import opencode

    events = [
        {"type": "step_start", "part": {"type": "step-start"}},
        {
            "type": "tool_use",
            "part": {"tool": "search", "state": {"status": "completed", "input": {"query": "x"}}},
        },
        {"type": "step_finish", "part": {"tokens": {"input": 100, "output": 5, "reasoning": 7}}},
        {"type": "text", "part": {"text": "The answer."}},
        {"type": "step_finish", "part": {"tokens": {"input": 50, "output": 20, "reasoning": 0}}},
    ]
    path = tmp_path / "run.jsonl"
    path.write_text("not json\n" + "\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8")
    trace = opencode.parse_events(path)
    assert trace["text"] == "The answer."
    assert trace["steps"] == 2 and trace["tool_calls"] == 1
    assert trace["usage"] == {"input": 150, "output": 25, "reasoning": 7} and trace["error"] is None
    assert trace["tools"] == [{"tool": "search", "status": "completed", "input": {"query": "x"}}]
