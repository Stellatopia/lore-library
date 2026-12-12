"""Candidate CP2: immutable operation evidence and native usage availability (LL-F47)."""

import json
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
