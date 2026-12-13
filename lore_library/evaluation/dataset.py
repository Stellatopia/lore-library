"""Static local dataset and oracle loader for LL-F44.

Validates JSON decoding strictness, artifact identity, bundle-root confinement,
content digests, and semantic cross-references without mutating the bundle.
"""

import hashlib
from pathlib import Path

from lore_library import sources
from lore_library.evaluation._schema import strict_loads, validate_definition
from lore_library.problems import Problem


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
    key = span["document_key"]
    start = span["start_line"]
    end = span["end_line"]
    if key not in doc_lines:
        raise ValueError(f"unknown document_key: {key}")
    if end < start or end > doc_lines[key]:
        raise ValueError(f"invalid line range {start}-{end} for document {key}")


def load_dataset(root):
    """Load and validate ``(manifest, oracle)`` from a local dataset bundle directory."""
    root_path = Path(root)
    if root_path.is_symlink() or not root_path.is_dir():
        raise ValueError("dataset root must be a real directory")
    resolved_root = root_path.resolve()

    manifest_path = _confined_file(resolved_root, "dataset.json")
    manifest = strict_loads(manifest_path.read_bytes())
    validate_definition("Dataset", manifest)

    documents = manifest["documents"]
    if not documents:
        raise ValueError("dataset must declare at least one document")
    doc_lines = {}
    seen_paths = {manifest_path}
    for doc in documents:
        key = doc["key"]
        if key in doc_lines:
            raise ValueError(f"duplicate document key: {key}")
        file_path = _confined_file(resolved_root, doc["path"])
        if file_path in seen_paths:
            raise ValueError(f"duplicate or aliased document path: {doc['path']}")
        seen_paths.add(file_path)
        raw = file_path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != doc["sha256"]:
            raise ValueError(f"document digest mismatch for {key}")
        try:
            sources.validate_upload(doc["filename"], raw)
        except Problem as exc:
            raise ValueError(f"invalid upload document {key}: {exc.kind}") from exc
        doc_lines[key] = sources.count_lines(raw)

    seen_cases = set()
    for case in manifest["cases"]:
        cid = case["case_id"]
        if cid in seen_cases:
            raise ValueError(f"duplicate case_id: {cid}")
        if not case["question"].strip():
            raise ValueError(f"blank question for case {cid}")
        seen_cases.add(cid)

    oracle_ref = manifest["oracle"]
    oracle_path = _confined_file(resolved_root, oracle_ref["path"])
    if oracle_path in seen_paths:
        raise ValueError(f"oracle path aliases another bundle artifact: {oracle_ref['path']}")
    oracle_bytes = oracle_path.read_bytes()
    if hashlib.sha256(oracle_bytes).hexdigest() != oracle_ref["sha256"]:
        raise ValueError("oracle digest mismatch")

    oracle = strict_loads(oracle_bytes)
    validate_definition("Oracle", oracle)
    if oracle["artifact_id"] != oracle_ref["artifact_id"]:
        raise ValueError("oracle artifact_id mismatch")
    if oracle["dataset_id"] != manifest["dataset_id"]:
        raise ValueError("oracle dataset_id mismatch")
    if not oracle["rubric"].strip():
        raise ValueError("oracle rubric must not be blank")

    for unit_list_key in ("required_topics", "required_claims"):
        seen_units = set()
        for unit in oracle[unit_list_key]:
            uid = unit["unit_id"]
            if uid in seen_units:
                raise ValueError(f"duplicate {unit_list_key} unit_id: {uid}")
            seen_units.add(uid)
            for span in unit["evidence"]:
                _validate_span(span, doc_lines)

    oracle_case_ids = set()
    for ocase in oracle["cases"]:
        cid = ocase["case_id"]
        if cid in oracle_case_ids:
            raise ValueError(f"duplicate oracle case_id: {cid}")
        oracle_case_ids.add(cid)
        seen_claims = set()
        for claim in ocase["required_claims"]:
            uid = claim["unit_id"]
            if uid in seen_claims:
                raise ValueError(f"duplicate claim unit_id: {uid}")
            seen_claims.add(uid)
            for span in claim["evidence"]:
                _validate_span(span, doc_lines)
        expected_lines = ocase["expected_lines"]
        if expected_lines is not None:
            for span in expected_lines:
                _validate_span(span, doc_lines)
        relevance = ocase["relevance"]
        if relevance is not None:
            seen_rel = set()
            for judgment in relevance["judgments"]:
                uid = judgment["unit_id"]
                if not uid.strip() or uid in seen_rel:
                    raise ValueError(f"invalid or duplicate relevance unit_id: {uid}")
                seen_rel.add(uid)

    if oracle_case_ids != seen_cases:
        raise ValueError("oracle cases do not match dataset manifest cases")

    return manifest, oracle
