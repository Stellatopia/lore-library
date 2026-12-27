"""Manual build and rebuild of a knowledge network's LightRAG index (issue #150).

A rebuild reads only the selected libraries and the ``approved`` source mappings of one network
from the phase-2 schema and the ``files`` storage. Only a source that is also effective for this
live version (every current network has approved it, issue #472) is fed (issue #474); a raw source
is fed from its parsed body, a Wiki article only when every cited source is effective and verifies
against the library, and relations only when their article and every evidence source are effective
and current. A source that is no longer current, changed or unreadable is skipped with its derived
content. Derived content that mixes a non-effective source is skipped; every skip is named with its
reason in the build report.

Each rebuild uses a new generation and flat, network-unique ``file_source`` names
(``stellatopia-item-<hash>-g<generation>``): LightRAG v1.5.8 keeps only the basename, so a flat
unique name is the identity it returns. LightRAG also rejects text whose bytes it already holds
under another filename, so every fed document starts with one synthetic header line carrying its
``file_source`` (``[lorelibrary-index] <file_source>``); identical source content then differs
across libraries and generations. ``strip_index_header`` removes that line for readback
comparison. The earlier generation's documents are deleted from LightRAG only after every new
document in the snapshot was processed. Before publishing, reconcile changes to approved content
in the same generation. A failed build pauses network queries until a rebuild succeeds. Initial
feed failures clean up partial writes. If publication cannot be verified, retain receipts for the
next rebuild when document ownership or validity is uncertain. The
personal library storage and API are never read, written or paused by this module.

LightRAG returns ``<SEP>``-joined ``file_path`` values for entities and relationships found in
several documents; ``query`` resolves each one against the current trusted generation. An item
that names a document of a library removed after the build (issue #463) is rejected and named
while the other items survive, and a mixed item naming removed and kept documents together is
rejected whole instead of being shown with its kept sources only. A source the build never
recorded is still refused as untrusted, so the whole response is refused only for material the
build does not know at all.

Single-source updates reuse the readable generation and publish an approved raw document only
after LightRAG processing and a second approval check. Both update paths run on demand.

Only documents of libraries currently selected in the network form the usable set of the latest
build: documents of a library removed from the network stay recorded, with their track and
document identities and ``deleted_at`` unset, for later remote cleanup, but are left out of
status and index queries. A rebuild drops items collected for a library removed before its build
is recorded, and removing a library is refused while a build is running.

Removing a library (``remove_library``) also deletes that network's recorded copies of the
library from LightRAG right away, one recorded document at a time and only after the remote
document matches the recorded identity; each item's outcome and actual duration are recorded on
the document row and in the removal result. ``cleanup_removed_library`` retries only the items
that are still not deleted, and skips a library that was associated again (issue #464).

A deleted network's still undeleted copies were preserved in ``network_index_cleanup`` when the
network row was removed (issue #485). ``cleanup_deleted_network`` consumes that pending list
(issue #486): the network row must already be gone, each copy is verified remotely under its
recorded identity before any deletion is requested, a copy that a live network still records or
whose remote identity cannot be proven is refused without a delete request, one successful
deletion removes its pending row and one failure keeps the row with the recorded reason, and a
rerun processes only what is still pending — across restarts, and even though the deleted
network itself no longer exists. A fully cleaned list reports nothing and sends no request.
``NetworkIndexService.delete_network`` runs that cleanup once after the deleting transaction
committed: a refusal or a rollback issues no remote request, and a failed cleanup cannot
revive the deleted network.
"""

import hashlib
import json
import logging
import posixpath
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from lore_library.citations import parse_article, verify_article
from lore_library.config import connect_database
from lore_library.library_disk import LibraryError
from lore_library.network.lightrag import LightRAGError, TextInsertRejected, named_document_id
from lore_library.network.service import (
    SNAPSHOT_FIELDS,
    NetworkError,
    NetworkService,
    _library_id,
    _lock_library_membership,
)

MAX_REBUILD_CATCHUPS = 3
RELATIONS_FILE = "lore/relations.jsonl"
CHUNK_SEPARATOR = "<SEP>"
ITEM_PREFIX = "stellatopia-item-"
INDEX_HEADER_PREFIX = "[lorelibrary-index] "
BUILD_COLUMNS = (
    "id::text, network_id::text, generation, status, documents_total, documents_succeeded, "
    "documents_failed, skipped, error, started_at, finished_at"
)
DOCUMENT_COLUMNS = (
    "build_id::text, network_id::text, generation, item_key, kind, library_id, source_id, path, "
    "content_sha256, file_source, track_id, document_id, status, error, deleted_at, "
    "cleanup_error, cleanup_ms"
)
MUTABLE_DOCUMENT_FIELDS = frozenset({"track_id", "document_id", "status", "error", "incremental_attempt"})
UNSET = object()
CLEANUP_SELECT = (
    "network_id::text, generation, item_key, kind, library_id, source_id, path, "
    "content_sha256, file_source, track_id, document_id, status, error, cleanup_error, "
    "incremental_attempt, build_id::text, recorded_at, naming_version"
)


@dataclass(frozen=True)
class Item:
    """One approved document to feed LightRAG."""

    item_key: str
    kind: str
    library_id: str
    source_id: str | None
    path: str
    text: str


def network_uuid(value):
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        raise NetworkError("invalid-input", "network_id is not a UUID") from None


def file_source(network, item_key, generation):
    """The flat, network-unique LightRAG ``file_source`` of one item in one generation."""
    digest = hashlib.sha256(f"{network}:{item_key}".encode()).hexdigest()[:24]
    return f"{ITEM_PREFIX}{digest}-g{generation}"


def index_header(file_source_name):
    """The synthetic first line that keeps identical content unique across libraries and generations."""
    return f"{INDEX_HEADER_PREFIX}{file_source_name}\n"


def indexed_text(text, file_source_name):
    """The text actually sent to LightRAG: the synthetic header line followed by the document."""
    return index_header(file_source_name) + text


def strip_index_header(text, file_source_name):
    """``text`` without the synthetic header of ``file_source_name``, for readback comparison."""
    header = index_header(file_source_name)
    return text[len(header) :] if isinstance(text, str) and text.startswith(header) else text


def _raw_text(library, source_id, expected_digest):
    try:
        body = library.source(source_id)
    except LibraryError:
        raise NetworkError("source-unverified", "source body cannot be read") from None
    digest = hashlib.sha256(body).hexdigest()
    if digest != expected_digest:
        raise NetworkError("source-unverified", "source content digest differs from the approved mapping")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise NetworkError("source-unverified", "source body is not UTF-8") from None
    if not text.strip():
        raise NetworkError("source-unverified", "source body is empty")
    return text


def _instant(value):
    return (
        None
        if value is None
        else value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    )


def _require_network(conn, network):
    if conn.execute("SELECT 1 FROM public.network WHERE id = %s", (network,)).fetchone() is None:
        raise NetworkError("network-not-found", str(network))


def _selected_libraries(conn, network):
    return sorted(
        row[0]
        for row in conn.execute(
            "SELECT library_id FROM public.network_library WHERE network_id = %s", (network,)
        ).fetchall()
    )


def _build_report(row):
    return {
        "build_id": row[0],
        "network_id": row[1],
        "generation": row[2],
        "status": row[3],
        "documents_total": row[4],
        "documents_succeeded": row[5],
        "documents_failed": row[6],
        "skipped": row[7] if isinstance(row[7], list) else [],
        "error": row[8],
        "started_at": _instant(row[9]),
        "finished_at": _instant(row[10]),
    }


def _document(row):
    return {
        "build_id": row[0],
        "network_id": row[1],
        "generation": row[2],
        "item_key": row[3],
        "kind": row[4],
        "library_id": row[5],
        "source_id": row[6],
        "path": row[7],
        "content_sha256": row[8],
        "file_source": row[9],
        "track_id": row[10],
        "document_id": row[11],
        "status": row[12],
        "error": row[13],
        "deleted_at": _instant(row[14]),
        "cleanup_error": row[15],
        "cleanup_ms": row[16],
    }


def _public_document(document):
    return {
        key: document[key]
        for key in (
            "generation",
            "item_key",
            "kind",
            "library_id",
            "source_id",
            "path",
            "content_sha256",
            "file_source",
        )
    }


