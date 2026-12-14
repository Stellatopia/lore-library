"""Explicit benchmark runner (PR #49 scope, approved by review 6334759625).

The runner projects a validated dataset bundle into a typed ``InputPlan`` that carries only
document bytes and case questions. The oracle never enters the plan, so evaluator-only material
cannot reach an execution request. Every transport call goes through the injected ``request_fn``
against a literal loopback endpoint; nothing is sent before validation succeeds.

One run publishes a private ``run_start`` before its first mutation and exactly one ``run_manifest``
after it. The manifest joins each executed step to the observation the service captured for it,
imported into the run's output directory by exact bytes; a step without a captured observation
keeps a null reference and is never credited with one.
"""

import hashlib
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from lore_library.evaluation import capture as capture_adapter
from lore_library.evaluation import replay
from lore_library.evaluation._schema import strict_loads
from lore_library.evaluation.dataset import load_dataset
from lore_library.knowledge.evidence import _validate_record

DEFAULT_TOP_K = 5
MAX_QUERY_CHARS = 500
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
# The fields every captured observation carries; full schema validation stays with the evaluator.
OBSERVATION_FIELDS = frozenset(
    {
        "schema_version",
        "artifact_type",
        "artifact_id",
        "library_id",
        "product_revision",
        "revision_provenance",
        "observed_at",
        "subject_kind",
        "subject_id",
        "dataset",
        "case_id",
        "operation_id",
        "operation_record",
        "disposition",
        "source_bindings",
        "snapshots",
        "published_snapshot_sha256",
        "retrievals",
        "reads",
        "attempted_references",
        "answer",
        "limitations",
        "source_inspections",
    }
)
PROBLEM_RE = re.compile(r"urn:lorelibrary:problem:([a-z0-9-]+)\Z")
OBSERVATION_HEADER = "x-lorelibrary-observation-id"


