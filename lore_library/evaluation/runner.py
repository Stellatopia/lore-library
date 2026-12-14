"""Explicit benchmark runner (PR #49 scope, approved by review 6334759625).

The runner projects a validated dataset bundle into a typed ``InputPlan`` that carries only
document bytes and case questions. The oracle never enters the plan, so evaluator-only material
cannot reach an execution request. Every transport call goes through the injected ``request_fn``
against a literal loopback endpoint; nothing is sent before validation succeeds.
"""

import hashlib
from pathlib import Path
from urllib.parse import urlsplit

from lore_library.evaluation.dataset import load_dataset

DEFAULT_TOP_K = 5
MAX_QUERY_CHARS = 500


def validate_endpoint(url):
    """Accept only a literal ``http`` loopback origin with an explicit port and no path but ``/``."""
    if not isinstance(url, str) or not url:
        raise ValueError("endpoint must be a non-empty string")
    if any(character.isspace() for character in url) or "\\" in url:
        raise ValueError("endpoint must not contain whitespace or backslashes")
    parts = urlsplit(url)
    if parts.scheme != "http":
        raise ValueError("endpoint must use http")
    if parts.username is not None or parts.password is not None:
        raise ValueError("endpoint must not carry userinfo")
    if parts.query or parts.fragment:
        raise ValueError("endpoint must not carry a query or fragment")
    if parts.path not in ("", "/"):
        raise ValueError("endpoint must not carry a path")
    if parts.hostname not in ("127.0.0.1", "::1"):
        raise ValueError("endpoint must be a literal loopback address")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("endpoint port is invalid") from exc
    if port is None:
        raise ValueError("endpoint must state an explicit port")
    return True


def build_input_plan(bundle):
    """Validate the bundle, then project it into an oracle-free ``InputPlan``.

    The plan is built from the manifest and the exact document bytes after the approved loader has
    verified every digest. It holds document key, display filename, exact bytes and, per case, the
    id, question and ``top_k``. No manifest or oracle locator, expected outcome, rubric or source
    annotation is included.
    """
    manifest, _oracle = load_dataset(bundle)
    bundle_root = Path(bundle)
    documents = []
    for document in manifest["documents"]:
        documents.append(
            {
                "key": document["key"],
                "filename": document["filename"],
                "content": (bundle_root / document["path"]).read_bytes(),
                "sha256": hashlib.sha256((bundle_root / document["path"]).read_bytes()).hexdigest(),
            }
        )
    cases = [
        {
            "case_id": case["case_id"],
            "question": case["question"],
            "top_k": case.get("top_k", DEFAULT_TOP_K),
        }
        for case in manifest["cases"]
    ]
    return {"documents": documents, "cases": cases}


def plan_case_search(question, top_k):
    """RUN-02: direct Search runs only when the question fits the 500-character query contract.

    A longer question is marked ``not_run`` rather than truncated or rewritten.
    """
    if len(question) > MAX_QUERY_CHARS:
        return {"status": "not_run", "query": None}
    return {"status": "planned", "query": question}


def execute_input_plan(plan, endpoint, library_id, request_fn):
    """Upload each document, then run direct Search then Ask per case, through ``request_fn``.

    Only the projected plan is used. Search is skipped for cases the query limit excludes; Ask is
    question-only and never carries ``top_k``.
    """
    base = endpoint.rstrip("/")
    prefix = f"{base}/v1/libraries/{library_id}"
    outcomes = {"uploads": [], "cases": []}
    for document in plan["documents"]:
        # The raw-source route takes an octet-stream body and the filename as a query parameter.
        upload = request_fn(
            "POST",
            f"{prefix}/sources",
            params={"filename": document["filename"]},
            content=document["content"],
            headers={"Content-Type": "application/octet-stream"},
        )
        outcomes["uploads"].append({"key": document["key"], "response": upload})
    for case in plan["cases"]:
        search = plan_case_search(case["question"], case["top_k"])
        entry = {"case_id": case["case_id"], "search": search, "ask": None}
        if search["status"] == "planned":
            entry["search_response"] = request_fn(
                "POST", f"{prefix}/search", json={"query": search["query"], "top_k": case["top_k"]}
            )
        entry["ask"] = request_fn("POST", f"{prefix}/ask", json={"question": case["question"]})
        outcomes["cases"].append(entry)
    return outcomes


def record_aborted_run(planned_cases, generation_status):
    """RUN-03: a setup/publication failure leaves every planned case ``not_run``, with no retry."""
    return {
        "generation": {"disposition": generation_status},
        "cases": [{"case_id": case_id, "status": "not_run"} for case_id in planned_cases],
    }


def run_benchmark(
    *, bundle, endpoint, library_id, capture_root, out_dir, product_revision, execute, request_fn
):
    """Validate everything before any transport call; refuse unless ``execute`` is explicitly true."""
    if execute is not True:
        raise ValueError("benchmark execution requires explicit execute=True")
    validate_endpoint(endpoint)
    plan = build_input_plan(bundle)
    return execute_input_plan(plan, endpoint, library_id, request_fn)