class NetworkIndexService:
    """Rebuild, report and query the LightRAG index of one knowledge network.

    ``conninfo`` is the runtime connection to the migrated network schema; ``libraries`` is the
    open-library accessor (as ``files_api.OpenLibraries``) shared with ``NetworkService``; and
    ``lightrag`` is a configured ``LightRAGClient``.
    """

    def __init__(self, conninfo, libraries, lightrag):
        self.conninfo = conninfo
        self.libraries = libraries
        self.lightrag = lightrag
        self.network = NetworkService(conninfo, libraries)

    # -- status -------------------------------------------------------------------------------

    def status(self, network_id):
        """The current index state and the latest build with its actual per-document outcome."""
        network = network_uuid(network_id)
        with connect_database(self.conninfo) as conn:
            _require_network(conn, network)
            selected = _selected_libraries(conn, network)
            row = conn.execute(
                f"SELECT {BUILD_COLUMNS} FROM public.network_index_build "
                "WHERE network_id = %s ORDER BY generation DESC LIMIT 1",
                (network,),
            ).fetchone()
            if row is None or not selected:
                return {
                    "network_id": str(network),
                    "state": "paused",
                    "generation": None,
                    "latest_build": None,
                    "documents": [],
                }
            documents = [
                _document(one)
                for one in conn.execute(
                    f"SELECT {DOCUMENT_COLUMNS} FROM public.network_index_document "
                    "WHERE build_id = %s AND library_id = ANY(%s) ORDER BY item_key",
                    (row[0], selected),
                ).fetchall()
            ]
        build = _build_report(row)
        ready = build["status"] == "succeeded"
        return {
            "network_id": str(network),
            "state": "ready" if ready else "paused",
            "generation": build["generation"] if ready else None,
            "latest_build": build,
            "documents": documents,
        }

    # -- build and rebuild --------------------------------------------------------------------

    @contextmanager
    def _approved_write(self, conn, network, library_id, source_id, snapshot, item=None):
        library = self.libraries.get(library_id)
        with library.locked(), conn.transaction():
            if not conn.execute(
                "SELECT 1 FROM public.network WHERE id = %s FOR UPDATE", (network,)
            ).fetchone():
                raise NetworkError("network-not-found", str(network))
            _lock_library_membership(conn, library_id)
            conn.execute(
                "SELECT network_id FROM public.network_library WHERE library_id = %s "
                "ORDER BY network_id FOR SHARE",
                (library_id,),
            )
            if item is not None and snapshot is None:
                # A removal has no approving vote. Revalidate the complete replacement
                # under the same membership lock as publication, including all live votes.
                mappings = self.network.list_mappings(network, library_id=library_id, status="approved")
                items = self.library_items(library_id, mappings)
                if item.kind == "raw" or item not in items or any(i.source_id == source_id for i in items):
                    raise NetworkError("derived-item-changed", item.path)
                yield item.text
                return
            current = conn.execute(
                "SELECT recorded_at FROM public.network_source WHERE network_id = %s AND library_id = %s "
                "AND source_id = %s",
                (network, library_id, source_id),
            ).fetchone()
            if current is None or snapshot.get("recorded_at") != _instant(current[0]):
                raise NetworkError("source-not-approved", source_id)
            live = self.network._live_source(library, source_id)
            if any(
                field not in snapshot
                or type(snapshot[field]) is not type(live[field])
                or snapshot[field] != live[field]
                for field in SNAPSHOT_FIELDS
            ):
                raise NetworkError("source-changed", source_id)
            state = self.network._approval_state(conn, library_id, live)
            if str(network) not in state["network_ids"]:
                raise NetworkError("source-not-approved", source_id)
            if item is None:
                yield _raw_text(library, source_id, live["content_sha256"])
            elif item in self._affected_items(network, library_id, source_id):
                yield item.text
            else:
                raise NetworkError("derived-item-changed", item.path)

    def _affected_items(self, network, library_id, source_id):
        """Compare today's published library with and without the triggering vote.

        The existing collector verifies complete articles and assembles one whole-library
        relations document. Only a change attributable to this source is submitted.
        """
        approved = [
            m
            for m in self.network.list_mappings(str(network), library_id=library_id, status="approved")
            if str(network)
            in self.network.source_approval(library_id, m["source_id"], m["version"])["network_ids"]
        ]
        before = {
            i
            for i in self.library_items(library_id, [m for m in approved if m["source_id"] != source_id])
            if i.kind != "raw"
        }
        return [i for i in self.library_items(library_id, approved) if i.kind != "raw" and i not in before]

    def index_derived(self, network_id, library_id, source_id, snapshot):
        """Update each published Wiki or relation summary newly eligible through this source."""
        network = network_uuid(network_id)
        with (
            connect_database(self.conninfo) as conn,
            self._approved_write(conn, network, library_id, source_id, snapshot),
        ):
            items = self._affected_items(network, library_id, source_id)
        first_error = None
        for item in items:
            try:
                self._index_item(network, library_id, source_id, snapshot, item)
            except (NetworkError, LightRAGError) as error:
                first_error = first_error or error
        if first_error is not None:
            raise first_error

    def index_source(self, network_id, library_id, source_id, snapshot):
        """Append one raw source using the target network's approved mapping as its snapshot."""
        network = network_uuid(network_id)
        if not isinstance(snapshot, dict) or (
            snapshot.get("network_id"),
            snapshot.get("library_id"),
            snapshot.get("source_id"),
            snapshot.get("status"),
        ) != (str(network), library_id, source_id, "approved"):
            raise NetworkError("invalid-approval-snapshot", "expected this network's approved source mapping")
        return self._index_item(network, library_id, source_id, snapshot.copy())

    def _index_item(self, network, library_id, source_id, snapshot, item=None):
        key = item.item_key if item else f"raw:{library_id}:{source_id}"
        with connect_database(self.conninfo) as conn, ExitStack() as outcome:
            conn.autocommit = True
            # Serialize retries of this item across processes; readers and membership changes
            # never take this session lock. Closing the connection releases it after a crash.
            conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 467))", (f"{network}:{key}",))
            with self._approved_write(conn, network, library_id, source_id, snapshot, item):
                build_id, doc, fresh = self._reserve_item(conn, network, key, snapshot, item)
                key = doc["item_key"]
                name = doc["file_source"]
                if doc["status"] == "processed":
                    if doc["document_id"] != named_document_id(name) or not doc["track_id"]:
                        raise LightRAGError("recorded document identity does not match the indexed source")
                    self._check_remote_owner(conn, name, doc["track_id"], doc["document_id"])
            if doc["status"] == "processed":
                if item:
                    self._cleanup_other_versions(conn, doc)
                return doc
            outcome.enter_context(self._record_source_error(conn, build_id, key))
            with conn.transaction():
                # Retain the database locks against simultaneous cleanup until the track is
                # durable. Release the library lock before any HTTP call so its readers can run.
                with self._approved_write(conn, network, library_id, source_id, snapshot, item) as text:
                    self._require_current_build(conn, network, build_id)
                header = index_header(name)
                attempt = doc["incremental_attempt"]
                track = doc["track_id"] or (attempt or {}).get("receipt")
                listed = False
                if not fresh:
                    track, listed = self._locate_track(name, track)
                if (attempt or {}).get("deleting"):
                    if track and track != attempt["deleting"]:
                        raise LightRAGError("LightRAG track changed during deletion")
                    remaining = self.lightrag.track_status(
                        attempt["deleting"], file_source=name, header=header
                    )
                    if listed and not remaining:
                        raise LightRAGError("LightRAG lists the document but its deletion track is empty")
                    if remaining:
                        # The acknowledged deletion stalled. Finish the identity-checked cleanup
                        # before submitting anything else under this filename.
                        self._delete_remote(dict(doc, track_id=attempt["deleting"]))
                    track, attempt = None, None
                if not track:
                    if attempt is not None:
                        raise LightRAGError("LightRAG submission is not yet visible")
                    # Commit intent independently before POST. Even a lost response or a
                    # crash before its receipt is recorded must not lead to another upload.
                    self._mark_document(build_id, key, track_id=None, incremental_attempt=Jsonb({}))
                    try:
                        track = self.lightrag.insert_text(indexed_text(text, name), name)
                    except TextInsertRejected as error:
                        self._mark_document(build_id, key, incremental_attempt=None, error=str(error))
                        raise
                    conn.execute(
                        "UPDATE public.network_index_document SET incremental_attempt = %s "
                        "WHERE build_id = %s AND item_key = %s",
                        (Jsonb({"receipt": track}), build_id, key),
                    )

            def remember_verified_track():
                # The list (or POST response) alone cannot attest the track. Store it only
                # after polling returns the matching row, before waiting for processing.
                with conn.transaction():
                    self._check_remote_owner(conn, name, track, named_document_id(name))
                    conn.execute(
                        "UPDATE public.network_index_document SET track_id = %s "
                        "WHERE build_id = %s AND item_key = %s AND status = 'pending' AND deleted_at IS NULL",
                        (track, build_id, key),
                    )

            result = self.lightrag.wait_processed(
                track, file_source=name, header=header, on_verified=remember_verified_track
            )
            if result["status"] != "processed":
                # Remove only this failed attempt. The durable pending row lets a retry find an
                # accepted upload even when a submission or deletion response was lost.
                with conn.transaction():
                    self._check_remote_owner(conn, name, track, result["document_id"])
                    self._require_current_build(conn, network, build_id)
                self._delete_remote(dict(doc, track_id=track, document_id=result["document_id"]))
                self._mark_document(
                    build_id, key, track_id=None, incremental_attempt=None, error=result["error"]
                )
                raise LightRAGError(result["error"] or "document processing failed")
            with self._approved_write(conn, network, library_id, source_id, snapshot, item):
                self._require_current_build(conn, network, build_id)
                self._check_remote_owner(conn, name, track, result["document_id"])
                row = conn.execute(
                    "UPDATE public.network_index_document SET status = 'processed', "
                    "track_id = %s, document_id = %s, incremental_attempt = NULL, error = NULL "
                    "WHERE build_id = %s AND item_key = %s AND status = 'pending' AND deleted_at IS NULL "
                    f"RETURNING {DOCUMENT_COLUMNS}",
                    (track, result["document_id"], build_id, key),
                ).fetchone()
                if row is None:
                    raise NetworkError("index-document-changed", source_id)
                retired = 0
                if item:
                    # Publish the replacement and withdraw the previous receipt in the same commit.
                    # Remote cleanup may be slow; pending documents never supply query evidence.
                    retired = conn.execute(
                        "UPDATE public.network_index_document SET status = 'pending' WHERE build_id = %s "
                        "AND library_id = %s AND kind = %s AND path = %s AND item_key <> %s "
                        "AND status = 'processed' AND deleted_at IS NULL",
                        (build_id, library_id, item.kind, item.path, key),
                    ).rowcount
                conn.execute(
                    "UPDATE public.network_index_build "
                    "SET documents_succeeded = documents_succeeded + 1 - %s "
                    "WHERE id = %s",
                    (retired, build_id),
                )
            published = _document(row)
            if item:
                self._cleanup_other_versions(conn, published)
            return published

    def _cleanup_other_versions(self, conn, published):
        # Called under this logical item's session lock, including on a retry of a successful
        # publish. A failed deletion leaves the old named receipt pending and retryable.
        rows = conn.execute(
            f"SELECT {DOCUMENT_COLUMNS} FROM public.network_index_document WHERE build_id = %s "
            "AND library_id = %s AND kind = %s AND path = %s AND item_key <> %s "
            "AND status = 'pending' AND deleted_at IS NULL",
            (
                published["build_id"],
                published["library_id"],
                published["kind"],
                published["path"],
                published["item_key"],
            ),
        ).fetchall()
        for row in rows:
            previous = _document(row)
            started = time.monotonic()
            try:
                self._check_cleanup_identity(published["network_id"], published["generation"], previous)
                self._delete_remote(previous, verify_named=True)
            except LightRAGError as error:
                self._record_cleanup_failure(previous, str(error), round((time.monotonic() - started) * 1000))
                raise
            self._retire_document(conn, previous, started)

    @staticmethod
    def _retire_document(conn, doc, started):
        # A replaced receipt was already withdrawn from the success count at publication.
        # A source removed outright still counts until the remote deletion is confirmed.
        with conn.transaction():
            row = conn.execute(
                "UPDATE public.network_index_document SET deleted_at = now(), cleanup_error = NULL, "
                "cleanup_ms = %s WHERE build_id = %s AND item_key = %s AND deleted_at IS NULL "
                "RETURNING status",
                (round((time.monotonic() - started) * 1000), doc["build_id"], doc["item_key"]),
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE public.network_index_build SET documents_total = documents_total - 1, "
                    "documents_succeeded = documents_succeeded - %s WHERE id = %s",
                    (int(row[0] == "processed"), doc["build_id"]),
                )

    @staticmethod
    @contextmanager
    def _record_source_error(conn, build_id, key):
        # Keep the pending receipt retryable. The item lock still belongs to this attempt.
        try:
            yield
        except (LightRAGError, NetworkError) as error:
            conn.execute(
                "UPDATE public.network_index_document SET error = %s WHERE build_id = %s "
                "AND item_key = %s AND status = 'pending' AND deleted_at IS NULL",
                (str(error), build_id, key),
            )
            raise

    @staticmethod
    def _reserve_item(conn, network, key, snapshot, item):
        library_id = item.library_id if item else snapshot["library_id"]
        build = conn.execute(
            "SELECT id, generation, status FROM public.network_index_build "
            "WHERE network_id = %s ORDER BY generation DESC LIMIT 1",
            (network,),
        ).fetchone()
        if build is None:
            # Start with an empty readable set. A pending item is never query evidence.
            build = conn.execute(
                "INSERT INTO public.network_index_build "
                "(id, network_id, generation, status, finished_at) "
                "VALUES (%s, %s, 1, 'succeeded', now()) RETURNING id, generation, status",
                (uuid4(), network),
            ).fetchone()
        if build[2] != "succeeded":
            raise NetworkError("index-paused", "a manual rebuild must succeed first")
        if item:
            kind, path, source_id = item.kind, item.path, None
            digest, version = hashlib.sha256(item.text.encode()).hexdigest(), "derived"
            # A replacement needs a separate receipt until it is ready to displace the old
            # document. Reuse an existing receipt, including one from a manual rebuild.
            stored = conn.execute(
                "SELECT item_key FROM public.network_index_document WHERE build_id = %s "
                "AND kind = %s AND library_id = %s AND path = %s "
                "AND content_sha256 = %s AND deleted_at IS NULL",
                (build[0], kind, library_id, path, digest),
            ).fetchone()
            key = stored[0] if stored else f"{item.item_key}:{uuid4()}"
        else:
            digest, path, kind = snapshot["content_sha256"], snapshot["path"], "raw"
            source_id, version = snapshot["source_id"], snapshot["version"]
            # Keep earlier receipts for ownership checks. A new membership may start a fresh
            # remote identity only after cleanup confirms deletion of every previous raw copy.
            previous = conn.execute(
                "SELECT item_key, deleted_at, recorded_at < %s FROM public.network_index_document "
                "WHERE build_id = %s AND kind = 'raw' AND library_id = %s AND source_id = %s "
                "ORDER BY deleted_at NULLS FIRST LIMIT 1",
                (snapshot["recorded_at"], build[0], library_id, source_id),
            ).fetchone()
            if previous:
                previous_key, deleted_at, predates_mapping = previous
                if deleted_at is not None:
                    key = f"{key}:{uuid4()}"
                elif predates_mapping:
                    raise NetworkError("index-document-changed", source_id)
                else:
                    key = previous_key
        name = file_source(network, f"{key}:{version}:{digest}", build[1])
        # The raw copy's flat name mixes the approved version into the derivation (issue
        # #486): record it, so the deleted network's cleanup can recompute the name exactly.
        # A derived item names the literal ``derived`` as its version basis and needs no
        # column; a rebuild-form copy derives without any version at all.
        naming_version = version if kind == "raw" else None
        fresh = conn.execute(
            "INSERT INTO public.network_index_document "
            "(build_id, network_id, generation, item_key, kind, "
            "library_id, source_id, path, content_sha256, file_source, status, naming_version) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s) "
            "ON CONFLICT (build_id, item_key) DO NOTHING RETURNING item_key",
            (
                build[0],
                network,
                build[1],
                key,
                kind,
                library_id,
                source_id,
                path,
                digest,
                name,
                naming_version,
            ),
        ).fetchone()
        if fresh:
            conn.execute(
                "UPDATE public.network_index_build SET documents_total = documents_total + 1 WHERE id = %s",
                (build[0],),
            )
        row = conn.execute(
            f"SELECT {DOCUMENT_COLUMNS}, incremental_attempt FROM public.network_index_document "
            "WHERE build_id = %s AND item_key = %s",
            (build[0], key),
        ).fetchone()
        doc = _document(row)
        if doc["deleted_at"] or doc["content_sha256"] != digest or doc["path"] != path:
            raise NetworkError("index-document-changed", source_id)
        if doc["file_source"] not in (name, file_source(network, key, build[1])):
            raise NetworkError("index-document-changed", source_id)
        if doc["status"] != "processed":
            doc["incremental_attempt"] = row[-1]
        return build[0], doc, bool(fresh)

    @staticmethod
    def _check_remote_owner(conn, name, track_id, document_id):
        # Across connections, the same remote track cannot be claimed for two local items.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 4671))", (track_id,))
        if conn.execute(
            "SELECT 1 FROM public.network_index_document WHERE file_source <> %s "
            "AND (track_id = %s OR document_id = %s) LIMIT 1",
            (name, track_id, document_id),
        ).fetchone():
            raise LightRAGError("LightRAG identity is already recorded for another item")

    @staticmethod
    def _require_current_build(conn, network, build_id, status="succeeded"):
        row = conn.execute(
            "SELECT id, status FROM public.network_index_build WHERE network_id = %s "
            "ORDER BY generation DESC LIMIT 1",
            (network,),
        ).fetchone()
        if row != (build_id, status):
            raise NetworkError("index-paused", "the readable generation changed")

    def rebuild(self, network_id):
        """Build or rebuild the network index and return the recorded build report."""
        network = network_uuid(network_id)
        items, skipped = self._collect(str(network))
        with connect_database(self.conninfo) as conn, conn.transaction():
            # A delete that committed while this rebuild waited on the row must refuse the
            # build here, before any build row or remote submission: a clear retry signal
            # instead of a foreign-key failure on the gone network row.
            if (
                conn.execute("SELECT 1 FROM public.network WHERE id = %s FOR UPDATE", (network,)).fetchone()
                is None
            ):
                raise NetworkError("network-not-found", str(network))
            selected = set(_selected_libraries(conn, network))
            kept = []
            for item in items:
                if item.library_id in selected:
                    kept.append(item)
                else:
                    skipped.append(
                        {
                            "library_id": item.library_id,
                            "kind": item.kind,
                            "path": item.path,
                            "reason": "library-not-selected",
                        }
                    )
            items = kept
            generation = conn.execute(
                "SELECT COALESCE(MAX(generation), 0) + 1 FROM public.network_index_build "
                "WHERE network_id = %s",
                (network,),
            ).fetchone()[0]
            build_id = uuid4()
            conn.execute(
                "INSERT INTO public.network_index_build "
                "(id, network_id, generation, status, documents_total, skipped) "
                "VALUES (%s, %s, %s, 'running', %s, %s)",
                (build_id, network, generation, len(items), Jsonb(skipped)),
            )
            entries = self._reserve_build_items(conn, network, build_id, generation, items)

        succeeded, failure = self._feed_build(build_id, entries)
        cleanup_errors = []
        if failure is None:
            cleanup_errors = self._delete_older_documents(network, generation)
            if cleanup_errors:
                failure = ("old_generation_cleanup_failed", "; ".join(cleanup_errors))
        if failure is not None:
            with connect_database(self.conninfo) as conn, conn.transaction():
                conn.execute(
                    "UPDATE public.network_index_document SET status = 'failed', error = %s "
                    "WHERE build_id = %s AND status = 'pending'",
                    (f"not attempted: {failure[1]}", build_id),
                )
            cleanup_errors.extend(self._delete_build_documents(network, build_id))
            message = f"{failure[0]}: {failure[1]}"
            if cleanup_errors:
                message += f"; cleanup failed: {'; '.join(cleanup_errors)}"
            with connect_database(self.conninfo) as conn:
                return self._finish_build(conn, build_id, "failed", succeeded, message)

        # A successful older-generation cleanup can itself overlap a final vote.
        # Never publish on the strength of the list taken before remote I/O.
        try:
            return self._publish_rebuild(network, build_id, generation, entries, skipped)
        except (LibraryError, LightRAGError, NetworkError, psycopg.Error) as error:
            # Keep receipts for a retry. In particular, don't retry a refused deletion
            # through generic failure cleanup without its ownership and revision checks.
            with connect_database(self.conninfo) as conn:
                return self._finish_build(conn, build_id, "failed", 0, f"publication failed: {error}")

    @staticmethod
    def _reserve_build_items(conn, network, build_id, generation, items, used=()):
        entries = []
        for item in items:
            key = item.item_key
            # A changed relations summary can reuse its logical path but not an old receipt.
            if key in used:
                key = f"{key}:{uuid4()}"
            name = file_source(network, key, generation)
            conn.execute(
                "INSERT INTO public.network_index_document "
                "(build_id, network_id, generation, item_key, kind, library_id, source_id, path, "
                "content_sha256, file_source, status) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending')",
                (
                    build_id,
                    network,
                    generation,
                    key,
                    item.kind,
                    item.library_id,
                    item.source_id,
                    item.path,
                    hashlib.sha256(item.text.encode("utf-8")).hexdigest(),
                    name,
                ),
            )
            entries.append({"item": item, "key": key, "file_source": name})
        return entries

    def _feed_build(self, build_id, entries):
        succeeded = 0
        failure = None
        for entry in entries:
            item, key = entry["item"], entry["key"]
            try:
                track_id = self.lightrag.insert_text(
                    indexed_text(item.text, entry["file_source"]), entry["file_source"]
                )
            except LightRAGError as error:
                failure = ("insert_failed", str(error))
                self._mark_document(build_id, key, status="failed", error=str(error))
                break
            self._mark_document(build_id, key, track_id=track_id)
            try:
                result = self.lightrag.wait_processed(track_id)
            except LightRAGError as error:
                failure = ("processing_failed", str(error))
                self._mark_document(build_id, key, track_id=track_id, status="failed", error=str(error))
                break
            if result["status"] != "processed":
                message = result.get("error") or "document processing failed"
                failure = ("processing_failed", message)
                self._mark_document(
                    build_id,
                    key,
                    track_id=track_id,
                    document_id=result.get("document_id"),
                    status="failed",
                    error=message,
                )
                break
            self._mark_document(
                build_id,
                key,
                track_id=track_id,
                document_id=result["document_id"],
                status="processed",
            )
            succeeded += 1
        return succeeded, failure

    def _publish_rebuild(self, network, build_id, generation, entries, skipped):
        staged = {entry["item"]: entry["key"] for entry in entries}
        used = set(staged.values())
        removed = [entry for entry in skipped if entry["reason"] == "library-not-selected"]
        # Bound repeated changes. A failed generation stays paused and can be retried.
        for attempt in range(MAX_REBUILD_CATCHUPS + 1):
            selected = sorted(row["library_id"] for row in self.network.list_libraries(str(network)))
            with ExitStack() as locks, connect_database(self.conninfo) as conn, conn.transaction():
                # Same order as incremental publication. Hold through the success commit,
                # never across a remote request.
                libraries = {key: self.libraries.get(key) for key in selected}
                for library in libraries.values():
                    locks.enter_context(library.locked())
                conn.execute("SELECT 1 FROM public.network WHERE id = %s FOR UPDATE", (network,))
                self._require_current_build(conn, network, build_id, "running")
                if _selected_libraries(conn, network) != selected:
                    continue
                for key in selected:
                    _lock_library_membership(conn, key)
                current, reasons = self._collect_selected(str(network), selected)
                valid = set(current)
                stale = [item for item in staged if item not in valid]
                missing = [item for item in current if item not in staged]
                conn.execute(
                    "UPDATE public.network_index_build SET documents_total = %s, skipped = %s WHERE id = %s",
                    (len(current), Jsonb(removed + reasons), build_id),
                )
                if not missing and not stale:
                    return self._finish_build(conn, build_id, "succeeded", len(current), None)
                if attempt == MAX_REBUILD_CATCHUPS:
                    raise NetworkError("rebuild-inputs-changed")
                revisions = {key: library.revision() for key, library in libraries.items()}
                batch = self._reserve_build_items(conn, network, build_id, generation, missing, used)
            for item in stale:
                if not self._discard_staged(network, build_id, generation, item, staged[item], revisions):
                    break  # The library changed during remote lookup. Recheck before deleting.
                del staged[item]
            _, failure = self._feed_build(build_id, batch)
            if failure:
                raise LightRAGError(": ".join(failure))
            staged.update((entry["item"], entry["key"]) for entry in batch)
            used.update(entry["key"] for entry in batch)
        raise NetworkError("rebuild-inputs-changed")

    def _discard_staged(self, network, build_id, generation, item, key, revisions):
        with connect_database(self.conninfo) as conn:
            row = conn.execute(
                f"SELECT {DOCUMENT_COLUMNS} FROM public.network_index_document "
                "WHERE build_id = %s AND item_key = %s AND network_id = %s AND generation = %s "
                "AND status = 'processed' AND deleted_at IS NULL",
                (build_id, key, network, generation),
            ).fetchone()
        if not row or item.library_id not in revisions:
            raise NetworkError("rebuild-document-changed", key)
        doc = _document(row)
        if (
            doc["file_source"] != file_source(network, key, generation)
            or doc["kind"] != item.kind
            or doc["library_id"] != item.library_id
            or doc["source_id"] != item.source_id
            or doc["path"] != item.path
            or doc["content_sha256"] != hashlib.sha256(item.text.encode()).hexdigest()
            or not doc["track_id"]
            or not doc["document_id"]
        ):
            raise NetworkError("rebuild-document-changed", key)
        started = time.monotonic()
        try:
            self._delete_remote(doc, verify_named=True, revision=revisions[item.library_id], running=True)
        except NetworkError as error:
            if error.reason == "library-changed":
                return False
            raise
        except LightRAGError as error:
            self._record_cleanup_failure(doc, str(error), round((time.monotonic() - started) * 1000))
            raise
        self._mark_deleted(doc)
        return True

    def _mark_document(self, build_id, item_key, **fields):
        if not fields or not set(fields) <= MUTABLE_DOCUMENT_FIELDS:
            raise ValueError("unsupported document fields")
        assignments = ", ".join(f"{column} = %s" for column in fields)
        with connect_database(self.conninfo) as conn, conn.transaction():
            conn.execute(
                f"UPDATE public.network_index_document SET {assignments} "
                "WHERE build_id = %s AND item_key = %s",
                (*fields.values(), build_id, item_key),
            )

    @staticmethod
    def _finish_build(conn, build_id, status, succeeded, error):
        conn.execute(
            "UPDATE public.network_index_build SET status = %s, documents_succeeded = %s, "
            "documents_failed = documents_total - %s, error = %s, finished_at = now() "
            "WHERE id = %s",
            (status, succeeded, succeeded, error, build_id),
        )
        row = conn.execute(
            f"SELECT {BUILD_COLUMNS} FROM public.network_index_build WHERE id = %s", (build_id,)
        ).fetchone()
        return _build_report(row)

    # -- removal and targeted cleanup ----------------------------------------------------------

    def update_selected(self, mappings):
        """Index only the mappings returned by the committed first selection of this library."""
        for mapping in mappings:
            try:
                self._update_mapping(mapping)
            except (LightRAGError, NetworkError, LibraryError, psycopg.Error):
                logging.getLogger(__name__).exception(
                    "Incremental update failed for source %s", mapping["source_id"]
                )

    def _update_mapping(self, mapping):
        args = mapping["network_id"], mapping["library_id"], mapping["source_id"], mapping
        self.index_source(*args)
        self.index_derived(*args)

    def update_activated(self, result):
        """Index each network in a committed release, continuing if an individual target fails."""
        voted = result["mapping"]
        for target in result["activated_network_ids"]:
            try:
                rows = self.network.voted_mappings(
                    target, library_id=voted["library_id"], source_id=voted["source_id"]
                )
                for mapping in rows:
                    if mapping["released"] and all(mapping[key] == voted[key] for key in SNAPSHOT_FIELDS):
                        self._update_mapping(mapping)
            except (LightRAGError, NetworkError, LibraryError, psycopg.Error):
                logging.getLogger(__name__).exception("Incremental update failed for network %s", target)

    def cleanup_source(self, result: dict) -> list[str]:
        """Retry a committed remove/expire result. Never replay an old list of remote IDs."""
        library_id = result["library_id"]
        source_id = result["source"]["id"]
        library = self.libraries.get(library_id)
        try:
            if library.record(source_id)["status"] == "current":
                return []
        except LibraryError as error:
            if error.reason != "source-not-found":
                raise
        paths = set(result["affected_articles"]) | set(result["deleted_articles"])
        # Expiry may find an article already marked for recompilation by a previous expiry.
        for record in library.articles():
            sources = record["frontmatter"].get("sources")
            if isinstance(sources, list) and result["source"]["path"] in sources:
                paths.add(record["path"])
        with connect_database(self.conninfo) as conn:
            targets = conn.execute(
                "SELECT network_id FROM public.network_library WHERE library_id = %s", (library_id,)
            ).fetchall()
        failures = []
        for (network,) in targets:
            try:
                self._clean_source_in_network(network, library, library_id, source_id, paths, failures)
            except (LibraryError, NetworkError, psycopg.Error) as error:
                failures.append(f"{network}: 索引清理未完成 ({type(error).__name__})")
        return failures

    def _clean_source_in_network(self, network, library, library_id, source_id, paths, failures):
        status = self.status(network)
        documents = [
            d
            for d in status["documents"]
            if not d["deleted_at"]
            and d["library_id"] == library_id
            and (
                d["source_id"] == source_id
                or d["kind"] == "relations"
                or (d["kind"] == "wiki" and d["path"] in paths)
            )
        ]
        if not documents:
            return
        if status["state"] != "ready":
            raise NetworkError("index-paused")
        mappings = self.network.list_mappings(network, library_id=library_id, status="approved")
        source = next((m for m in mappings if m["source_id"] == source_id), None)
        if not source:
            if any(doc["source_id"] == source_id for doc in documents):
                raise NetworkError("source-not-mapped")
            return
        revision = library.revision()
        items, skipped = [], []
        self._collect_library(library_id, mappings, items, skipped)
        if any(item.source_id == source_id for item in items):
            return
        current = {(i.kind, i.path): i for i in items if i.kind != "raw"}
        uncertain = {
            s["path"]
            for s in skipped
            if s["reason"]
            in ("unreadable_article", "unreadable_source", "invalid_relation_row", "citation_check_failed")
        }
        for doc in documents:
            item = current.get((doc["kind"], doc["path"]))
            if item and hashlib.sha256(item.text.encode()).hexdigest() == doc["content_sha256"]:
                continue
            started = time.monotonic()
            try:
                self._check_cleanup_identity(network, status["generation"], doc, source)
                if library.revision() != revision:
                    raise NetworkError("library-changed")
                if doc["path"] in uncertain or (uncertain and doc["kind"] == "relations"):
                    raise NetworkError("unverified-library-content")
                if item:
                    self._index_item(network, library_id, source_id, None, item)
                else:
                    self._delete_remote(doc, verify_named=True, revision=revision)
                    with connect_database(self.conninfo) as conn:
                        self._retire_document(conn, doc, started)
            except (LightRAGError, NetworkError, LibraryError) as error:
                self._record_cleanup_failure(doc, str(error), round((time.monotonic() - started) * 1000))
                failures.append(f"{network}: {doc['path']} 索引清理未完成 ({error})")

    @staticmethod
    def _check_cleanup_identity(network, generation, doc, source=None):
        kind, key = doc["kind"], doc["item_key"]
        raw = kind == "raw"
        base = f"{kind}:{doc['library_id']}:{source['source_id'] if raw else doc['path']}"
        version = source["version"] if raw else "derived"
        name = file_source(network, f"{key}:{version}:{doc['content_sha256']}", generation)
        if (
            doc["network_id"] != str(network)
            or doc["generation"] != generation
            or (raw and (doc["path"] != source["path"] or doc["content_sha256"] != source["content_sha256"]))
            or (key != base and not key.startswith(base + ":"))
            or doc["file_source"] not in (file_source(network, key, generation), name)
            or (doc["status"] == "processed" and (not doc["track_id"] or not doc["document_id"]))
        ):
            raise LightRAGError("source cleanup cannot prove document ownership")

    def remove_library(self, network_id, library_id, *, on_activated=None):
        """Remove the library from the network, then clean up its index documents there.

        The membership and mappings are removed by ``NetworkService.remove_library``; afterwards
        this network's recorded raw, wiki and relations documents of the library are deleted from
        LightRAG one by one (issue #464). Only documents this module recorded with matching track
        and remote identities are deleted; the personal library, its originals and every other
        network's copies are never touched. A document that cannot be proven to be this build's
        copy is left in place with its error recorded. Repeating the call retries only the items
        that are still not deleted, so a rerun after a failure is safe, and a library that was
        associated again is skipped whole instead of deleting its newly built documents.
        """
        network = network_uuid(network_id)
        result = self.network.remove_library(
            str(network), library_id, on_activated=on_activated or self.update_activated
        )
        result["cleanup"] = self._cleanup_library_documents(network, result["library_id"])
        return result

    def cleanup_removed_library(self, network_id, library_id):
        """Retry the targeted cleanup of a removed library's index documents in this network.

        Only documents that are still recorded and not yet deleted are processed, so a rerun
        after a failure never repeats a finished deletion. A library that was associated again
        is skipped whole instead of deleting its newly built documents.
        """
        network = network_uuid(network_id)
        with connect_database(self.conninfo) as conn:
            _require_network(conn, network)
        return self._cleanup_library_documents(network, library_id)

    def removed_library_cleanup(self, network_id, library_id):
        """The recorded index documents of ``library_id`` in this network, for the page's cleanup
        view (issue #465).

        A library the network selects again is reported as empty: its documents belong to the
        current build, not to a removal. Every row keeps its ``deleted_at``, ``cleanup_error``
        and ``cleanup_ms`` so the page can show what finished, what failed and how long it took.
        """
        network = network_uuid(network_id)
        library_id = _library_id(library_id)
        with connect_database(self.conninfo) as conn:
            _require_network(conn, network)
            if library_id in _selected_libraries(conn, network):
                return []
            rows = conn.execute(
                f"SELECT {DOCUMENT_COLUMNS} FROM public.network_index_document "
                "WHERE network_id = %s AND library_id = %s ORDER BY generation, item_key",
                (network, library_id),
            ).fetchall()
        return [_document(row) for row in rows]

    def pending_cleanup(self, network_id):
        """The pending remote cleanup recorded for ``network_id`` (issue #485).

        The record survives the network's own deletion, so this read does not require the
        network row: a deleted network's still undeleted copies — all generations, failed
        builds and detached libraries included — stay listed with their attribution, failure
        basis, originating build and verbatim ``incremental_attempt`` receipt state until a
        later targeted cleanup removes them remotely. A recorded receipt is provenance, never
        a deletion authorization: a copy whose receipt is unverified stays listed. A network
        that was deleted fully clean lists nothing.
        """
        network = network_uuid(network_id)
        with connect_database(self.conninfo) as conn:
            rows = conn.execute(
                f"SELECT {CLEANUP_SELECT} FROM public.network_index_cleanup "
                "WHERE network_id = %s ORDER BY generation, item_key",
                (network,),
            ).fetchall()
        return [self._cleanup_document(row) for row in rows]

    @staticmethod
    def _cleanup_document(row):
        return {
            "network_id": row[0],
            "generation": row[1],
            "item_key": row[2],
            "kind": row[3],
            "library_id": row[4],
            "source_id": row[5],
            "path": row[6],
            "content_sha256": row[7],
            "file_source": row[8],
            "track_id": row[9],
            "document_id": row[10],
            "status": row[11],
            "error": row[12],
            "cleanup_error": row[13],
            "incremental_attempt": row[14],
            "build_id": row[15],
            "recorded_at": _instant(row[16]),
            "naming_version": row[17],
        }

    def cleanup_deleted_network(self, network_id):
        """Run the targeted remote cleanup recorded for ``network_id`` (issue #486).

        The network row must already be gone: the pending list exists for a deleted network,
        and refusing a live one keeps a running index from losing its remote copies. Every
        still pending copy is processed one by one, each under its own cross-process lock.
        Before any remote request the copy's binding and claimant are checked: a name not
        derived from this network's own item, a copy that a live network's record still
        claims, or one with no recorded remote identity at all is refused and no delete
        request is sent. A proven copy is deleted through the same identity-checked remote
        path as every other cleanup (``_delete_remote`` with the receipt state preserved by
        the pending row); an acknowledged deletion is remembered on the row itself, so a
        retry that finds the remote clean finalizes without repeating the request. One
        deletion removes the pending row; one failure keeps the row with the recorded
        reason and the actual duration in the result, so the item stays listed for the next
        run and a restart changes nothing. A rerun processes only the rows that are still
        pending, and a fully cleaned list reports no items and sends no remote request.
        The deleted network itself does not need to exist for any of this.
        """
        network = network_uuid(network_id)
        with connect_database(self.conninfo) as conn:
            if conn.execute("SELECT 1 FROM public.network WHERE id = %s", (network,)).fetchone():
                raise NetworkError("network-not-deleted", str(network))
            rows = conn.execute(
                f"SELECT {CLEANUP_SELECT} FROM public.network_index_cleanup "
                "WHERE network_id = %s ORDER BY generation, item_key",
                (network,),
            ).fetchall()
        return {
            "network_id": str(network),
            "items": [self._cleanup_pending_item(network, row) for row in rows],
        }

    def delete_network(self, network_id, *, on_activated=None):
        """Delete the network, then run its recorded cleanup once (issue #486).

        The deletion itself is the one transaction of ``NetworkService.delete_network`` and
        never issues a remote request: only after that transaction has committed does this
        run ``cleanup_deleted_network``. A refusal or a rollback therefore triggers no
        remote call, and a failed cleanup cannot revive the deleted network — its copies
        stay listed in the pending record for the next run and are reported per item in
        the result's ``cleanup`` list.
        """
        network = network_uuid(network_id)
        result = self.network.delete_network(str(network), on_activated=on_activated)
        result["cleanup"] = self.cleanup_deleted_network(network)["items"]
        return result

    def deleted_network_cleanups(self):
        """The pending cleanup record of every deleted network, oldest first (issue #487).

        Only a network whose row is already gone is listed: a live network's rows, whatever
        they hold, are never reported here, and a deleted network with no pending row is not
        listed at all. The read survives restarts — the record is the only source, not any
        query the page may have been given.
        """
        with connect_database(self.conninfo) as conn:
            rows = conn.execute(
                f"SELECT {CLEANUP_SELECT} FROM public.network_index_cleanup c "
                "WHERE NOT EXISTS (SELECT 1 FROM public.network n WHERE n.id = c.network_id) "
                "ORDER BY c.network_id, c.generation, c.item_key"
            ).fetchall()
        grouped = {}
        for row in rows:
            grouped.setdefault(row[0], []).append(self._cleanup_document(row))
        return [{"network_id": network_id, "pending": pending} for network_id, pending in grouped.items()]

    def cleanup_deleted_network_item(self, network_id, generation, item_key):
        """Clean up one pending copy of a deleted network, named by id, generation and key (issue #487).

        The single item is processed through exactly the per-item path of a full run
        (issue #486): the same binding and claimant checks, the same identity-checked remote
        deletion. Nothing else is processed: a network that still exists, or a name that
        matches no pending row of this network — a stale, forged or already finished key —
        is refused whole, so a retry can never widen its scope beyond the original task's
        one recorded item.
        """
        network = network_uuid(network_id)
        with connect_database(self.conninfo) as conn:
            if conn.execute("SELECT 1 FROM public.network WHERE id = %s", (network,)).fetchone():
                raise NetworkError("network-not-deleted", str(network))
            row = conn.execute(
                f"SELECT {CLEANUP_SELECT} FROM public.network_index_cleanup "
                "WHERE network_id = %s AND generation = %s AND item_key = %s",
                (network, generation, item_key),
            ).fetchone()
        if row is None:
            raise NetworkError("cleanup-item-not-found", f"{network}:{generation}:{item_key}")
        return self._cleanup_pending_item(network, row)

    def _cleanup_pending_item(self, network, row):
        document = self._cleanup_document(row)
        started = time.monotonic()
        # One writer per pending item across processes, like an incremental submission;
        # closing the connection releases the lock after a crash.
        with connect_database(self.conninfo) as lock:
            lock.autocommit = True
            lock.execute(
                "SELECT pg_advisory_lock(hashtextextended(%s, 4686))",
                (f"{network}:{document['generation']}:{document['item_key']}",),
            )
            error = None
            try:
                self._check_cleanup_binding(network, document)
                self._check_cleanup_claimant(network, document)
                attempt = document["incremental_attempt"] or {}
                if (
                    not document["track_id"]
                    and not document["document_id"]
                    and not attempt.get("receipt")
                    and not attempt.get("deleting")
                ):
                    raise LightRAGError(
                        "no recorded remote identity; the copy cannot be proven and no deletion is requested"
                    )
                self._delete_remote(
                    document,
                    verify_named=True,
                    attempt=document["incremental_attempt"],
                    remember_started=lambda track: self._remember_pending_deletion(network, document, track),
                )
            except (LightRAGError, NetworkError) as failure:
                error = str(failure)
            elapsed = round((time.monotonic() - started) * 1000)
        if error is None:
            self._forget_pending_cleanup(network, document)
        else:
            self._record_pending_cleanup_failure(network, document, error)
        return {
            "generation": document["generation"],
            "item_key": document["item_key"],
            "kind": document["kind"],
            "path": document["path"],
            "file_source": document["file_source"],
            "status": "failed" if error is not None else "deleted",
            "elapsed_ms": elapsed,
            "error": error,
        }

    def _check_cleanup_binding(self, network, document):
        """The recorded ``file_source`` must be exactly derivable from this item.

        A full rebuild copy derives its flat name from the network, the item key and the
        generation. A derived incremental copy derives from the item key, the literal
        ``derived`` version basis and the content digest. A raw incremental copy mixes the
        approved version into the derivation; the version recorded with the copy (issue
        #486, migration 0014) makes that derivation exact too. Anything else is not this
        item's name — a name derived from another network or another generation included —
        and is refused without a delete request, never guessed away.
        """
        name = document["file_source"]
        key = document["item_key"]
        generation = document["generation"]
        digest = document["content_sha256"]
        if name == file_source(network, key, generation):
            return
        if name == file_source(network, f"{key}:derived:{digest}", generation):
            return
        version = document["naming_version"]
        if version is not None and name == file_source(network, f"{key}:{version}:{digest}", generation):
            return
        raise LightRAGError("the recorded file_source is not derived from this network's cleanup item")

    def _check_cleanup_claimant(self, network, document):
        """Refuse a pending copy whose remote identity a live network's record still claims.

        The recorded ``file_source`` is network-unique, so a matching row of another network
        means the identity is not exclusively this copy's; the deletion is not sent.
        """
        if document["network_id"] != str(network):
            raise LightRAGError("the pending copy belongs to another network's cleanup record")
        with connect_database(self.conninfo) as conn:
            claimed = conn.execute(
                "SELECT 1 FROM public.network_index_document d "
                "JOIN public.network n ON n.id = d.network_id "
                "WHERE d.network_id <> %s AND (d.file_source = %s "
                "OR (d.track_id IS NOT NULL AND d.track_id = %s) "
                "OR (d.document_id IS NOT NULL AND d.document_id = %s)) LIMIT 1",
                (network, document["file_source"], document["track_id"], document["document_id"]),
            ).fetchone()
        if claimed is not None:
            raise LightRAGError("a live network still records this remote identity; attribution is unclear")

    def _remember_pending_deletion(self, network, document, track_id):
        """Persist an identity-checked deletion acknowledgement on the pending row itself.

        The acknowledged ``deleting`` marker is what lets a later run tell a confirmed
        in-flight deletion from an unconfirmed submission when the remote no longer lists
        the document. It is provenance for the retry, never a success by itself.
        """
        with connect_database(self.conninfo) as conn, conn.transaction():
            conn.execute(
                "UPDATE public.network_index_cleanup SET incremental_attempt = "
                "COALESCE(incremental_attempt, '{}'::jsonb) || %s::jsonb "
                "WHERE network_id = %s AND generation = %s AND item_key = %s",
                (
                    Jsonb({"receipt": track_id, "deleting": track_id}),
                    network,
                    document["generation"],
                    document["item_key"],
                ),
            )

    def _record_pending_cleanup_failure(self, network, document, error):
        with connect_database(self.conninfo) as conn, conn.transaction():
            conn.execute(
                "UPDATE public.network_index_cleanup SET cleanup_error = %s "
                "WHERE network_id = %s AND generation = %s AND item_key = %s",
                (error, network, document["generation"], document["item_key"]),
            )

    def _forget_pending_cleanup(self, network, document):
        with connect_database(self.conninfo) as conn, conn.transaction():
            conn.execute(
                "DELETE FROM public.network_index_cleanup "
                "WHERE network_id = %s AND generation = %s AND item_key = %s",
                (network, document["generation"], document["item_key"]),
            )

    def _cleanup_library_documents(self, network, library_id):
        with connect_database(self.conninfo) as conn:
            if library_id in _selected_libraries(conn, network):
                return [
                    {
                        "library_id": library_id,
                        "status": "skipped",
                        "error": "library is selected again; its documents are kept",
                    }
                ]
            rows = conn.execute(
                f"SELECT {DOCUMENT_COLUMNS} FROM public.network_index_document "
                "WHERE network_id = %s AND library_id = %s AND deleted_at IS NULL "
                "ORDER BY generation, item_key",
                (network, library_id),
            ).fetchall()
        entries = []
        for document in [_document(row) for row in rows]:
            started = time.monotonic()
            error = None
            try:
                self._delete_remote(document)
            except LightRAGError as failure:
                error = str(failure)
            elapsed = round((time.monotonic() - started) * 1000)
            if error is None:
                self._mark_deleted(document, cleanup_ms=elapsed)
            else:
                self._record_cleanup_failure(document, error, elapsed)
            entries.append(
                {
                    "item_key": document["item_key"],
                    "kind": document["kind"],
                    "path": document["path"],
                    "file_source": document["file_source"],
                    "status": "failed" if error is not None else "deleted",
                    "elapsed_ms": elapsed,
                    "error": error,
                }
            )
        return entries

    def _record_cleanup_failure(self, document, error, elapsed_ms):
        with connect_database(self.conninfo) as conn, conn.transaction():
            conn.execute(
                "UPDATE public.network_index_document SET cleanup_error = %s, cleanup_ms = %s "
                "WHERE build_id = %s AND item_key = %s AND deleted_at IS NULL",
                (error, elapsed_ms, document["build_id"], document["item_key"]),
            )

    # -- remote cleanup -----------------------------------------------------------------------

    def _delete_older_documents(self, network, before_generation):
        with connect_database(self.conninfo) as conn:
            rows = conn.execute(
                f"SELECT {DOCUMENT_COLUMNS} FROM public.network_index_document "
                "WHERE network_id = %s AND generation < %s AND deleted_at IS NULL "
                "ORDER BY generation, item_key",
                (network, before_generation),
            ).fetchall()
        return self._delete_documents([_document(row) for row in rows])

    def _delete_build_documents(self, network, build_id):
        with connect_database(self.conninfo) as conn:
            rows = conn.execute(
                f"SELECT {DOCUMENT_COLUMNS} FROM public.network_index_document "
                "WHERE network_id = %s AND build_id = %s AND deleted_at IS NULL ORDER BY item_key",
                (network, build_id),
            ).fetchall()
        return self._delete_documents([_document(row) for row in rows])

    def _delete_documents(self, documents):
        errors = []
        for document in documents:
            try:
                # A refused targeted cleanup must not lose its identity checks on rebuild.
                self._delete_remote(document, verify_named=bool(document["cleanup_error"]))
            except LightRAGError as error:
                errors.append(f"{document['file_source']}: {error}")
            else:
                self._mark_deleted(document)
        return errors

    def _locate_track(self, name, saved):
        listed = self.lightrag.find_track(name, index_header(name))
        if listed and saved and listed != saved:
            if any(row["file_path"] == name for row in self.lightrag.track_status(saved)):
                raise LightRAGError("two LightRAG tracks claim the same filename")
        return listed or saved, listed is not None

    def _delete_remote(
        self,
        document,
        *,
        verify_named=False,
        revision=None,
        running=False,
        attempt=UNSET,
        remember_started=None,
    ):
        track_id = document["track_id"]
        name = document["file_source"]
        incremental = verify_named or name != file_source(
            document["network_id"], document["item_key"], document["generation"]
        )
        expected = {"file_source": name, "header": index_header(name)} if incremental else {}
        if incremental:
            if attempt is UNSET:
                # The ordinary callers read the receipt state of the live document row; the
                # deleted network's cleanup passes the state preserved with the pending copy.
                with connect_database(self.conninfo) as conn:
                    attempt = conn.execute(
                        "SELECT incremental_attempt FROM public.network_index_document "
                        "WHERE build_id = %s AND item_key = %s",
                        (document["build_id"], document["item_key"]),
                    ).fetchone()[0]
            saved = track_id or (attempt or {}).get("receipt")
            track_id, listed = self._locate_track(name, saved)
            if verify_named and saved and track_id != saved:
                raise LightRAGError("LightRAG ownership changed since publication")
        documents = self.lightrag.track_status(track_id, **expected) if track_id else []
        if not documents:
            if incremental:
                if attempt is None and not track_id and not document["document_id"]:
                    return  # The submission was never started or its failed attempt was cleaned.
                if not listed and track_id and (attempt or {}).get("deleting") == track_id:
                    return  # The verified DELETE was acknowledged before its track vanished.
                raise LightRAGError("LightRAG submission or deletion cannot yet be confirmed")
            if not track_id and document["document_id"]:
                raise LightRAGError("track id is missing")
            return
        if len(documents) > 1:
            raise LightRAGError("track holds more than one document")
        if documents[0]["file_path"] != document["file_source"]:
            raise LightRAGError("remote file_path does not match the recorded file_source")
        actual = documents[0]["id"]
        if document["document_id"] is not None and document["document_id"] != actual:
            raise LightRAGError("document id does not match the recorded id")
        with connect_database(self.conninfo) as conn, conn.transaction():
            self._check_remote_owner(conn, name, track_id, actual)
            if incremental:

                def remember_delete():
                    if remember_started is not None:
                        # The deleted network's document row is gone; the acknowledged
                        # deletion belongs on the pending cleanup row itself (issue #486).
                        remember_started(track_id)
                    else:
                        self._mark_document(
                            document["build_id"],
                            document["item_key"],
                            incremental_attempt=Jsonb({"receipt": track_id, "deleting": track_id}),
                        )

                expected["on_started"] = remember_delete
            # Track lookup can take long enough for a reinstatement or a re-selection.
            if revision is not None:
                self._require_current_build(
                    conn,
                    document["network_id"],
                    UUID(document["build_id"]),
                    "running" if running else "succeeded",
                )
                if self.libraries.get(document["library_id"]).revision() != revision:
                    if running:
                        raise NetworkError("library-changed")
                    raise LightRAGError("library changed during cleanup")
                # A busy response does not start deletion. Retry via cleanup_source so a
                # reinstatement or ownership change cannot be missed between DELETEs.
                expected["retry_busy"] = False
            self.lightrag.delete_document(actual, track_id=track_id, **expected)

    def _mark_deleted(self, document, cleanup_ms=None):
        with connect_database(self.conninfo) as conn, conn.transaction():
            conn.execute(
                "UPDATE public.network_index_document SET deleted_at = now(), "
                "cleanup_error = NULL, cleanup_ms = %s "
                "WHERE build_id = %s AND item_key = %s AND deleted_at IS NULL",
                (cleanup_ms, document["build_id"], document["item_key"]),
            )

    # -- what is fed --------------------------------------------------------------------------

    def library_items(self, library_id, mappings):
        """The items one library's current state yields for the given approved mappings.

        The read-only part of a build collect: raw documents are re-verified against the
        mapping, articles against their citations, and the relation rows are recomputed from
        what survives (issue #533). Nothing is written.
        """
        items, _skipped = [], []
        self._collect_library(library_id, mappings, items, _skipped)
        return items

    def _collect(self, network_id):
        selected = [row["library_id"] for row in self.network.list_libraries(network_id)]
        return self._collect_selected(network_id, selected)

    def _collect_selected(self, network_id, selected):
        approved = self.network.list_mappings(network_id, status="approved")
        by_library = {}
        for mapping in approved:
            by_library.setdefault(mapping["library_id"], []).append(mapping)
        items = []
        skipped = []
        for library_id in selected:
            self._collect_library(library_id, by_library.get(library_id, []), items, skipped)
        return items, skipped

    def _collect_library(self, library_id, mappings, items, skipped):
        try:
            library = self.libraries.get(library_id)
        except LibraryError as error:
            raise NetworkError("library-unavailable", f"{library_id}: {error.reason}") from None
        unreadable = []
        records = library.sources(unreadable=unreadable)
        for path in unreadable:
            skipped.append(
                {"library_id": library_id, "kind": "raw", "path": path, "reason": "unreadable_source"}
            )
        records_by_path = {record["path"]: record for record in records}
        approved_by_path, approved_by_source = {}, {}

        def skip_unverified(mapping, detail):
            skipped.append(
                {
                    "library_id": library_id,
                    "kind": "raw",
                    "source_id": mapping["source_id"],
                    "path": mapping["path"],
                    "reason": "source-unverified",
                    "detail": detail,
                }
            )

        for mapping in mappings:
            record = records_by_path.get(mapping["path"])
            if record is None or record["source_id"] != mapping["source_id"]:
                skip_unverified(mapping, "source identity does not match the approved mapping")
                continue
            if record["status"] != "current":
                skip_unverified(mapping, f"source status is {record['status']}")
                continue
            try:
                if record["content_sha256"] != mapping["content_sha256"]:
                    raise NetworkError(
                        "source-unverified", "source content digest differs from the approved mapping"
                    )
                text = _raw_text(library, mapping["source_id"], mapping["content_sha256"])
            except NetworkError as error:
                skip_unverified(mapping, error.detail)
                continue
            # A local approval is not enough: until every current network has approved this
            # exact live version the source stays out of the index and its derived content
            # (issue #474, using the admission of #472).
            if not self.network.source_approval(library_id, mapping["source_id"], mapping["version"])[
                "effective"
            ]:
                skipped.append(
                    {
                        "library_id": library_id,
                        "kind": "raw",
                        "source_id": mapping["source_id"],
                        "path": mapping["path"],
                        "reason": "source-not-effective",
                    }
                )
                continue
            approved_by_path[mapping["path"]] = mapping
            approved_by_source[mapping["source_id"]] = mapping
            items.append(
                Item(
                    f"raw:{library_id}:{mapping['source_id']}",
                    "raw",
                    library_id,
                    mapping["source_id"],
                    mapping["path"],
                    text,
                )
            )
        included_articles = self._collect_articles(
            library, library_id, approved_by_path, records_by_path, items, skipped
        )
        self._collect_relations(
            library, library_id, included_articles, approved_by_path, approved_by_source, items, skipped
        )

    def _collect_articles(self, library, library_id, approved_by_path, records_by_path, items, skipped):
        included = {}
        unreadable = []
        for record in library.articles(unreadable=unreadable):
            path = record["path"]
            try:
                full_text = library.read_bytes(path).decode("utf-8")
                article = parse_article(full_text, posixpath.dirname(path))
            except Exception:
                skipped.append(
                    {
                        "library_id": library_id,
                        "kind": "wiki",
                        "path": path,
                        "reason": "unreadable_article",
                    }
                )
                continue
            declared = record["frontmatter"].get("sources")
            referenced = {citation.path for citation in article.citations}
            if isinstance(declared, list):
                referenced |= {entry for entry in declared if isinstance(entry, str)}
            elif declared is not None:
                skipped.append(
                    {
                        "library_id": library_id,
                        "kind": "wiki",
                        "path": path,
                        "reason": "invalid_sources",
                    }
                )
                continue
            if any(source not in approved_by_path for source in referenced):
                skipped.append(
                    {
                        "library_id": library_id,
                        "kind": "wiki",
                        "path": path,
                        "reason": "unapproved_source",
                    }
                )
                continue
            if not article.citations:
                skipped.append(
                    {"library_id": library_id, "kind": "wiki", "path": path, "reason": "no_citations"}
                )
                continue
            try:
                check = verify_article(article, _source_loader(library, records_by_path))
            except Exception:
                skipped.append(
                    {
                        "library_id": library_id,
                        "kind": "wiki",
                        "path": path,
                        "reason": "citation_check_failed",
                        "codes": ["error"],
                    }
                )
                continue
            if not check.ok:
                codes = sorted(
                    {one.code for one in check.checks if not one.ok and one.code}
                    | {one.code for one in check.errors if one.code}
                )
                skipped.append(
                    {
                        "library_id": library_id,
                        "kind": "wiki",
                        "path": path,
                        "reason": "citation_check_failed",
                        "codes": codes or ["error"],
                    }
                )
                continue
            text = article.body
            if not text.strip():
                skipped.append(
                    {"library_id": library_id, "kind": "wiki", "path": path, "reason": "empty_article"}
                )
                continue
            included[path] = article
            items.append(Item(f"wiki:{library_id}:{path}", "wiki", library_id, None, path, text))
        for path in unreadable:
            skipped.append(
                {"library_id": library_id, "kind": "wiki", "path": path, "reason": "unreadable_article"}
            )
        return included

    def _collect_relations(
        self,
        library,
        library_id,
        included_articles,
        approved_by_path,
        approved_by_source,
        items,
        skipped,
    ):
        try:
            raw = library.read_bytes(RELATIONS_FILE).decode("utf-8")
        except (LibraryError, UnicodeDecodeError):
            return
        rows = []
        invalid = 0
        for line in raw.split("\n"):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                invalid += 1
                continue
            if not isinstance(row, dict):
                invalid += 1
                continue
            rows.append(row)
        if invalid:
            skipped.append(
                {
                    "library_id": library_id,
                    "kind": "relations",
                    "path": RELATIONS_FILE,
                    "reason": "invalid_relation_row",
                    "dropped_rows": invalid,
                }
            )
        kept = []
        dropped = {}
        for row in rows:
            verdict = _relation_verdict(row, included_articles, approved_by_path, approved_by_source)
            if verdict is None:
                kept.append(row)
            else:
                dropped[verdict] = dropped.get(verdict, 0) + 1
        for reason, count in sorted(dropped.items()):
            skipped.append(
                {
                    "library_id": library_id,
                    "kind": "relations",
                    "path": RELATIONS_FILE,
                    "reason": reason,
                    "dropped_rows": count,
                }
            )
        if kept:
            text = _relations_text(library_id, kept)
            items.append(
                Item(
                    f"relations:{library_id}:{RELATIONS_FILE}",
                    "relations",
                    library_id,
                    None,
                    RELATIONS_FILE,
                    text,
                )
            )

    # -- query --------------------------------------------------------------------------------

    def query(self, network_id, query, *, mode="mix", top_k=None):
        """Query the current build; refuse while the index is paused and never expose unmapped data."""
        from lore_library.network.query import NetworkQueryService

        network = network_uuid(network_id)
        with connect_database(self.conninfo) as conn:
            _require_network(conn, network)
            build = conn.execute(
                "SELECT id::text, generation, status FROM public.network_index_build "
                "WHERE network_id = %s ORDER BY generation DESC LIMIT 1",
                (network,),
            ).fetchone()
            if build is None or build[2] != "succeeded":
                raise NetworkError("index-paused", "the knowledge network index is not ready")
            selected = _selected_libraries(conn, network)
            if not selected:
                return {
                    "status": "empty",
                    "build_id": build[0],
                    "generation": build[1],
                    "items": [],
                    "documents": [],
                    "rejected": [],
                }
            documents = [
                _document(row)
                for row in conn.execute(
                    f"SELECT {DOCUMENT_COLUMNS} FROM public.network_index_document "
                    "WHERE build_id = %s AND status = 'processed' AND deleted_at IS NULL "
                    "ORDER BY item_key",
                    (build[0],),
                ).fetchall()
            ]
        by_source = {document["file_source"]: document for document in documents}
        response = self.lightrag.query_data(query, mode=mode, top_k=top_k)
        # The membership can change while the remote call is in flight (issue #463): the removed
        # set is computed from the membership read after the response, so stale results of a
        # removed library are never delivered as fresh ones.
        with connect_database(self.conninfo) as conn:
            selected = set(_selected_libraries(conn, network))
            pending = {
                row[0]
                for row in conn.execute(
                    "SELECT file_source FROM public.network_index_document WHERE build_id = %s "
                    "AND status IN ('pending', 'processed') AND deleted_at IS NULL",
                    (build[0],),
                )
                if row[0] not in by_source
            }
        removed = {
            document["file_source"] for document in documents if document["library_id"] not in selected
        }
        data = response["data"]
        chunks = data.get("chunks")
        chunks = [] if chunks is None else chunks
        if not isinstance(chunks, list):
            raise NetworkError("index-untrusted", "LightRAG returned a malformed chunks section")
        chunk_sources = {}
        for chunk in chunks:
            if not isinstance(chunk, dict):
                continue
            chunk_id = chunk.get("chunk_id")
            file_path = chunk.get("file_path")
            if isinstance(chunk_id, str) and isinstance(file_path, str) and file_path:
                chunk_sources[chunk_id] = file_path
        # A published generation may predate the current approval round. Use the same
        # request-scoped verifier as the graph for raw, cited Wiki and relation documents.
        verify = NetworkQueryService(self.conninfo, self.libraries, self.lightrag).graph_verifier(network)
        items = []
        rejected = []
        for section in ("chunks", "references", "entities", "relationships"):
            entries = data.get(section)
            entries = [] if entries is None else entries
            if not isinstance(entries, list):
                raise NetworkError("index-untrusted", f"LightRAG returned a malformed {section} section")
            for index, entry in enumerate(entries):
                if not isinstance(entry, dict):
                    raise NetworkError("index-untrusted", f"LightRAG returned a malformed {section} item")
                sources = _entry_file_sources(entry, chunk_sources)
                if pending.intersection(sources) and all(s in pending or s in by_source for s in sources):
                    rejected.append(
                        {
                            "section": section,
                            "index": index,
                            "reason": "document-pending",
                            "file_paths": sources,
                        }
                    )
                    continue
                documents = [by_source.get(source) for source in sources]
                if not documents or any(document is None for document in documents):
                    raise NetworkError(
                        "index-untrusted", "LightRAG returned a document outside the current build"
                    )
                if any(source in removed for source in sources):
                    reason = "library-not-selected"
                elif not all(verify(source) for source in sources):
                    reason = "document-unverified"
                else:
                    reason = None
                if reason:
                    rejected.append(
                        {"section": section, "index": index, "reason": reason, "file_paths": sources}
                    )
                    continue
                text = entry.get("content")
                if not isinstance(text, str):
                    text = entry.get("description") if isinstance(entry.get("description"), str) else ""
                items.append(
                    {
                        "section": section,
                        "index": index,
                        "file_paths": [document["file_source"] for document in documents],
                        "text": text,
                        "documents": [_public_document(document) for document in documents],
                    }
                )
        unique = []
        seen = set()
        for item in items:
            for document in item["documents"]:
                if document["file_source"] not in seen:
                    seen.add(document["file_source"])
                    unique.append(document)
        return {
            "status": "mapped" if items else "empty",
            "build_id": build[0],
            "generation": build[1],
            "items": items,
            "documents": unique,
            "rejected": rejected,
        }


