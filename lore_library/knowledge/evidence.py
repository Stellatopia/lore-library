"""Immutable private operation evidence store for LL-F47.

Stores strictly allowlisted, schema- and invariant-checked operation records under
``<root>/<library_id>/<operation_id>.json`` using atomic hard-link publication so
an existing record is never overwritten and a failed write never exposes a partial file.
"""

import json
import os
import re
from pathlib import Path

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

TOP_KEYS = {
    "schema_version",
    "artifact_type",
    "operation_id",
    "library_id",
    "kind",
    "started_at",
    "ended_at",
    "duration_ms",
    "outcome",
    "problem_type",
    "adapter",
    "turns",
}
ADAPTER_KEYS = {"name", "version", "model", "variant", "output_limit"}
TURN_KEYS = {
    "run_id",
    "purpose",
    "attempt",
    "previous_run_id",
    "started_at",
    "ended_at",
    "duration_ms",
    "launched",
    "outcome",
    "steps",
    "tool_calls",
    "finish_reason",
    "usage",
}
USAGE_KEYS = {"input", "output", "reasoning", "cache_read", "cache_write"}
COUNTER_KEYS = {"observed_sum", "reported_steps", "observed_steps"}

OUTCOMES_BY_KIND = {
    "ask": {"grounded", "insufficient_evidence", "failed"},
    "generate": {"complete", "incomplete", "failed"},
}
PURPOSES_BY_KIND = {
    "ask": {"answer"},
    "generate": {"plan", "article"},
}
LAUNCHED_OUTCOMES = {"completed", "failed"}


def _is_int(value):
    return type(value) is int


def _is_nonneg_int(value):
    return type(value) is int and value >= 0


def _require_uuid(value, label):
    if not isinstance(value, str) or not UUID_RE.match(value):
        raise ValueError(f"invalid {label}: {value!r}")
    return value


def _strict_loads(text):
    def reject_constant(token):
        raise ValueError(f"non-finite JSON constant: {token}")

    def reject_duplicates(pairs):
        obj = {}
        for key, val in pairs:
            if key in obj:
                raise ValueError(f"duplicate JSON key: {key}")
            obj[key] = val
        return obj

    return json.loads(text, parse_constant=reject_constant, object_pairs_hook=reject_duplicates)


def _validate_counter(counter, *, require_zero=False):
    if not isinstance(counter, dict) or set(counter) != COUNTER_KEYS:
        raise ValueError("invalid usage counter keys")
    observed_sum = counter["observed_sum"]
    reported = counter["reported_steps"]
    observed = counter["observed_steps"]
    if not _is_nonneg_int(reported) or not _is_nonneg_int(observed) or reported > observed:
        raise ValueError("invalid usage step counts")
    if reported == 0:
        if observed_sum is not None:
            raise ValueError("observed_sum must be null when reported_steps is 0")
    else:
        if not _is_nonneg_int(observed_sum):
            raise ValueError("observed_sum must be a non-negative integer when reported_steps > 0")
    if require_zero and (observed_sum is not None or reported != 0 or observed != 0):
        raise ValueError("pre-launch refusal must have zero usage counters")


