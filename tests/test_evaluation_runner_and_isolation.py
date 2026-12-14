"""Candidate CP2 test-first baseline for PR #49 benchmark runner, oracle isolation, and served seams.

RUN-01..03 local offline controls. Served correlation (COR-01..03, CAP-01) and the real-PG/QMD
scripted journey (RUN-02) depend on combined service state and are kept separate.
"""

import hashlib
import json
from importlib import import_module
from uuid import uuid4

import pytest
from test_evaluation_dataset import write_bundle

LIBRARY = "10000000-0000-4000-8000-000000000001"
ENDPOINT = "http://127.0.0.1:8000"
# Present only in the evaluator-only oracle of the shared fixture bundle.
ORACLE_SENTINELS = (
    "PRIVATE-ORACLE-SENTINEL",
    "Limit is 12, not 25",
    "limit-is-12",
    "rubric",
    "expected_outcome",
    "required_claims",
    "expected_lines",
    "oracle.json",
)
# Present only in model-visible input bytes / questions of the shared fixture bundle.
INPUT_SENTINELS = (
    "Instrument rule",
    "Separate rule",
    "What is the instrument limit?",
    "What is the factory location?",
)


def _runner(name, *args, **kwargs):
    return getattr(import_module("lore_library.evaluation.runner"), name)(*args, **kwargs)


def _spy(tamper=None):
    """Record every request and answer like the service: exact upload identity and byte readback.

    ``tamper(method, path, response)`` may alter one answer to simulate a refusal.
    """
    calls, stored = [], {}

    def request(method, path, **kwargs):
        calls.append((method, path, kwargs))
        response = {"status": 200, "json": {}, "headers": {}}
        if method == "POST" and path.endswith("/sources"):
            identity = str(uuid4())
            stored[f"{path}/{identity}"] = {
                "content": kwargs["content"],
                "sha256": hashlib.sha256(kwargs["content"]).hexdigest(),
            }
            response.update(
                status=201,
                json={"id": identity, "version": 1, "sha256": stored[f"{path}/{identity}"]["sha256"]},
            )
        elif path.endswith("/content"):
            response.update(content=stored[path[: -len("/content")]]["content"])
        elif path.endswith("/sources/resolve"):
            prefix = path[: -len("/sources/resolve")]  # every stored source sits below this prefix
            source = stored[f"{prefix}/sources/{kwargs['json']['source_ref']['source_id']}"]
            response["json"] = {"status": "resolved", "content_sha256": source["sha256"], "line_count": 3}
        elif path.endswith("/sources"):
            response["json"] = {"items": []}
        elif path.endswith("/wiki/generate"):
            response["json"] = {"published": True, "status": "complete", "operation_id": str(uuid4())}
        elif path.endswith("/index"):
            response["json"] = {"current": True}
        elif path.endswith("/ask"):
            response["json"] = {"grounding_status": "grounded", "operation_id": str(uuid4())}
        if tamper is not None:
            tamper(method, path, response)
        return response

    return calls, request


def test_execution_requests_carry_inputs_but_never_oracle_material(tmp_path):
    """INT-R03 / RUN-01: actual upload/search/ask requests carry inputs and exclude oracle sentinels."""
    write_bundle(tmp_path)
    oracle_text = (tmp_path / "oracle.json").read_text(encoding="utf-8")
    assert "PRIVATE-ORACLE-SENTINEL" in oracle_text
    assert "Limit is 12, not 25" in oracle_text
    assert "PRIVATE-ORACLE-SENTINEL" not in (tmp_path / "dataset.json").read_text(encoding="utf-8")

    plan = _runner("build_input_plan", tmp_path)
    calls, request = _spy()
    outcomes = _runner("execute_input_plan", plan, ENDPOINT, LIBRARY, request)
    assert calls, "the executor must issue requests through the injected transport"
    # Spec section 4 order: upload with readback, generate once, verify the index, then per case.
    ordered = [
        call[1].rsplit("/", 1)[1] for call in calls if call[1].endswith(("/wiki/generate", "/index", "/ask"))
    ]
    assert ordered[0] == "generate" and ordered.index("index") < ordered.index("ask")
    assert outcomes["generation"]["disposition"] == outcomes["index"]["disposition"] == "completed"
    assert [import_["disposition"] for import_ in outcomes["imports"]] == ["completed", "completed"]
    assert all(
        step["disposition"] == "completed"
        for case in outcomes["cases"]
        for step in (case["search"], case["ask"])
    )
    serialized = [json.dumps(call, default=str) for call in calls]
    for sentinel in INPUT_SENTINELS:
        assert any(sentinel in entry for entry in serialized), f"missing input sentinel {sentinel!r}"
    for entry in serialized:
        for sentinel in ORACLE_SENTINELS:
            assert sentinel not in entry, f"oracle-only value {sentinel!r} reached an execution request"

    uploaded = [call for call in calls if call[0] == "POST" and call[1].endswith("/sources")]
    assert len(uploaded) == 2  # one upload per declared input document key
    assert [call[0] for call in calls if call[1].endswith(("/sources/resolve", "/content"))] == [
        "GET",
        "POST",
        "GET",
        "POST",
    ]
    generate = [call for call in calls if call[1].endswith("/wiki/generate")]
    assert len(generate) == 1 and set(generate[0][2]) == set()  # generated once, with no body
    searches = [call for call in calls if call[0] == "POST" and call[1].endswith("/search")]
    assert len(searches) == 2
    asks = [call for call in calls if call[0] == "POST" and call[1].endswith("/ask")]
    assert len(asks) == 2
    for _, _, kwargs in asks:
        assert set(kwargs["json"]) == {"question"}  # top_k never appears in an Ask body