def _source_loader(library, records_by_path):
    def load(path):
        if path not in records_by_path:
            return None
        try:
            return library.raw_source(path)
        except LibraryError:
            return None

    return load


def _relation_verdict(row, included_articles, approved_by_path, approved_by_source):
    kind = row.get("kind")
    article = row.get("article")
    if kind == "article-cites-source":
        if article not in included_articles:
            return "article_excluded"
        path = row.get("path")
        if path not in approved_by_path or row.get("source_status") not in (None, "current"):
            return "unapproved_source"
        source_id = row.get("source_id")
        if source_id is not None and source_id != approved_by_path[path]["source_id"]:
            return "source_mismatch"
        return None
    if kind == "article-see-also":
        if article not in included_articles or row.get("target") not in included_articles:
            return "article_excluded"
        return None
    if kind == "concept-relation":
        if article not in included_articles:
            return "article_excluded"
        evidence = row.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            return "unverifiable_relation"
        for entry in evidence:
            if not isinstance(entry, dict):
                return "unverifiable_relation"
            path = entry.get("path")
            if path not in approved_by_path or entry.get("source_status") not in (None, "current"):
                return "unapproved_source"
            source_id = entry.get("source_id")
            if source_id is not None and source_id != approved_by_path[path]["source_id"]:
                return "source_mismatch"
        return None
    if kind == "source-supersedes":
        if row.get("path") not in approved_by_path or row.get("source_status") not in (None, "current"):
            return "unapproved_source"
        targets = _supersedes_targets(row.get("supersedes"))
        if not targets:
            return "unverifiable_relation"
        if any(target not in approved_by_path and target not in approved_by_source for target in targets):
            return "unapproved_source"
        return None
    return "unknown_relation_kind"


