"""Private observation capture (PR #49 scope, approved by review 6334759625).

Capture is configured only by the dedicated evaluation service instance's environment, never by a
request, header or model tool. Observations are published exclusively and immutably under
``<root>/v1/<library_uuid>/<observation_uuid>.json`` using the same principles as the operation
writer: an exclusive temporary file, ``os.link`` publication that never overwrites, and symlink
rejection on every path segment so a record cannot be redirected outside the private root.
"""

import hashlib
import json
import os
import secrets
from pathlib import Path

from lore_library.knowledge.evidence import UUID_RE
from lore_library.knowledge.evidence import capture_config_from_env as capture_config_from_env

SCORER_REVISION = "capture/0"
LAYOUT = "v1"


def build_snapshot(articles):
    """Build a Wiki snapshot manifest from the exact article content used by one retrieval.

    ``articles`` is an iterable of ``{"filename", "content"}`` mappings. The manifest is sorted by
    filename; each entry carries the SHA-256 of the exact UTF-8 bytes. The snapshot digest is the
    SHA-256 of the compact ASCII JSON of that list (sorted keys, no trailing newline), so two
    snapshots with the same filename but different bytes never collide.
    """
    manifest = []
    snapshot_articles = []
    for article in articles:
        content = article["content"]
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        manifest.append({"filename": article["filename"], "sha256": digest})
        snapshot_articles.append(
            {"filename": article["filename"], "content": content, "content_sha256": digest}
        )
    manifest.sort(key=lambda row: row["filename"])
    encoded = json.dumps(manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    snapshot_articles.sort(key=lambda row: row["filename"])
    return {"snapshot_sha256": hashlib.sha256(encoded).hexdigest(), "articles": snapshot_articles}


def _require_uuid(value, label):
    if not isinstance(value, str) or not UUID_RE.match(value):
        raise ValueError(f"observation {label} must be a canonical UUID")
    return value


def _reject_symlink_segments(root_path, segments):
    """Refuse when the root or any segment below it is a symlink; return the resolved directory."""
    current = root_path
    for segment in segments:
        if current.is_symlink():
            raise ValueError("capture path segment cannot be a symlink")
        current = current / segment
    if current.is_symlink():
        raise ValueError("capture path segment cannot be a symlink")
    return current


def _publish_exclusive(target, payload):
    """Publish ``payload`` to ``target`` without ever overwriting an existing path."""
    if target.is_symlink() or target.exists():
        raise FileExistsError(f"observation record already exists: {target.name}")
    tmp = target.parent / f".{target.stem}.{os.getpid()}.{secrets.token_hex(8)}.part"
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


def operation_path(library_id, operation_id):
    """Capture-root-relative locator of an operation record copy: ``v1/<library>/operations/<id>.json``."""
    return f"{LAYOUT}/{library_id}/operations/{operation_id}.json"


def write_operation_copy(root, library_id, operation_id, raw):
    """Publish the exact bytes of an operation record under the private capture root, immutably.

    A run verifies and imports the record an observation cites from here. The same exclusive
    publication and symlink rejection as for observations apply.
    """
    _require_uuid(library_id, "library_id")
    _require_uuid(operation_id, "operation_id")
    root_path = Path(root)
    if root_path.is_symlink():
        raise ValueError("capture root cannot be a symlink")
    if not root_path.exists() or not root_path.is_dir():
        raise OSError("capture root must be an existing directory")
    directory = _reject_symlink_segments(root_path, (LAYOUT, library_id, "operations"))
    if directory.exists() and not directory.is_dir():
        raise OSError("capture operations path is obstructed by a non-directory")
    (root_path / LAYOUT).mkdir(exist_ok=True)
    (root_path / LAYOUT / library_id).mkdir(exist_ok=True)
    directory.mkdir(exist_ok=True)
    _reject_symlink_segments(root_path, (LAYOUT, library_id, "operations"))
    _publish_exclusive(directory / f"{operation_id}.json", raw)
    return operation_path(library_id, operation_id)


def write_observation(root, observation):
    """Publish one observation record immutably and return its path.

    The record's ``artifact_id`` names the file and its ``library_id`` names the directory; both
    must be canonical UUIDs. The caller is responsible for schema validity of the record body.
    """
    root_path = Path(root)
    if root_path.is_symlink():
        raise ValueError("capture root cannot be a symlink")
    if not root_path.exists() or not root_path.is_dir():
        raise OSError("capture root must be an existing directory")

    artifact_id = _require_uuid(observation.get("artifact_id"), "artifact_id")
    library_id = _require_uuid(observation.get("library_id"), "library_id")

    # v1 and v1/<library> are created by the writer; refuse if any existing segment is a symlink.
    library_dir = _reject_symlink_segments(root_path, (LAYOUT, library_id))
    if library_dir.exists() and not library_dir.is_dir():
        raise OSError("capture library path is obstructed by a non-directory")

    (root_path / LAYOUT).mkdir(exist_ok=True)
    library_dir.mkdir(exist_ok=True)
    # Re-check after creation: a concurrent or pre-existing symlink must not redirect the write.
    _reject_symlink_segments(root_path, (LAYOUT, library_id))

    target = library_dir / f"{artifact_id}.json"
    payload = json.dumps(observation, indent=2, ensure_ascii=False).encode("utf-8")
    _publish_exclusive(target, payload)
    return target
