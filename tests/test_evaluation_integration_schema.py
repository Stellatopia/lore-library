"""Schema and contract baseline for PR #49 (knowledge evaluation integration).

Validates specs/contracts/knowledge-evaluation-integration.schema.json with local-only
$ref resolution against specs/contracts/knowledge-evaluation.schema.json (no network).
"""

import json
from pathlib import Path

import jsonschema
from referencing import Registry, Resource

CONTRACTS = Path(__file__).resolve().parents[1] / "specs" / "contracts"
INTEGRATION_SCHEMA = CONTRACTS / "knowledge-evaluation-integration.schema.json"
PRIMITIVE_SCHEMA = CONTRACTS / "knowledge-evaluation.schema.json"

LIBRARY = "10000000-0000-4000-8000-000000000001"
DATASET = "40000000-0000-4000-8000-000000000001"
ARTIFACT_A = "50000000-0000-4000-8000-000000000001"
ARTIFACT_B = "50000000-0000-4000-8000-000000000002"
ARTIFACT_C = "50000000-0000-4000-8000-000000000003"
OPERATION = "20000000-0000-4000-8000-000000000001"
DIGEST = "a" * 64
STAMP = "2026-01-01T00:00:00Z"


def _validator():
    primitive = json.loads(PRIMITIVE_SCHEMA.read_text(encoding="utf-8"))
    integration = json.loads(INTEGRATION_SCHEMA.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(primitive)
    jsonschema.Draft202012Validator.check_schema(integration)
    resources = [("knowledge-evaluation.schema.json", Resource.from_contents(primitive))]
    if "$id" in primitive:
        resources.append((primitive["$id"], Resource.from_contents(primitive)))
    if "$id" in integration:
        resources.append((integration["$id"], Resource.from_contents(integration)))
    registry = Registry().with_resources(resources)
    return jsonschema.Draft202012Validator(
        integration,
        registry=registry,
        format_checker=jsonschema.FormatChecker(),
    )


def _artifact_ref(artifact_id=ARTIFACT_A, path="artifact.json"):
    return {"artifact_id": artifact_id, "path": path, "sha256": DIGEST}


def sample_observation():
    return {
        "schema_version": 1,
        "artifact_type": "observation",
        "artifact_id": ARTIFACT_A,
        "library_id": LIBRARY,
        "product_revision": None,
        "revision_provenance": "unknown",
        "observed_at": STAMP,
        "subject_kind": "ask",
        "subject_id": OPERATION,
        "dataset": None,
        "case_id": None,
        "operation_id": OPERATION,
        "operation_record": _artifact_ref(OPERATION, f"ops/{OPERATION}.json"),
        "disposition": "completed",
        "source_bindings": {"state": "complete", "items": []},
        "snapshots": {"state": "complete", "items": []},
        "published_snapshot_sha256": None,
        "retrievals": {"state": "complete", "items": []},
        "reads": {"state": "complete", "items": []},
        "attempted_references": {"state": "complete", "items": []},
        "answer": {
            "question": "What is the limit?",
            "text": "Limit is 12.",
            "grounding_status": "grounded",
            "final_references": {"state": "complete", "items": []},
        },
        "limitations": [],
        "source_inspections": {"state": "unavailable", "items": None},
    }


def sample_run_start():
    return {
        "schema_version": 1,
        "artifact_type": "run_start",
        "artifact_id": ARTIFACT_B,
        "dataset": _artifact_ref(DATASET, "dataset.json"),
        "library_id": LIBRARY,
        "product_revision": "91c461ed7a55c6d6659279bcc03f542318b5069e",
        "revision_provenance": "declared",
        "started_at": STAMP,
        "planned_cases": ["limit", "unknown"],
    }


def sample_profile():
    return {
        "schema_version": 1,
        "artifact_type": "assessment_profile",
        "artifact_id": ARTIFACT_C,
        "metrics": [
            {
                "metric_id": "evidence_coverage",
                "metric_revision": "1",
                "evaluator_id": "deterministic",
                "evaluator_revision": "1",
                "basis": "reference",
                "object": "answer",
                "scope": "case",
                "as_of": None,
            }
        ],
    }


def test_integration_schema_validates_with_local_ref_resolution():
    validator = _validator()
    validator.validate(sample_observation())
    validator.validate(sample_run_start())
    validator.validate(sample_profile())


def test_integration_schema_rejects_extra_fields_and_invalid_collection_state():
    validator = _validator()
    leaky = sample_observation()
    leaky["private_secret"] = "CREDENTIAL-SENTINEL"
    assert not validator.is_valid(leaky)

    bad_state = sample_observation()
    bad_state["retrievals"] = {"state": "unavailable", "items": []}
    assert not validator.is_valid(bad_state)

    bad_complete = sample_observation()
    bad_complete["reads"] = {"state": "complete", "items": None}
    assert not validator.is_valid(bad_complete)