def _supersedes_targets(value):
    """``lore_supersedes`` as a list of names: a string or a list of strings, as files storage writes."""
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        if all(isinstance(item, str) and item for item in value):
            return list(value)
        return []
    return []


def _relations_text(library_id, rows):
    lines = [f"# Relations of library {library_id}"]
    for row in rows:
        kind = row["kind"]
        if kind == "article-cites-source":
            lines.append(
                f"article-cites-source: article {row.get('article')} cites source {row.get('path')} "
                f"(source_id {row.get('source_id')})"
            )
        elif kind == "article-see-also":
            lines.append(f"article-see-also: article {row.get('article')} sees also {row.get('target')}")
        elif kind == "concept-relation":
            evidence = "; ".join(
                f'"{entry.get("quote", "")}" — {entry.get("path")}#L{entry.get("start_line")}-'
                f"L{entry.get('end_line')} (source_id {entry.get('source_id')})"
                for entry in row.get("evidence", [])
            )
            lines.append(
                f"concept-relation: {row.get('subject')} {row.get('verb')} {row.get('object')} "
                f"(article {row.get('article')}) evidence: {evidence}"
            )
        elif kind == "source-supersedes":
            supersedes = row.get("supersedes")
            if isinstance(supersedes, list):
                supersedes = ", ".join(str(item) for item in supersedes)
            lines.append(f"source-supersedes: {row.get('path')} supersedes {supersedes}")
    return "\n".join(lines) + "\n"


def _split_file_sources(value):
    if isinstance(value, str):
        return [part.strip() for part in value.split(CHUNK_SEPARATOR) if part.strip()]
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, str):
                parts.extend(piece.strip() for piece in item.split(CHUNK_SEPARATOR) if piece.strip())
        return parts
    return []


def _unique(values):
    result = []
    seen = set()
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result


def _entry_file_sources(entry, chunk_sources):
    """Every ``file_source`` an entry names; ``<SEP>``-joined strings and lists are split."""
    direct = _split_file_sources(entry.get("file_path"))
    if direct:
        return _unique(direct)
    raw_ids = entry.get("source_id")
    identifiers = []
    if isinstance(raw_ids, str):
        identifiers = [part.strip() for part in raw_ids.split(CHUNK_SEPARATOR) if part.strip()]
    elif isinstance(raw_ids, list):
        for part in raw_ids:
            if isinstance(part, str):
                identifiers.extend(piece.strip() for piece in part.split(CHUNK_SEPARATOR) if piece.strip())
    if not identifiers:
        return []
    paths = []
    for identifier in identifiers:
        if identifier not in chunk_sources:
            return []
        paths.extend(_split_file_sources(chunk_sources[identifier]))
    return _unique(paths)