def _utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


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
    verified every digest. It holds the dataset's own reference, document key, display filename,
    exact bytes and, per case, the id, question and ``top_k``. No oracle locator, expected outcome,
    rubric or source annotation is included.
    """
    manifest, _oracle = load_dataset(bundle)
    bundle_root = Path(bundle)
    documents = []
    for document in manifest["documents"]:
        content = (bundle_root / document["path"]).read_bytes()
        documents.append(
            {
                "key": document["key"],
                "filename": document["filename"],
                "content": content,
                "sha256": _sha256(content),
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
    dataset_ref = {
        "artifact_id": manifest["artifact_id"],
        "path": "dataset.json",
        "sha256": _sha256((bundle_root / "dataset.json").read_bytes()),
    }
    return {"dataset_ref": dataset_ref, "documents": documents, "cases": cases}


def plan_case_search(question, top_k):
    """RUN-02: direct Search runs only when the question fits the 500-character query contract.

    A longer question is marked ``not_run`` rather than truncated or rewritten.
    """
    if len(question) > MAX_QUERY_CHARS:
        return {"status": "not_run", "query": None}
    return {"status": "planned", "query": question}


def _step(
    disposition,
    *,
    domain_outcome=None,
    problem_type=None,
    operation_id=None,
    operation_record=None,
    observation=None,
    reason=None,
):
    return {
        "disposition": disposition,
        "domain_outcome": domain_outcome,
        "problem_type": problem_type,
        "operation_id": operation_id,
        "operation_record": operation_record,
        "observation": observation,
        "reason": reason,
    }


def _body(response):
    body = response.get("json")
    return body if isinstance(body, dict) else {}


def _problem(response):
    """The public problem type of a refusal, or ``None`` when the body names none.

    The manifest keeps the full ``urn:lorelibrary:problem:<kind>`` type, as the integration schema
    requires of ``Step.problem_type``.
    """
    kind = _body(response).get("type")
    return kind if isinstance(kind, str) and PROBLEM_RE.fullmatch(kind) else None


def _outcome(response):
    """``completed`` for an HTTP 2xx answer, ``failed`` for a refusal, else ``unknown``."""
    status = response.get("status")
    if isinstance(status, int) and 200 <= status < 300:
        return "completed"
    if isinstance(status, int) and 400 <= status < 500:
        return "failed"
    return "unknown"


def _call(request_fn, method, path, **kwargs):
    """One transport call. A transport failure yields ``(None, reason)``: the outcome is unknown."""
    try:
        return request_fn(method, path, **kwargs), None
    except OSError:
        return None, "transport failure: no response was received"


def _refused(outcome, response, what):
    reason = f"{what} did not complete (HTTP {response.get('status')})"
    return _step(outcome, problem_type=_problem(response), reason=reason)


def _header(response, name):
    headers = response.get("headers") or {}
    for key, value in headers.items():
        if str(key).lower() == name:
            return value
    return None


def _import_document(document, prefix, library_id, request_fn):
    """Upload one document, then confirm identity, digest and content readback (RUN-01).

    Returns the import entry and its binding. Only an upload whose returned identity names the
    uploaded digest, whose content reads back byte-exact and whose identity is unique is
    ``completed``; anything after the request was sent is ``unknown``, never silently retried.
    """
    entry = {"document_key": document["key"], "disposition": "not_run", "binding": None, "reason": None}

    def refused(disposition, reason):
        entry.update(disposition=disposition, reason=reason)
        return entry, None

    response, failure = _call(
        request_fn,
        "POST",
        f"{prefix}/sources",
        params={"filename": document["filename"]},
        content=document["content"],
        headers={"Content-Type": "application/octet-stream"},
    )
    if failure:
        return refused("unknown", f"upload: {failure}")
    outcome = _outcome(response)
    if outcome != "completed":
        return refused(outcome, f"upload did not complete (HTTP {response.get('status')})")
    record = _body(response)
    source_id = record.get("id")
    if (
        not isinstance(source_id, str)
        or not UUID_RE.match(source_id)
        or record.get("sha256") != document["sha256"]
        or record.get("version") != 1
    ):
        return refused("unknown", "upload: the response does not name the uploaded content")
    response, failure = _call(request_fn, "GET", f"{prefix}/sources/{source_id}/content")
    if failure:
        return refused("unknown", f"content readback: {failure}")
    if response.get("status") != 200 or response.get("content") != document["content"]:
        return refused("unknown", "content readback differs from the uploaded bytes")
    # The upload record carries no line count; an authoritative resolve of its first line does.
    response, failure = _call(
        request_fn,
        "POST",
        f"{prefix}/sources/resolve",
        json={"source_ref": {"source_id": source_id, "start_line": 1, "end_line": 1}},
    )
    if failure:
        return refused("unknown", f"canonical resolve: {failure}")
    resolved = _body(response)
    line_count = resolved.get("line_count")
    if (
        response.get("status") != 200
        or resolved.get("status") != "resolved"
        or resolved.get("content_hash_verified") is not True
        or resolved.get("source_id") != source_id
        or resolved.get("library_id") != library_id
        or resolved.get("version") != 1
        or resolved.get("filename") != record.get("filename")
        or resolved.get("content_sha256") != document["sha256"]
        or not isinstance(line_count, int)
        or isinstance(line_count, bool)
        or line_count < 1
    ):
        return refused(
            "unknown", "canonical resolve does not confirm the uploaded identity, digest and line count"
        )
    binding = {
        "library_id": library_id,
        "source_id": source_id,
        "version": 1,
        "content_sha256": document["sha256"],
        "document_key": document["key"],
        "line_count": line_count,
        "verification": "verified",
    }
    entry.update(disposition="completed", binding=binding)
    return entry, binding


def _generate(prefix, request_fn, import_observation):
    """Generate once; the operation id is also the id of its captured publication observation."""
    response, failure = _call(request_fn, "POST", f"{prefix}/wiki/generate")
    if failure:
        return _step("unknown", reason=f"generation: {failure}")
    report = _body(response)
    operation_id = _uuid(report.get("operation_id"))
    common = _operation_evidence(import_observation, operation_id, "wiki")
    common["operation_id"] = operation_id
    if _outcome(response) != "completed":
        return {**_refused(_outcome(response), response, "generation"), **common}
    if report.get("published") is not True:
        outcome = report.get("status") if report.get("status") in ("complete", "incomplete") else None
        return _step(
            "failed",
            domain_outcome=outcome,
            reason=report.get("failure_reason") or "nothing was published",
            **common,
        )
    return _step("completed", domain_outcome="complete", **common)


def _verify_index(prefix, request_fn):
    """Verify the index is current; build it once explicitly when it is not (RUN-02)."""
    response, failure = _call(request_fn, "GET", f"{prefix}/index")
    if failure:
        return _step("unknown", reason=f"index status: {failure}")
    if _outcome(response) != "completed":
        return _refused(_outcome(response), response, "index status")
    if _body(response).get("current") is True:
        return _step("completed", domain_outcome="current")
    response, failure = _call(request_fn, "POST", f"{prefix}/index")
    if failure:
        return _step("unknown", reason=f"index build: {failure}")
    if _outcome(response) != "completed":
        return _refused(_outcome(response), response, "index build")
    response, failure = _call(request_fn, "GET", f"{prefix}/index")
    if failure:
        return _step("unknown", reason=f"index status: {failure}")
    if _outcome(response) == "completed" and _body(response).get("current") is True:
        return _step("completed", domain_outcome="current")
    return _step("failed", reason="the index is not current after one explicit build")


def _uuid(value):
    return value if isinstance(value, str) and UUID_RE.match(value) else None


def _observed(import_observation, artifact_id, subject_kind):
    """The reference of one credited captured observation, else ``None``."""
    if import_observation is None or not _uuid(artifact_id):
        return None
    return import_observation(artifact_id, subject_kind)[0]


def _operation_evidence(import_observation, operation_id, subject_kind):
    """Observation and operation-record references of one captured operation; null when uncredited."""
    observation, record = None, None
    if import_observation is not None and operation_id is not None:
        observation, record = import_observation(operation_id, subject_kind)
    return {"observation": observation, "operation_record": record}


def _search(prefix, case, request_fn, import_observation):
    response, failure = _call(
        request_fn, "POST", f"{prefix}/search", json={"query": case["question"], "top_k": case["top_k"]}
    )
    if failure:
        return _step("unknown", reason=f"search: {failure}")
    if _outcome(response) != "completed":
        return _refused(_outcome(response), response, "search")
    return _step(
        "completed",
        observation=_observed(import_observation, _header(response, OBSERVATION_HEADER), "search"),
    )


def _ask(prefix, case, request_fn, import_observation):
    response, failure = _call(request_fn, "POST", f"{prefix}/ask", json={"question": case["question"]})
    if failure:
        return _step("unknown", reason=f"ask: {failure}")
    report = _body(response)
    operation_id = _uuid(report.get("operation_id"))
    common = _operation_evidence(import_observation, operation_id, "ask")
    common["operation_id"] = operation_id
    if _outcome(response) != "completed":
        return {**_refused(_outcome(response), response, "ask"), **common}
    status = report.get("grounding_status")
    return _step(
        "completed",
        domain_outcome=status if status in ("grounded", "insufficient_evidence", "failed") else None,
        **common,
    )


def execute_input_plan(plan, endpoint, library_id, request_fn, import_observation=None):
    """Run the whole plan in order through ``request_fn`` and return the manifest's execution parts.

    Upload each document with readback; generate once; verify the index; then per case direct Search
    then Ask. Only the projected plan is used. Search is skipped for cases the query limit excludes;
    Ask is question-only and never carries ``top_k``. A failed setup leaves every later step
    ``not_run`` with no retry, and the run still ends in a manifest.
    """
    prefix = f"{endpoint.rstrip('/')}/v1/libraries/{library_id}"
    # The designated library must be empty: observed before any mutation, refused otherwise.
    for what, path in (("sources", "sources"), ("wiki", "wiki")):
        listing, failure = _call(
            request_fn, "GET", f"{prefix}/{path}", **({"params": {"limit": 1}} if what == "sources" else {})
        )
        if failure or listing.get("status") != 200 or not isinstance(_body(listing).get("items"), list):
            raise ValueError(f"the designated library's {what} could not be observed before execution")
        if _body(listing)["items"]:
            raise ValueError(f"the designated library is not empty: it already has {what}")

    imports, bindings, identities = [], [], set()
    for document in plan["documents"]:
        if imports and imports[-1]["disposition"] != "completed":
            imports.append(
                {
                    "document_key": document["key"],
                    "disposition": "not_run",
                    "binding": None,
                    "reason": "an earlier import did not complete",
                }
            )
            continue
        entry, binding = _import_document(document, prefix, library_id, request_fn)
        if binding is not None and binding["source_id"] in identities:
            entry.update(
                disposition="unknown", binding=None, reason="upload: two imports share one source identity"
            )
            binding = None
        imports.append(entry)
        if binding is not None:
            bindings.append(binding)
            identities.add(binding["source_id"])
    complete = len(bindings) == len(plan["documents"])
    source_bindings = {"state": "complete" if complete else "partial", "items": bindings}

    def not_run(reason):
        return _step("not_run", reason=reason)

    if not complete:
        generation, index = not_run("an import did not complete"), not_run("generation did not run")
    else:
        generation = _generate(prefix, request_fn, import_observation)
        index = (
            _verify_index(prefix, request_fn)
            if generation["disposition"] == "completed"
            else not_run("generation did not publish")
        )
    cases = []
    for case in plan["cases"]:
        if index["disposition"] != "completed":
            cases.append(
                {
                    "case_id": case["case_id"],
                    "search": not_run("no current index"),
                    "ask": not_run("no current index"),
                }
            )
            continue
        decision = plan_case_search(case["question"], case["top_k"])
        if decision["status"] == "planned":
            search = _search(prefix, case, request_fn, import_observation)
        else:
            search = _step("not_run", reason="query outside the 500-character search contract")
        cases.append(
            {
                "case_id": case["case_id"],
                "search": search,
                "ask": _ask(prefix, case, request_fn, import_observation),
            }
        )
    return {
        "source_bindings": source_bindings,
        "generation": generation,
        "index": index,
        "cases": cases,
        "imports": imports,
    }


def record_aborted_run(planned_cases, generation_status):
    """RUN-03: a setup/publication failure leaves every planned case ``not_run``, with no retry."""
    return {
        "generation": {"disposition": generation_status},
        "cases": [{"case_id": case_id, "status": "not_run"} for case_id in planned_cases],
    }


def _confined(bundle_root, output):
    """The bundle-relative POSIX path of a new output directory strictly inside the bundle."""
    relative = os.path.relpath(output.resolve(), bundle_root.resolve())
    if relative == "." or relative.startswith(".."):
        raise ValueError("the output directory must be a new directory inside the trusted bundle")
    return Path(relative).as_posix()


def _publish(output, base_rel, name, document):
    """Write one new run artifact exclusively and return its bundle-relative reference."""
    replay._publish_exclusive(
        output / name, json.dumps(document, indent=2, ensure_ascii=False).encode("utf-8")
    )
    return {
        "artifact_id": document["artifact_id"],
        "path": f"{base_rel}/{name}",
        "sha256": _sha256((output / name).read_bytes()),
    }


def _importer(capture_root, library_id, output, base_rel):
    """Import one captured observation by exact bytes; credit it only when its identity holds.

    An observation is credited when it is the captured artifact it claims to be: same id, this
    library, the subject kind the step expects, and an operation whose id equals the artifact id
    (a direct search has no operation). An operation observation must cite an operation record that
    exists under the capture root at its stated path with its stated digest; that record is imported
    beside the observations and becomes the step's resolvable ``operation_record``. Anything else is
    not credited: the step keeps null references.
    """
    root = Path(capture_root)

    def copy(raw, directory, artifact_id):
        target = output / directory / f"{artifact_id}.json"
        try:
            replay._publish_exclusive(target, raw)
        except FileExistsError:
            if target.is_symlink() or target.read_bytes() != raw:
                return None
        except OSError:
            return None
        return {
            "artifact_id": artifact_id,
            "path": f"{base_rel}/{directory}/{artifact_id}.json",
            "sha256": _sha256(raw),
        }

    def read(path):
        try:
            return (root / path).read_bytes()
        except OSError:
            return None

    def import_observation(artifact_id, subject_kind):
        if not _uuid(artifact_id):
            return None, None
        raw = read(f"v1/{library_id}/{artifact_id}.json")
        if raw is None:
            return None, None  # not captured: cannot be credited
        try:
            published = strict_loads(raw)
        except ValueError:
            return None, None
        if (
            not isinstance(published, dict)
            or set(published) != OBSERVATION_FIELDS
            or published.get("artifact_type") != "observation"
            or published.get("schema_version") != 1
            or published.get("artifact_id") != artifact_id
            or published.get("library_id") != library_id
            or published.get("subject_kind") != subject_kind
        ):
            return None, None
        operation = published.get("operation_id")
        cited = published.get("operation_record")
        if subject_kind == "search":
            if operation is not None or cited is not None:
                return None, None
            return copy(raw, "observations", artifact_id), None
        if (
            operation != artifact_id
            or published.get("subject_id") != artifact_id
            or not isinstance(cited, dict)
        ):
            return None, None
        expected = capture_adapter.operation_path(library_id, artifact_id)
        if cited.get("artifact_id") != artifact_id or cited.get("path") != expected:
            return None, None
        record_raw = read(expected)
        if record_raw is None or _sha256(record_raw) != cited.get("sha256"):
            return None, None
        try:
            operation_record = strict_loads(record_raw)
            _validate_record(operation_record)
        except (ValueError, TypeError, KeyError):
            return None, None
        if (
            operation_record["operation_id"] != artifact_id
            or operation_record["library_id"] != library_id
            or operation_record["kind"] != {"wiki": "generate", "ask": "ask"}.get(subject_kind)
        ):
            return None, None
        observation, record = (
            copy(raw, "observations", artifact_id),
            copy(record_raw, "operations", artifact_id),
        )
        return (observation, record) if observation and record else (None, None)

    return import_observation


def _limitations(execution):
    """A completed step whose observation was not captured is stated, never credited.

    Index verification has no observation of its own: the index it verified is the one the
    following searches and asks were captured against.
    """
    steps = [("generation", execution["generation"])]
    steps += [
        (f"case {case['case_id']} {kind}", case[kind])
        for case in execution["cases"]
        for kind in ("search", "ask")
    ]
    return [
        f"{label}: observation not captured"
        for label, step in steps
        if step["disposition"] == "completed" and step["observation"] is None
    ]


def run_benchmark(
    *, bundle, endpoint, library_id, capture_root, out_dir, product_revision, execute, request_fn
):
    """Validate everything before any transport call; refuse unless ``execute`` is explicitly true."""
    if execute is not True:
        raise ValueError("benchmark execution requires explicit execute=True")
    validate_endpoint(endpoint)
    library_id = str(library_id)
    if not UUID_RE.match(library_id):
        raise ValueError("library_id must be a canonical UUID")
    if not isinstance(product_revision, str) or not re.fullmatch(r"[0-9a-f]{40}", product_revision):
        raise ValueError("product_revision must be a 40-character commit")
    plan = build_input_plan(bundle)
    bundle_root, output = Path(bundle), Path(out_dir)
    base_rel = _confined(bundle_root, output)  # the output is new: never a replacement
    output.mkdir(parents=True, exist_ok=False)
    started_at, run_id = _utc_now(), str(uuid4())
    revision = {
        "library_id": library_id,
        "product_revision": product_revision,
        "revision_provenance": "declared",
    }
    run_start = {
        "schema_version": 1,
        "artifact_type": "run_start",
        "artifact_id": run_id,
        "dataset": plan["dataset_ref"],
        **revision,
        "started_at": started_at,
        "planned_cases": [case["case_id"] for case in plan["cases"]],
    }
    run_start_ref = _publish(output, base_rel, "run-start.json", run_start)  # before the first mutation
    execution = execute_input_plan(
        plan, endpoint, library_id, request_fn, _importer(capture_root, library_id, output, base_rel)
    )
    manifest = {
        "schema_version": 1,
        "artifact_type": "run_manifest",
        "artifact_id": str(uuid4()),
        "run_start": run_start_ref,
        "dataset": plan["dataset_ref"],
        **revision,
        "started_at": started_at,
        "ended_at": _utc_now(),
        **execution,
        "limitations": _limitations(execution),
    }
    _publish(output, base_rel, "run-manifest.json", manifest)
    return manifest
