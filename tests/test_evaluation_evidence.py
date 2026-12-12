"""Candidate CP2: immutable operation evidence and native usage availability (LL-F47)."""

import json
import os
from importlib import import_module
from pathlib import Path

import jsonschema
import pytest

LIBRARY = "10000000-0000-4000-8000-000000000001"
OTHER = "10000000-0000-4000-8000-000000000002"
OPERATION = "20000000-0000-4000-8000-000000000001"
SECOND = "20000000-0000-4000-8000-000000000002"
RUN = "30000000-0000-4000-8000-000000000001"
STAMP = "2026-01-01T00:00:00Z"
SCHEMA = Path(__file__).resolve().parents[1] / "specs/contracts/knowledge-evaluation.schema.json"


def evidence(name, *args):
    return getattr(import_module("lore_library.knowledge.evidence"), name)(*args)


def counter(value=None, reported=0, steps=1):
    return {"observed_sum": value, "reported_steps": reported, "observed_steps": steps}


def record(operation_id=OPERATION):
    return {
        "schema_version": 1,
        "artifact_type": "operation",
        "operation_id": operation_id,
        "library_id": LIBRARY,
        "kind": "ask",
        "started_at": STAMP,
        "ended_at": STAMP,
        "duration_ms": 12,
        "outcome": "grounded",
        "problem_type": None,
        "adapter": {
            "name": "opencode",
            "version": "1.19.6",
            "model": "stub/example",
            "variant": None,
            "output_limit": None,
        },
        "turns": [
            {
                "run_id": RUN,
                "purpose": "answer",
                "attempt": 1,
                "previous_run_id": None,
                "started_at": STAMP,
                "ended_at": STAMP,
                "duration_ms": 10,
                "launched": True,
                "outcome": "completed",
                "steps": 1,
                "tool_calls": 0,
                "finish_reason": "stop",
                "usage": {
                    "input": counter(4, 1),
                    "output": counter(0, 1),
                    "reasoning": counter(),
                    "cache_read": counter(),
                    "cache_write": counter(),
                },
            }
        ],
    }


def validator():
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker())


def test_schema_accepts_literal_operation_and_ratio():
    check = validator()
    check.validate(record())
    check.validate({"status": "measured", "numerator": 1, "denominator": 4, "value": 0.25, "counts": {}})
    check.validate({"status": "unknown", "numerator": None, "denominator": 4, "value": None, "counts": {}})


def test_schema_rejects_private_payload_and_fabricated_unknown_score():
    check = validator()
    invalid = record()
    invalid["turns"][0]["prompt"] = "PRIVATE-SENTINEL"
    assert not check.is_valid(invalid)
    invalid_ratio = {"status": "unknown", "numerator": 0, "denominator": 4, "value": 0, "counts": {}}
    assert not check.is_valid(invalid_ratio)


def test_same_second_records_are_independent_and_readable_after_restart(tmp_path):
    first = record()
    second = record(SECOND)
    second["turns"][0]["run_id"] = "30000000-0000-4000-8000-000000000002"
    evidence("write_operation", tmp_path, first)
    evidence("write_operation", tmp_path, second)
    assert evidence("read_operation", tmp_path, LIBRARY, OPERATION) == first
    assert evidence("read_operation", tmp_path, LIBRARY, SECOND) == second
    assert evidence("list_operations", tmp_path, LIBRARY) == [first, second]


def test_duplicate_write_cannot_replace_original(tmp_path):
    evidence("write_operation", tmp_path, record())
    path = tmp_path / LIBRARY / f"{OPERATION}.json"
    original = path.read_bytes()
    changed = record()
    changed["duration_ms"] = 99
    with pytest.raises((ValueError, OSError)):
        evidence("write_operation", tmp_path, changed)
    assert path.read_bytes() == original


def test_foreign_identity_and_corrupt_record_refused(tmp_path):
    evidence("write_operation", tmp_path, record())
    with pytest.raises((ValueError, OSError)):
        evidence("read_operation", tmp_path, OTHER, OPERATION)
    path = tmp_path / LIBRARY / f"{OPERATION}.json"
    foreign = record()
    foreign["library_id"] = OTHER
    path.write_text(json.dumps(foreign), encoding="utf-8")
    with pytest.raises((ValueError, OSError)):
        evidence("read_operation", tmp_path, LIBRARY, OPERATION)
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises((ValueError, OSError)):
        evidence("read_operation", tmp_path, LIBRARY, OPERATION)


