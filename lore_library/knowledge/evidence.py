"""Immutable private operation evidence store for LL-F47.

Stores strictly allowlisted, schema- and invariant-checked operation records under
``<root>/<library_id>/<operation_id>.json`` using atomic hard-link publication so
an existing record is never overwritten and a failed write never exposes a partial file.
"""

import json
import os
import re
import secrets
from pathlib import Path

from lore_library.evaluation._schema import parse_utc_timestamp, strict_loads, validate_definition

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")

OUTCOMES_BY_KIND = {
    "ask": {"grounded", "insufficient_evidence", "failed", "unknown"},
    "generate": {"complete", "incomplete", "failed", "unknown"},
}
PURPOSES_BY_KIND = {
    "ask": {"answer"},
    "generate": {"plan", "article"},
}
LAUNCHED_OUTCOMES = {"completed", "failed", "unknown"}


def _is_nonneg_int(value):
    return type(value) is int and value >= 0


def _require_uuid(value, label):
    if not isinstance(value, str) or not UUID_RE.match(value):
        raise ValueError(f"invalid {label}: {value!r}")
    return value


def _validate_counter(counter, *, require_zero=False):
    observed_sum = counter["observed_sum"]
    reported = counter["reported_steps"]
    observed = counter["observed_steps"]
    if reported > observed:
        raise ValueError("reported_steps cannot exceed observed_steps")
    if reported == 0:
        if observed_sum is not None:
            raise ValueError("observed_sum must be null when reported_steps is 0")
    else:
        if not _is_nonneg_int(observed_sum):
            raise ValueError("observed_sum must be a non-negative integer when reported_steps > 0")
    if require_zero and (observed_sum is not None or reported != 0 or observed != 0):
        raise ValueError("pre-launch refusal must have zero usage counters")


def _validate_record(record):
    validate_definition("Operation", record)

    kind = record["kind"]
    if record["outcome"] not in OUTCOMES_BY_KIND[kind]:
        raise ValueError(f"invalid outcome {record['outcome']!r} for kind {kind!r}")
    if not record["adapter"]["name"].strip():
        raise ValueError("adapter.name must not be blank")

    seen_runs = {}
    for turn in record["turns"]:
        run_id = turn["run_id"]
        if run_id in seen_runs:
            raise ValueError(f"duplicate run_id: {run_id}")
        purpose = turn["purpose"]
        if purpose not in PURPOSES_BY_KIND[kind]:
            raise ValueError(f"invalid turn purpose {purpose!r} for kind {kind!r}")
        attempt = turn["attempt"]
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

        launched = turn["launched"]
        usage = turn["usage"]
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
            if turn["outcome"] != "unknown" and (
                not _is_nonneg_int(turn["steps"]) or not _is_nonneg_int(turn["tool_calls"])
            ):
                raise ValueError("launched turn requires non-negative integer steps and tool_calls")
            for counter in usage.values():
                _validate_counter(counter, require_zero=False)

        seen_runs[run_id] = turn


CAPTURE_ROOT_KEY = "LORE_LIBRARY_EVALUATION_CAPTURE_ROOT"
CAPTURE_LIBRARY_KEY = "LORE_LIBRARY_EVALUATION_LIBRARY_ID"


def capture_config_from_env(env):
    """Return ``{"capture_root", "library_id"}`` for a complete valid pair, ``None`` when disabled.

    Both keys absent disables private observation capture. A partial pair, a relative root, or a
    non-canonical library UUID refuses startup with ``ValueError``. Capture can only be enabled
    through the dedicated evaluation instance's environment, never by a request, header or tool.
    """
    root_raw = env.get(CAPTURE_ROOT_KEY)
    library_raw = env.get(CAPTURE_LIBRARY_KEY)
    if root_raw is None and library_raw is None:
        return None
    if root_raw is None or library_raw is None:
        raise ValueError("capture configuration is partial: both root and library are required")
    root = Path(root_raw)
    if not root.is_absolute():
        raise ValueError("capture root must be an absolute path")
    library_id = library_raw.strip() if isinstance(library_raw, str) else ""
    if not library_id or not UUID_RE.match(library_id):
        raise ValueError("capture library must be a canonical UUID")
    return {"capture_root": root, "library_id": library_id}


def _temp_path(lib_dir, operation_id):
    return lib_dir / f".{operation_id}.{os.getpid()}.{secrets.token_hex(8)}.part"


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
    tmp = _temp_path(lib_dir, operation_id)
    owned = False
    try:
        with open(tmp, "xb") as handle:
            owned = True
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(tmp, target)
    finally:
        if owned:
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
    record = strict_loads(target.read_bytes())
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
    records.sort(key=lambda rec: (parse_utc_timestamp(rec["started_at"]), rec["operation_id"]))
    return records
