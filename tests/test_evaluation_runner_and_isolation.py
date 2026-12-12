"""Candidate CP2 test-first baseline for PR #49 benchmark runner, oracle isolation, and served seams.

Separates local offline runner/isolation tests (RUN-01, RUN-03) from served-service
integration tests (COR-01, COR-02, CAP-01) so each increment can be verified independently.
"""

import json
from importlib import import_module

import pytest
from test_evaluation_dataset import write_bundle

LIBRARY = "10000000-0000-4000-8000-000000000001"


def _runner(name, *args, **kwargs):
    return getattr(import_module("lore_library.evaluation.runner"), name)(*args, **kwargs)


def test_input_plan_projects_inputs_only_and_excludes_oracle_sentinel(tmp_path):
    """RUN-01: execution-time InputPlan contains input bytes/questions only, never oracle data."""
    write_bundle(tmp_path)
    plan = _runner("build_input_plan", tmp_path)
    serialized = json.dumps(plan, default=lambda b: b.decode("utf-8", errors="replace"))
    assert "Instrument rule" in serialized
    assert "What is the instrument limit?" in serialized
    assert "PRIVATE-ORACLE-SENTINEL" not in serialized
    assert "oracle.json" not in serialized
    assert "expected_outcome" not in serialized
    assert "required_claims" not in serialized


@pytest.mark.parametrize(
    ("url", "valid"),
    [
        ("http://127.0.0.1:8000", True),
        ("http://127.0.0.1:8000/", True),
        ("http://[::1]:8000", True),
        ("http://localhost:8000", False),
        ("http://example.com:8000", False),
        ("https://127.0.0.1:8000", False),
        ("http://127.0.0.1", False),
        ("http://user:pass@127.0.0.1:8000", False),
        ("http://127.0.0.1:8000/v1", False),
        ("http://127.0.0.1:8000/?q=1", False),
        ("http://127.0.0.1:8000/#frag", False),
    ],
)
def test_benchmark_endpoint_validation_enforces_literal_loopback(url, valid):
    """RUN-01: endpoint must be literal http loopback (127.0.0.1 or [::1]) with explicit port."""
    if valid:
        assert _runner("validate_endpoint", url)
    else:
        with pytest.raises(ValueError):
            _runner("validate_endpoint", url)


def test_bad_bundle_or_endpoint_refuses_before_any_http_call(tmp_path):
    """RUN-01: invalid dataset or endpoint aborts before issuing any HTTP request."""
    calls = []

    def spy_request(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("HTTP call must not be made on invalid bundle or endpoint")

    write_bundle(tmp_path)
    with pytest.raises((ValueError, OSError)):
        _runner(
            "run_benchmark",
            bundle=tmp_path,
            endpoint="http://example.com:8000",
            library_id=LIBRARY,
            capture_root=tmp_path / "cap",
            out_dir=tmp_path / "out",
            product_revision="91c461ed",
            execute=True,
            request_fn=spy_request,
        )
    assert calls == []


def test_setup_failure_marks_remaining_cases_not_run(tmp_path):
    """RUN-03: publication/setup failure leaves all planned cases not_run with no implicit retry."""
    write_bundle(tmp_path)
    manifest = _runner(
        "record_aborted_run",
        planned_cases=["limit", "unknown"],
        generation_status="incomplete",
    )
    assert [case["status"] for case in manifest["cases"]] == ["not_run", "not_run"]


def test_long_ask_question_marks_direct_search_not_run_without_truncation():
    """RUN-02: question > 500 chars marks direct Search not_run instead of truncating query."""
    long_question = "q" * 501
    decision = _runner("plan_case_search", long_question, top_k=5)
    assert decision["status"] == "not_run"
    assert decision.get("query") is None
