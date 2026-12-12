"""Static local dataset and oracle loader for LL-F44.

Validates JSON decoding strictness, artifact identity, bundle-root confinement,
content digests, and semantic cross-references without mutating the bundle.
"""

import hashlib
import json
import re
from pathlib import Path

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _is_int(value):
    return type(value) is int


def _strict_loads(data):
    def reject_constant(token):
        raise ValueError(f"non-finite JSON constant: {token}")

    def reject_duplicates(pairs):
        obj = {}
        for key, val in pairs:
            if key in obj:
                raise ValueError(f"duplicate JSON key: {key}")
            obj[key] = val
        return obj

    return json.loads(
        data.decode("utf-8"),
        parse_constant=reject_constant,
        object_pairs_hook=reject_duplicates,
    )


def _confined_file(root, rel_path):
    if not isinstance(rel_path, str) or not rel_path:
        raise ValueError("artifact path must be a non-empty string")
    candidate = Path(rel_path)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise ValueError(f"path escapes bundle root: {rel_path}")
    current = root
    for part in candidate.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"symlink not allowed in bundle: {rel_path}")
    resolved = current.resolve()
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise ValueError(f"confined regular file required: {rel_path}")
    return resolved


def _validate_span(span, doc_lines):
    if not isinstance(span, dict):
        raise ValueError("evidence span must be an object")
    key = span.get("document_key")
    start = span.get("start_line")
    end = span.get("end_line")
    if key not in doc_lines:
        raise ValueError(f"unknown document_key: {key}")
    if not _is_int(start) or not _is_int(end) or start < 1 or end < start or end > doc_lines[key]:
        raise ValueError(f"invalid line range {start}-{end} for document {key}")