def _validate_record(record):
    if not isinstance(record, dict) or set(record) != TOP_KEYS:
        raise ValueError("operation record keys do not match allowlist")
    if record["schema_version"] != 1 or not _is_int(record["schema_version"]):
        raise ValueError("unsupported operation schema_version")
    if record["artifact_type"] != "operation":
        raise ValueError("invalid artifact_type")
    _require_uuid(record["operation_id"], "operation_id")
    _require_uuid(record["library_id"], "library_id")

    kind = record["kind"]
    if kind not in OUTCOMES_BY_KIND:
        raise ValueError(f"invalid operation kind: {kind!r}")
    if record["outcome"] not in OUTCOMES_BY_KIND[kind]:
        raise ValueError(f"invalid outcome {record['outcome']!r} for kind {kind!r}")
    if not _is_nonneg_int(record["duration_ms"]):
        raise ValueError("duration_ms must be a non-negative integer")
    for ts in ("started_at", "ended_at"):
        if not isinstance(record[ts], str) or not record[ts]:
            raise ValueError(f"invalid {ts}")
    if record["problem_type"] is not None and not isinstance(record["problem_type"], str):
        raise ValueError("problem_type must be string or null")

    adapter = record["adapter"]
    if not isinstance(adapter, dict) or set(adapter) != ADAPTER_KEYS:
        raise ValueError("adapter keys do not match allowlist")

    turns = record["turns"]
    if not isinstance(turns, list) or not turns:
        raise ValueError("operation must have at least one turn")

    seen_runs = {}
    for turn in turns:
        if not isinstance(turn, dict) or set(turn) != TURN_KEYS:
            raise ValueError("turn keys do not match allowlist")
        run_id = _require_uuid(turn["run_id"], "run_id")
        if run_id in seen_runs:
            raise ValueError(f"duplicate run_id: {run_id}")
        purpose = turn["purpose"]
        if purpose not in PURPOSES_BY_KIND[kind]:
            raise ValueError(f"invalid turn purpose {purpose!r} for kind {kind!r}")
        attempt = turn["attempt"]
        if not _is_int(attempt) or attempt < 1:
            raise ValueError("attempt must be an integer >= 1")
        prev_id = turn["previous_run_id"]
        if attempt == 1:
            if prev_id is not None:
                raise ValueError("attempt 1 cannot have previous_run_id")
        else:
            if prev_id is None or prev_id not in seen_runs:
                raise ValueError("retry must reference an earlier turn in the same operation")
            prev = seen_runs[prev_id]
            if prev["purpose"] != purpose or prev["attempt"] != attempt - 1:
                raise ValueError("retry parent purpose or attempt mismatch")
        if not _is_nonneg_int(turn["duration_ms"]):
            raise ValueError("turn duration_ms must be a non-negative integer")

        launched = turn["launched"]
        if type(launched) is not bool:
            raise ValueError("launched must be a boolean")
        usage = turn["usage"]
        if not isinstance(usage, dict) or set(usage) != USAGE_KEYS:
            raise ValueError("usage keys do not match allowlist")
        if not launched:
            if (
                turn["outcome"] != "refused"
                or turn["steps"] is not None
                or turn["tool_calls"] is not None
                or turn["finish_reason"] is not None
            ):
                raise ValueError("pre-launch refusal turn has invalid execution fields")
            for counter in usage.values():
                _validate_counter(counter, require_zero=True)
        else:
            if turn["outcome"] not in LAUNCHED_OUTCOMES:
                raise ValueError(f"invalid launched turn outcome: {turn['outcome']!r}")
            if not _is_nonneg_int(turn["steps"]) or not _is_nonneg_int(turn["tool_calls"]):
                raise ValueError("launched turn requires non-negative integer steps and tool_calls")
            if turn["finish_reason"] is not None and not isinstance(turn["finish_reason"], str):
                raise ValueError("finish_reason must be string or null")
            for counter in usage.values():
                _validate_counter(counter, require_zero=False)

        seen_runs[run_id] = turn


def _check_root(root):
    root_path = Path(root)
    if root_path.is_symlink():
        raise ValueError("evidence root cannot be a symlink")
    if not root_path.exists() or not root_path.is_dir():
        raise OSError("evidence root must be an existing directory")
    return root_path


def write_operation(root, record):
    """Validate and atomically publish an immutable operation evidence record."""
    _validate_record(record)
    root_path = _check_root(root)
    library_id = record["library_id"]
    operation_id = record["operation_id"]

    lib_dir = root_path / library_id
    if lib_dir.is_symlink():
        raise ValueError("library evidence directory cannot be a symlink")
    if lib_dir.exists() and not lib_dir.is_dir():
        raise OSError("library evidence path is obstructed by a non-directory")
    lib_dir.mkdir(exist_ok=True)

    target = lib_dir / f"{operation_id}.json"
    if target.is_symlink() or target.exists():
        raise FileExistsError(f"operation record already exists: {operation_id}")

    payload = json.dumps(record, indent=2, ensure_ascii=False).encode("utf-8")
    tmp = lib_dir / f".{operation_id}.{os.getpid()}.part"
    try:
        with open(tmp, "xb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def read_operation(root, library_id, operation_id):
    """Read, validate, and verify identity of one persisted operation evidence record."""
    _require_uuid(library_id, "library_id")
    _require_uuid(operation_id, "operation_id")
    root_path = _check_root(root)
    lib_dir = root_path / library_id
    if lib_dir.is_symlink() or not lib_dir.is_dir():
        raise ValueError("library evidence directory is missing or invalid")
    target = lib_dir / f"{operation_id}.json"
    if target.is_symlink() or not target.is_file():
        raise ValueError("operation record is missing or invalid")
    record = _strict_loads(target.read_text(encoding="utf-8"))
    _validate_record(record)
    if record["library_id"] != library_id or record["operation_id"] != operation_id:
        raise ValueError("operation record identity does not match requested path")
    return record


def list_operations(root, library_id):
    """List all validated operation evidence records for a library in deterministic order."""
    _require_uuid(library_id, "library_id")
    root_path = _check_root(root)
    lib_dir = root_path / library_id
    if lib_dir.is_symlink():
        raise ValueError("library evidence directory cannot be a symlink")
    if not lib_dir.exists():
        return []
    if not lib_dir.is_dir():
        raise OSError("library evidence path is not a directory")
    records = []
    for path in sorted(lib_dir.glob("*.json")):
        if path.is_symlink():
            raise ValueError("symlink not allowed in evidence directory")
        records.append(read_operation(root_path, library_id, path.stem))
    return records