def test_symlink_escape_does_not_read_write_or_remove_external_file(tmp_path):
    root = tmp_path / "records"
    root.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    sentinel = external / f"{OPERATION}.json"
    sentinel.write_text(json.dumps(record()), encoding="utf-8")
    original = sentinel.read_bytes()
    (root / LIBRARY).symlink_to(external, target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        evidence("read_operation", root, LIBRARY, OPERATION)
    with pytest.raises((ValueError, OSError)):
        evidence("write_operation", root, record(SECOND))
    assert sentinel.read_bytes() == original
    assert sorted(external.iterdir()) == [sentinel]


@pytest.mark.parametrize("bad_id", ["../outside", "/tmp/escape", "not-a-uuid"])
def test_invalid_operation_id_refused(tmp_path, bad_id):
    invalid = record(bad_id)
    with pytest.raises((ValueError, OSError)):
        evidence("write_operation", tmp_path, invalid)
    assert list(tmp_path.iterdir()) == []


def test_semantic_invariants_checked_not_only_schema(tmp_path):
    invalid = record()
    invalid["turns"][0]["usage"]["output"] = counter(0, 2, 1)
    with pytest.raises((ValueError, OSError)):
        evidence("write_operation", tmp_path, invalid)
    invalid = record()
    invalid["turns"].append(dict(invalid["turns"][0]))
    with pytest.raises((ValueError, OSError)):
        evidence("write_operation", tmp_path, invalid)
    assert not list(tmp_path.rglob("*.json"))


def test_native_usage_preserves_zero_partial_and_missing(tmp_path):
    path = tmp_path / "events.jsonl"
    events = [
        {"type": "step_finish", "part": {"reason": "stop", "tokens": {"input": 0, "output": 4}}},
        {"type": "step_finish", "part": {"reason": "stop", "tokens": {"output": 3, "cache": {"read": 0}}}},
    ]
    path.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")
    trace = import_module("lore_library.knowledge.opencode").parse_events(path)
    assert trace["steps"] == 2
    assert trace["usage"]["output"] == 7  # existing compatibility field
    usage = trace["usage_evidence"]
    assert usage["input"] == counter(0, 1, 2)
    assert usage["output"] == counter(7, 2, 2)
    assert usage["reasoning"] == counter(None, 0, 2)
    assert usage["cache_read"] == counter(0, 1, 2)
    assert usage["cache_write"] == counter(None, 0, 2)


@pytest.mark.parametrize("bad", [True, -1, "0", 1.5, None])
def test_malformed_native_usage_is_not_observed_zero(tmp_path, bad):
    path = tmp_path / "events.jsonl"
    event = {"type": "step_finish", "part": {"reason": "stop", "tokens": {"input": bad, "output": 0}}}
    path.write_text(json.dumps(event), encoding="utf-8")
    trace = import_module("lore_library.knowledge.opencode").parse_events(path)
    assert trace["steps"] == 1
    assert trace["usage_evidence"]["input"] == counter(None, 0, 1)
    assert trace["usage_evidence"]["output"] == counter(0, 1, 1)


def test_retry_must_reference_prior_attempt_in_same_operation(tmp_path):
    invalid = record()
    invalid["turns"][0]["attempt"] = 2
    invalid["turns"][0]["previous_run_id"] = "30000000-0000-4000-8000-000000000099"
    with pytest.raises((ValueError, OSError)):
        evidence("write_operation", tmp_path, invalid)
    assert not list(tmp_path.rglob("*.json"))


def _generate_record_with_retry():
    plan_run = "30000000-0000-4000-8000-000000000011"
    first_article = "30000000-0000-4000-8000-000000000012"
    retry_article = "30000000-0000-4000-8000-000000000013"
    base = record()
    base["kind"] = "generate"
    base["outcome"] = "complete"
    base["turns"] = [
        base["turns"][0] | {"run_id": plan_run, "purpose": "plan", "attempt": 1, "previous_run_id": None},
        base["turns"][0]
        | {
            "run_id": first_article,
            "purpose": "article",
            "attempt": 1,
            "previous_run_id": None,
            "outcome": "failed",
            "finish_reason": "length",
        },
        base["turns"][0]
        | {
            "run_id": retry_article,
            "purpose": "article",
            "attempt": 2,
            "previous_run_id": first_article,
            "outcome": "completed",
            "finish_reason": "stop",
        },
    ]
    return base


def test_valid_generate_retry_and_prelaunch_refusal_records_roundtrip(tmp_path):
    check = validator()
    retried = _generate_record_with_retry()
    refused = record(SECOND)
    refused["outcome"] = "failed"
    refused["problem_type"] = "urn:lorelibrary:problem:runtime-unavailable"
    refused["turns"] = [
        {
            "run_id": "30000000-0000-4000-8000-000000000021",
            "purpose": "answer",
            "attempt": 1,
            "previous_run_id": None,
            "started_at": STAMP,
            "ended_at": STAMP,
            "duration_ms": 1,
            "launched": False,
            "outcome": "refused",
            "steps": None,
            "tool_calls": None,
            "finish_reason": None,
            "usage": {
                "input": counter(None, 0, 0),
                "output": counter(None, 0, 0),
                "reasoning": counter(None, 0, 0),
                "cache_read": counter(None, 0, 0),
                "cache_write": counter(None, 0, 0),
            },
        }
    ]
    check.validate(retried)
    check.validate(refused)
    evidence("write_operation", tmp_path, retried)
    assert evidence("read_operation", tmp_path, LIBRARY, OPERATION) == retried
    evidence("write_operation", tmp_path, refused)
    assert evidence("read_operation", tmp_path, LIBRARY, SECOND) == refused


@pytest.mark.parametrize(
    ("kind", "outcome", "purpose"),
    [
        ("generate", "grounded", "plan"),
        ("generate", "insufficient_evidence", "plan"),
        ("ask", "complete", "answer"),
        ("ask", "incomplete", "answer"),
        ("generate", "complete", "answer"),
        ("ask", "grounded", "plan"),
        ("ask", "grounded", "article"),
    ],
)
def test_operation_kind_outcome_and_purpose_invariants(tmp_path, kind, outcome, purpose):
    invalid = record()
    invalid["kind"] = kind
    invalid["outcome"] = outcome
    invalid["turns"][0]["purpose"] = purpose
    with pytest.raises((ValueError, OSError)):
        evidence("write_operation", tmp_path, invalid)
    assert not list(tmp_path.rglob("*.json"))


@pytest.mark.parametrize(
    "changes",
    [
        {"launched": False, "outcome": "completed", "steps": None, "tool_calls": None, "finish_reason": None},
        {"launched": False, "outcome": "refused", "steps": 1, "tool_calls": None, "finish_reason": None},
        {"launched": False, "outcome": "refused", "steps": None, "tool_calls": 1, "finish_reason": None},
        {"launched": False, "outcome": "refused", "steps": None, "tool_calls": None, "finish_reason": "stop"},
        {
            "launched": False,
            "outcome": "refused",
            "steps": None,
            "tool_calls": None,
            "finish_reason": None,
            "usage": {
                "input": counter(1, 1, 1),
                "output": counter(None, 0, 0),
                "reasoning": counter(None, 0, 0),
                "cache_read": counter(None, 0, 0),
                "cache_write": counter(None, 0, 0),
            },
        },
        {"launched": True, "outcome": "refused"},
    ],
)
def test_prelaunch_refusal_invariants(tmp_path, changes):
    invalid = record()
    invalid["outcome"] = "failed"
    invalid["turns"][0] = (
        invalid["turns"][0]
        | {
            "usage": {
                "input": counter(None, 0, 0),
                "output": counter(None, 0, 0),
                "reasoning": counter(None, 0, 0),
                "cache_read": counter(None, 0, 0),
                "cache_write": counter(None, 0, 0),
            }
        }
        | changes
    )
    with pytest.raises((ValueError, OSError)):
        evidence("write_operation", tmp_path, invalid)
    assert not list(tmp_path.rglob("*.json"))


@pytest.mark.parametrize(
    "kind",
    [
        "attempt1-with-parent",
        "attempt2-missing-parent",
        "self-parent",
        "purpose-mismatch",
        "ordinal-skip",
        "forward-parent",
    ],
)
def test_retry_parent_linkage_invariants(tmp_path, kind):
    invalid = _generate_record_with_retry()
    plan, first, retry = invalid["turns"]
    if kind == "attempt1-with-parent":
        first["previous_run_id"] = plan["run_id"]
    elif kind == "attempt2-missing-parent":
        retry["previous_run_id"] = None
    elif kind == "self-parent":
        retry["previous_run_id"] = retry["run_id"]
    elif kind == "purpose-mismatch":
        retry["previous_run_id"] = plan["run_id"]
    elif kind == "ordinal-skip":
        retry["attempt"] = 3
    else:
        invalid["turns"] = [plan, retry, first]
    with pytest.raises((ValueError, OSError)):
        evidence("write_operation", tmp_path, invalid)
    assert not list(tmp_path.rglob("*.json"))


def test_native_adapter_payload_allowlist_strips_or_refuses_secret_and_content_sentinels(tmp_path):
    """EV-R03: verify allowlist against actual native event parsing with secret/content sentinels."""
    sentinels = (
        "PROMPT-SENTINEL",
        "SOURCE-BODY-SENTINEL",
        "ANSWER-BODY-SENTINEL",
        "TOOL-ARG-SENTINEL",
        "CREDENTIAL-SENTINEL",
        "SESSION-TOKEN-SENTINEL",
        "RAW-STDERR-SENTINEL",
        "/private/runtime/secret.key",
    )
    events_path = tmp_path / "native-events.jsonl"
    raw_events = [
        {
            "type": "tool_use",
            "part": {
                "tool": "read_source",
                "state": {
                    "status": "completed",
                    "input": {
                        "query": "TOOL-ARG-SENTINEL",
                        "source_body": "SOURCE-BODY-SENTINEL",
                        "prompt": "PROMPT-SENTINEL",
                    },
                },
            },
        },
        {"type": "text", "part": {"text": "ANSWER-BODY-SENTINEL"}},
        {
            "type": "step_finish",
            "part": {
                "reason": "stop",
                "tokens": {
                    "input": 5,
                    "output": 2,
                    "credential": "CREDENTIAL-SENTINEL",
                    "cache": {"read": 0, "token": "SESSION-TOKEN-SENTINEL"},
                },
                "raw_stderr": "RAW-STDERR-SENTINEL",
            },
        },
        {"type": "error", "error": "RAW-STDERR-SENTINEL /private/runtime/secret.key"},
    ]
    events_path.write_text("\n".join(json.dumps(e) for e in raw_events), encoding="utf-8")
    trace = import_module("lore_library.knowledge.opencode").parse_events(events_path)
    usage_evidence = trace["usage_evidence"]
    assert set(usage_evidence) == {"input", "output", "reasoning", "cache_read", "cache_write"}
    assert usage_evidence["input"] == counter(5, 1, 1)
    assert usage_evidence["output"] == counter(2, 1, 1)
    assert usage_evidence["reasoning"] == counter(None, 0, 1)
    assert usage_evidence["cache_read"] == counter(0, 1, 1)
    assert usage_evidence["cache_write"] == counter(None, 0, 1)
    usage_serialized = json.dumps(usage_evidence)
    for sentinel in sentinels:
        assert sentinel not in usage_serialized

    allowlisted = record()
    allowlisted["outcome"] = "failed"
    allowlisted["turns"][0] = allowlisted["turns"][0] | {
        "outcome": "failed",
        "steps": trace["steps"],
        "tool_calls": trace["tool_calls"],
        "finish_reason": trace["finish_reason"],
        "usage": usage_evidence,
    }
    store_root = tmp_path / "evidence"
    store_root.mkdir()
    evidence("write_operation", store_root, allowlisted)
    persisted = (store_root / LIBRARY / f"{OPERATION}.json").read_text(encoding="utf-8")
    for sentinel in sentinels:
        assert sentinel not in persisted

    # Passing raw adapter trace fields directly into the private record must be refused (closed allowlist).
    for extra_field, extra_value in (
        ("text", trace["text"]),
        ("tools", trace["tools"]),
        ("error", trace["error"]),
        ("stderr_tail", "RAW-STDERR-SENTINEL"),
        ("events", "/private/runtime/secret.key"),
        ("credential", "CREDENTIAL-SENTINEL"),
    ):
        leaky = record(SECOND)
        leaky["turns"][0][extra_field] = extra_value
        with pytest.raises((ValueError, OSError)):
            evidence("write_operation", store_root, leaky)
    assert not (store_root / LIBRARY / f"{SECOND}.json").exists()


def test_failed_write_and_partial_publication_leave_no_corrupt_record(tmp_path, monkeypatch):
    """EV-R03: obstructed or failed atomic publication never exposes a partial record or alters prior ones."""
    obstructed = tmp_path / "obstructed"
    obstructed.mkdir()
    blocker = obstructed / LIBRARY
    blocker.write_bytes(b"operator-owned-file")
    with pytest.raises((ValueError, OSError)):
        evidence("write_operation", obstructed, record())
    assert blocker.read_bytes() == b"operator-owned-file"
    assert list(obstructed.iterdir()) == [blocker]

    root = tmp_path / "atomic"
    root.mkdir()
    first = record(OPERATION)
    evidence("write_operation", root, first)

    def fail_publish(*_args, **_kwargs):
        raise OSError("simulated atomic publish failure")

    monkeypatch.setattr(os, "link", fail_publish)
    monkeypatch.setattr(os, "replace", fail_publish)
    second = record(SECOND)
    second["turns"][0]["run_id"] = "30000000-0000-4000-8000-000000000002"
    with pytest.raises((ValueError, OSError)):
        evidence("write_operation", root, second)

    monkeypatch.undo()
    assert sorted(p.name for p in (root / LIBRARY).iterdir()) == [f"{OPERATION}.json"]
    assert evidence("read_operation", root, LIBRARY, OPERATION) == first
    assert evidence("list_operations", root, LIBRARY) == [first]
    with pytest.raises((ValueError, OSError)):
        evidence("read_operation", root, LIBRARY, SECOND)