def load_dataset(root):
    """Load and validate ``(manifest, oracle)`` from a local dataset bundle directory."""
    root_path = Path(root)
    if root_path.is_symlink() or not root_path.is_dir():
        raise ValueError("dataset root must be a real directory")
    resolved_root = root_path.resolve()

    manifest_path = _confined_file(resolved_root, "dataset.json")
    manifest = _strict_loads(manifest_path.read_bytes())
    if not isinstance(manifest, dict):
        raise ValueError("dataset manifest must be an object")
    if manifest.get("schema_version") != 1 or not _is_int(manifest.get("schema_version")):
        raise ValueError("unsupported dataset schema_version")
    if manifest.get("artifact_type") != "dataset":
        raise ValueError("invalid dataset artifact_type")
    for field in ("artifact_id", "dataset_id"):
        if not isinstance(manifest.get(field), str) or not UUID_RE.match(manifest[field]):
            raise ValueError(f"invalid dataset {field}")

    documents = manifest.get("documents")
    if not isinstance(documents, list) or not documents:
        raise ValueError("dataset must declare at least one document")
    doc_lines = {}
    seen_paths = set()
    for doc in documents:
        if not isinstance(doc, dict):
            raise ValueError("document entry must be an object")
        key = doc.get("key")
        if not isinstance(key, str) or not key.strip() or key in doc_lines:
            raise ValueError(f"invalid or duplicate document key: {key}")
        expected_sha = doc.get("sha256")
        if not isinstance(expected_sha, str) or not SHA256_RE.match(expected_sha):
            raise ValueError(f"invalid document sha256 for {key}")
        file_path = _confined_file(resolved_root, doc.get("path"))
        if file_path in seen_paths:
            raise ValueError(f"duplicate document path: {doc.get('path')}")
        seen_paths.add(file_path)
        raw = file_path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected_sha:
            raise ValueError(f"document digest mismatch for {key}")
        doc_lines[key] = len(raw.splitlines())

    cases = manifest.get("cases")
    if not isinstance(cases, list):
        raise ValueError("dataset cases must be a list")
    case_ids = []
    seen_cases = set()
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("case entry must be an object")
        cid = case.get("case_id")
        question = case.get("question")
        if not isinstance(cid, str) or not cid.strip() or cid in seen_cases:
            raise ValueError(f"invalid or duplicate case_id: {cid}")
        if not isinstance(question, str) or not question.strip():
            raise ValueError(f"blank question for case {cid}")
        if "top_k" in case:
            top_k = case["top_k"]
            if not _is_int(top_k) or not 1 <= top_k <= 20:
                raise ValueError(f"invalid top_k for case {cid}: {top_k}")
        seen_cases.add(cid)
        case_ids.append(cid)

    oracle_ref = manifest.get("oracle")
    if not isinstance(oracle_ref, dict):
        raise ValueError("dataset missing oracle reference")
    oracle_id = oracle_ref.get("artifact_id")
    oracle_sha = oracle_ref.get("sha256")
    if not isinstance(oracle_id, str) or not UUID_RE.match(oracle_id):
        raise ValueError("invalid oracle artifact_id")
    if not isinstance(oracle_sha, str) or not SHA256_RE.match(oracle_sha):
        raise ValueError("invalid oracle sha256")
    oracle_path = _confined_file(resolved_root, oracle_ref.get("path"))
    oracle_bytes = oracle_path.read_bytes()
    if hashlib.sha256(oracle_bytes).hexdigest() != oracle_sha:
        raise ValueError("oracle digest mismatch")

    oracle = _strict_loads(oracle_bytes)
    if not isinstance(oracle, dict):
        raise ValueError("oracle must be an object")
    if oracle.get("schema_version") != 1 or not _is_int(oracle.get("schema_version")):
        raise ValueError("unsupported oracle schema_version")
    if oracle.get("artifact_type") != "oracle":
        raise ValueError("invalid oracle artifact_type")
    if oracle.get("artifact_id") != oracle_id:
        raise ValueError("oracle artifact_id mismatch")
    if oracle.get("dataset_id") != manifest["dataset_id"]:
        raise ValueError("oracle dataset_id mismatch")

    for unit_list_key in ("required_topics", "required_claims"):
        units = oracle.get(unit_list_key, [])
        if not isinstance(units, list):
            raise ValueError(f"oracle {unit_list_key} must be a list")
        seen_units = set()
        for unit in units:
            if not isinstance(unit, dict):
                raise ValueError(f"oracle {unit_list_key} entry must be an object")
            uid = unit.get("unit_id")
            if not isinstance(uid, str) or not uid.strip() or uid in seen_units:
                raise ValueError(f"invalid or duplicate unit_id: {uid}")
            seen_units.add(uid)
            for span in unit.get("evidence", []):
                _validate_span(span, doc_lines)

    oracle_cases = oracle.get("cases")
    if not isinstance(oracle_cases, list):
        raise ValueError("oracle cases must be a list")
    oracle_case_ids = set()
    for ocase in oracle_cases:
        if not isinstance(ocase, dict):
            raise ValueError("oracle case must be an object")
        cid = ocase.get("case_id")
        if not isinstance(cid, str) or cid in oracle_case_ids:
            raise ValueError(f"invalid or duplicate oracle case_id: {cid}")
        oracle_case_ids.add(cid)
        seen_claims = set()
        for claim in ocase.get("required_claims", []):
            uid = claim.get("unit_id")
            if not isinstance(uid, str) or not uid.strip() or uid in seen_claims:
                raise ValueError(f"invalid or duplicate claim unit_id: {uid}")
            seen_claims.add(uid)
            for span in claim.get("evidence", []):
                _validate_span(span, doc_lines)
        for span in ocase.get("expected_lines", []):
            _validate_span(span, doc_lines)
        relevance = ocase.get("relevance")
        if relevance is not None:
            if not isinstance(relevance, dict):
                raise ValueError("oracle relevance must be an object or null")
            seen_rel = set()
            for judgment in relevance.get("judgments", []):
                uid = judgment.get("unit_id")
                if not isinstance(uid, str) or not uid.strip() or uid in seen_rel:
                    raise ValueError(f"invalid or duplicate relevance unit_id: {uid}")
                seen_rel.add(uid)

    if oracle_case_ids != seen_cases:
        raise ValueError("oracle cases do not match dataset manifest cases")

    return manifest, oracle