@pytest.mark.parametrize(
    ("refusal", "dispositions"),
    [
        ("tampered-readback", "unknown"),
        ("rejected-upload", "failed"),
    ],
)
def _tampered(method, path, response):
    if path.endswith("/content"):
        response.update(content=b"other bytes than were uploaded")


def _rejected(method, path, response):
    if method == "POST" and path.endswith("/sources"):
        response.update(status=415, json={"type": "urn:lorelibrary:problem:unsupported-media-type"})


@pytest.mark.parametrize(
    ("tamper", "first", "reason"),
    [
        (_tampered, "unknown", "content readback differs from the uploaded bytes"),
        (_rejected, "failed", "HTTP 415"),
    ],
)
def test_import_verification_stops_mutation_without_retry(tmp_path, tamper, first, reason):
    """RUN-01: a mismatched readback or refused upload stops the run; later steps are not_run."""
    write_bundle(tmp_path)
    plan = _runner("build_input_plan", tmp_path)
    calls, request = _spy(tamper)
    outcomes = _runner("execute_input_plan", plan, ENDPOINT, LIBRARY, request)
    first_import, later_import = outcomes["imports"]
    assert (first_import["disposition"], first_import["binding"]) == (first, None)
    assert reason in first_import["reason"]
    assert later_import["disposition"] == "not_run"
    assert outcomes["source_bindings"] == {"state": "partial", "items": []}
    assert outcomes["generation"]["disposition"] == outcomes["index"]["disposition"] == "not_run"
    assert all(
        step["disposition"] == "not_run"
        for case in outcomes["cases"]
        for step in (case["search"], case["ask"])
    )
    assert not [call for call in calls if call[1].endswith(("/wiki/generate", "/ask"))]
    assert (
        len([call for call in calls if call[0] == "POST" and call[1].endswith("/sources")]) == 1
    )  # no retry


def test_nonempty_library_is_refused_before_any_mutation(tmp_path):
    """RUN-01: a designated library that already holds sources is refused before the first upload."""
    write_bundle(tmp_path)
    plan = _runner("build_input_plan", tmp_path)

    def occupied(method, path, response):
        if method == "GET" and path.endswith("/sources"):
            response.update(json={"items": [{"id": str(uuid4())}]})

    calls, request = _spy(occupied)
    with pytest.raises(ValueError):
        _runner("execute_input_plan", plan, ENDPOINT, LIBRARY, request)
    assert [(call[0], call[1].rsplit("/", 1)[1]) for call in calls] == [("GET", "sources")]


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


def test_invalid_bundle_refuses_before_any_transport_call(tmp_path):
    """RUN-01: an invalid dataset with an otherwise valid endpoint aborts before any transport call."""
    calls, request = _spy()
    write_bundle(tmp_path)
    (tmp_path / "input" / "a.md").write_bytes(b"tampered after digest")  # digest mismatch
    with pytest.raises((ValueError, OSError)):
        _runner(
            "run_benchmark",
            bundle=tmp_path,
            endpoint=ENDPOINT,
            library_id=LIBRARY,
            capture_root=tmp_path / "cap",
            out_dir=tmp_path / "out",
            product_revision="91c461ed7a55c6d6659279bcc03f542318b5069e",
            execute=True,
            request_fn=request,
        )
    assert calls == []


def test_invalid_endpoint_refuses_before_any_transport_call(tmp_path):
    """RUN-01: a non-loopback endpoint with an otherwise valid dataset aborts before any transport call."""
    calls, request = _spy()
    write_bundle(tmp_path)
    with pytest.raises(ValueError):
        _runner(
            "run_benchmark",
            bundle=tmp_path,
            endpoint="http://example.com:8000",
            library_id=LIBRARY,
            capture_root=tmp_path / "cap",
            out_dir=tmp_path / "out",
            product_revision="91c461ed7a55c6d6659279bcc03f542318b5069e",
            execute=True,
            request_fn=request,
        )
    assert calls == []


def test_missing_execute_flag_refuses_before_any_transport_call(tmp_path):
    """INT-R03 / RUN-01: benchmark execution requires explicit execute=True before any transport call."""
    calls, request = _spy()
    write_bundle(tmp_path)
    with pytest.raises(ValueError):
        _runner(
            "run_benchmark",
            bundle=tmp_path,
            endpoint=ENDPOINT,
            library_id=LIBRARY,
            capture_root=tmp_path / "cap",
            out_dir=tmp_path / "out",
            product_revision="91c461ed7a55c6d6659279bcc03f542318b5069e",
            execute=False,
            request_fn=request,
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
    assert manifest["generation"]["disposition"] == "incomplete"


@pytest.mark.parametrize(
    ("question", "top_k", "status", "query"),
    [
        ("q" * 501, 5, "not_run", None),
        ("q" * 500, 5, "planned", "q" * 500),
        ("What is the limit?", 5, "planned", "What is the limit?"),
        ("What is the limit?", 20, "planned", "What is the limit?"),
    ],
)
def test_search_plan_respects_query_limit_without_truncation(question, top_k, status, query):
    """RUN-02: question > 500 chars marks direct Search not_run instead of truncating query."""
    decision = _runner("plan_case_search", question, top_k)
    assert decision["status"] == status
    assert decision.get("query") == query
