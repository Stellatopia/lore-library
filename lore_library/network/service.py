"""Knowledge networks, selected libraries and their source map (issues #149, #358).

A network names a selection of libraries of the ``files`` storage. Selecting a library records its
registration in PostgreSQL and maps the sources the library holds: source identity, source version,
original path, content digest and summary. The library registry and raw source headers are the
owning reads; Wiki articles and relations stay in the original library and are not copied here.

The first selection of one library into a network includes the current sources it already holds as
``approved`` in that one step. Later readings of the library, repeated selection or ``refresh`` add
a source that appeared afterwards as ``pending`` and never change an existing row: a pending source
cannot become approved by reading the library again. Only ``approve`` for the source version the
user confirms approves a pending source. Approval resolves the source in the library again; a
version that changed, or a source that is no longer current, moved, removed or unreadable, is
refused, and repeating the same approval changes nothing. Mapping identity is ``(network_id,
library_id, source_id)`` with one path per ``(network_id, library_id)``, so same-named or
byte-identical files of two libraries are located independently by network and library. Queries
always join the selected libraries, so an unselected library is not visible in a network.

A selected library may also be marked as the network's single default upload library by the
system upload flow; a network without one reads ``None``. The first valid upload of a network
creates one ordinary personal library through the library root and records it as the empty
default library; later uploads reuse it by its stable id.

Removing a library from one network removes that network's approved and pending source mappings
and its membership (including any default upload binding) in one transaction. Other networks'
memberships and decisions and the personal library itself are untouched. A network whose index is
rebuilding refuses the removal until the build ends, and repeating the removal changes nothing.
When the removed library was the network's default upload library, the next valid upload creates
a new ordinary personal library under the next generated name; the removed personal library and
its sources stay untouched.
"""

import hashlib
from datetime import UTC
from uuid import UUID, uuid4

import psycopg

from lore_library.config import connect_database

MAPPING_COLUMNS = (
    "network_id::text, library_id, source_id, path, version, content_sha256, "
    "title, filename, line_count, line_offset, summary, status, recorded_at"
)
MAPPING_SELECT = (
    "s.network_id::text, s.library_id, s.source_id, s.path, s.version, s.content_sha256, "
    "s.title, s.filename, s.line_count, s.line_offset, s.summary, s.status, s.recorded_at"
)
STATUSES = ("approved", "pending")
SNAPSHOT_FIELDS = (
    "path",
    "version",
    "content_sha256",
    "title",
    "filename",
    "line_count",
    "line_offset",
    "summary",
)


class NetworkError(Exception):
    """A network request the service refuses, with a stable reason and a readable detail."""

    def __init__(self, reason, detail=""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


def _network_uuid(value):
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        raise NetworkError("invalid-input", "network_id is not a UUID") from None


def _network_name(name):
    if not isinstance(name, str):
        raise NetworkError("invalid-input", "a network name is text")
    text = name.strip()
    if not 1 <= len(text) <= 120 or "\0" in text:
        raise NetworkError("invalid-input", "a network name is 1 to 120 characters")
    return text


def _library_id(value):
    if not isinstance(value, str) or not value or "\0" in value:
        raise NetworkError("invalid-input", "library_id is required text")
    return value


def _text(value):
    return value if isinstance(value, str) else None


def _source_id(value):
    if not isinstance(value, str) or not value or "\0" in value:
        raise NetworkError("invalid-input", "source_id is required text")
    return value


def _version(value):
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise NetworkError("invalid-input", "version is a positive whole number")
    return value


def _same_snapshot(mapping, live):
    return all(mapping[field] == live[field] for field in SNAPSHOT_FIELDS)


def _instant(value):
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def upload_library_name(network, generation):
    """The deterministic personal-library name of an upload library generation.

    Generation 0 keeps ``upload-<network uuid>``; later generations use a short digest of the
    network and generation, because the name is a library-directory name of at most 39 chars.
    """
    if generation == 0:
        return f"upload-{network.hex}"
    digest = hashlib.sha256(f"{network.hex}:{generation}".encode()).hexdigest()[:24]
    return f"upload-{digest}-g{generation}"


def _mapping(row):
    return {
        "network_id": row[0],
        "library_id": row[1],
        "source_id": row[2],
        "path": row[3],
        "version": row[4],
        "content_sha256": row[5],
        "title": row[6],
        "filename": row[7],
        "line_count": row[8],
        "line_offset": row[9],
        "summary": row[10],
        "status": row[11],
        "recorded_at": _instant(row[12]),
    }


def _mapped_source(record, version):
    return {
        "source_id": record["source_id"],
        "path": record["path"],
        "version": version,
        "content_sha256": record["content_sha256"],
        "title": _text(record["title"]),
        "filename": _text(record["filename"]),
        "line_count": record["line_count"],
        "line_offset": record["line_offset"],
        "summary": _text(record["frontmatter"].get("summary")),
    }


class NetworkService:
    """Networks of the ``files`` storage and their source map in PostgreSQL.

    ``conninfo`` is the runtime connection to the migrated network schema. Each call uses its own
    bounded connection, so a new service object after a restart reads the same persisted mapping.
    ``libraries`` is the open-library accessor of the service (as ``files_api.OpenLibraries``):
    ``libraries.get(library_id)`` returns the open ``DiskLibrary`` of a registered active library
    and raises ``LibraryError`` for an unknown or archived one. Its ``hub`` makes an ordinary
    personal library for the first upload of a network.
    """

    def __init__(self, conninfo, libraries):
        self.conninfo = conninfo
        self.libraries = libraries
        self.hub = getattr(libraries, "hub", None)

    # -- reads of the library -------------------------------------------------------------

    def _current_sources(self, library_id):
        library = self.libraries.get(library_id)
        versions = library.source_versions()
        revision = library.revision()
        return [
            _mapped_source(record, versions.get(record["path"], revision))
            for record in library.sources()
            if record["status"] == "current"
        ]

    # -- networks -------------------------------------------------------------------------

    def create_network(self, name):
        """Create a network, or return the one already named ``name``."""
        name = _network_name(name)
        with connect_database(self.conninfo) as conn, conn.transaction():
            row = conn.execute(
                "INSERT INTO public.network (id, name) VALUES (%s, %s) "
                "ON CONFLICT (name) DO NOTHING RETURNING id::text, name, created_at",
                (uuid4(), name),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT id::text, name, created_at FROM public.network WHERE name = %s",
                    (name,),
                ).fetchone()
        return {"id": row[0], "name": row[1], "created_at": _instant(row[2])}

    @staticmethod
    def _require_network(conn, network_id):
        if conn.execute("SELECT 1 FROM public.network WHERE id = %s", (network_id,)).fetchone() is None:
            raise NetworkError("network-not-found", str(network_id))

    def list_networks(self):
        """Every network, oldest first."""
        with connect_database(self.conninfo) as conn:
            rows = conn.execute(
                "SELECT id::text, name, created_at FROM public.network ORDER BY created_at, name"
            ).fetchall()
        return [{"id": row[0], "name": row[1], "created_at": _instant(row[2])} for row in rows]

    def get_network(self, network_id):
        """One network by id, ``network-not-found`` when no network has it."""
        network = _network_uuid(network_id)
        with connect_database(self.conninfo) as conn:
            row = conn.execute(
                "SELECT id::text, name, created_at FROM public.network WHERE id = %s", (network,)
            ).fetchone()
        if row is None:
            raise NetworkError("network-not-found", str(network))
        return {"id": row[0], "name": row[1], "created_at": _instant(row[2])}

    # -- selecting libraries and mapping sources ------------------------------------------

    def select_library(self, network_id, library_id):
        """Select a library into the network and read its sources.

        The first selection records the membership and adds the current sources the library has
        now as ``approved``. Selecting the library again adds only sources that appeared since as
        ``pending``; it never changes a status or duplicates a mapping.
        """
        network = _network_uuid(network_id)
        library_id = _library_id(library_id)
        self._require_network_alone(network)
        sources = self._current_sources(library_id)
        with connect_database(self.conninfo) as conn, conn.transaction():
            inserted = conn.execute(
                "INSERT INTO public.network_library (network_id, library_id) VALUES (%s, %s) "
                "ON CONFLICT (network_id, library_id) DO NOTHING RETURNING selected_at",
                (network, library_id),
            ).fetchone()
            first = inserted is not None
            if first:
                selected_at = inserted[0]
            else:
                selected_at = conn.execute(
                    "SELECT selected_at FROM public.network_library "
                    "WHERE network_id = %s AND library_id = %s",
                    (network, library_id),
                ).fetchone()[0]
            marked = set()
            if first:
                marked = {
                    row[0]
                    for row in conn.execute(
                        "SELECT source_id FROM public.network_source_pending WHERE library_id = %s",
                        (library_id,),
                    ).fetchall()
                }
            added = []
            for source in sources:
                status = "pending" if not first or source["source_id"] in marked else "approved"
                added.extend(self._record_sources(conn, network, library_id, [source], status))
        return {
            "network_id": str(network),
            "library_id": library_id,
            "selected_at": _instant(selected_at),
            "first": first,
            "added": added,
        }

    def remove_library(self, network_id, library_id):
        """Remove the selected ``library_id`` from the network and drop its source mappings.

        Approved and pending mappings and the membership are removed in one transaction, which
        also clears the network's default upload binding when it pointed at this library. The
        personal library and every other network's memberships and mappings are untouched.
        Repeating the call, or naming a library the network does not select, changes nothing and
        reports ``removed`` false. While the network index is rebuilding the call is refused with
        ``build-in-progress`` so a build that read the library earlier cannot publish it after
        the removal commits. Removing the network's default upload library advances its upload
        library generation so the next valid upload creates a new ordinary personal library
        instead of reusing the removed one.
        """
        network = _network_uuid(network_id)
        library_id = _library_id(library_id)
        with connect_database(self.conninfo) as conn, conn.transaction():
            locked = conn.execute(
                "SELECT 1 FROM public.network WHERE id = %s FOR UPDATE", (network,)
            ).fetchone()
            if locked is None:
                raise NetworkError("network-not-found", str(network))
            membership = conn.execute(
                "SELECT is_default FROM public.network_library "
                "WHERE network_id = %s AND library_id = %s FOR UPDATE",
                (network, library_id),
            ).fetchone()
            if membership is None:
                return {
                    "network_id": str(network),
                    "library_id": library_id,
                    "removed": False,
                    "mappings_removed": 0,
                    "was_default": False,
                }
            build = conn.execute(
                "SELECT status FROM public.network_index_build "
                "WHERE network_id = %s ORDER BY generation DESC LIMIT 1",
                (network,),
            ).fetchone()
            if build is not None and build[0] == "running":
                raise NetworkError("build-in-progress", str(network))
            removed = conn.execute(
                "DELETE FROM public.network_source WHERE network_id = %s AND library_id = %s "
                "RETURNING source_id",
                (network, library_id),
            ).fetchall()
            conn.execute(
                "DELETE FROM public.network_library WHERE network_id = %s AND library_id = %s",
                (network, library_id),
            )
            if membership[0]:
                conn.execute(
                    "UPDATE public.network "
                    "SET upload_library_generation = upload_library_generation + 1 WHERE id = %s",
                    (network,),
                )
        return {
            "network_id": str(network),
            "library_id": library_id,
            "removed": True,
            "mappings_removed": len(removed),
            "was_default": membership[0],
        }

    def refresh(self, network_id, library_id=None):
        """Read selected libraries again and add sources that appeared since as ``pending``.

        Existing mappings are left untouched whatever their status: re-reading a library never
        approves a pending source. Returns the mappings added by this call.
        """
        network = _network_uuid(network_id)
        with connect_database(self.conninfo) as conn:
            self._require_network(conn, network)
            if library_id is not None:
                library_id = _library_id(library_id)
                if not self._is_selected(conn, network, library_id):
                    raise NetworkError("library-not-selected", library_id)
                selected = [library_id]
            else:
                selected = [
                    row[0]
                    for row in conn.execute(
                        "SELECT library_id FROM public.network_library "
                        "WHERE network_id = %s ORDER BY library_id",
                        (network,),
                    ).fetchall()
                ]
        added = []
        for one in selected:
            sources = self._current_sources(one)
            with connect_database(self.conninfo) as conn, conn.transaction():
                if not self._is_selected(conn, network, one):
                    continue
                added.extend(self._record_sources(conn, network, one, sources, "pending"))
        return added

    # -- admission of later sources -------------------------------------------------------

    def mark_pending_source(self, library_id, source_id):
        """Record that an upload committed ``source_id`` to ``library_id`` before its pending
        mappings were recorded.

        Uploads call this before committing the original. ``register_source`` removes the marker
        in the transaction that records every associated network, so a marker remains only when
        that registration failed. First selection treats a marked source as ``pending``.
        """
        library_id = _library_id(library_id)
        source_id = _source_id(source_id)
        with connect_database(self.conninfo) as conn, conn.transaction():
            conn.execute(
                "INSERT INTO public.network_source_pending (library_id, source_id) VALUES (%s, %s) "
                "ON CONFLICT (library_id, source_id) DO NOTHING",
                (library_id, source_id),
            )

    def register_source(self, library_id, source_id):
        """Record the current source ``source_id`` of ``library_id`` as ``pending`` in every
        network selecting the library.

        Uploads call this after committing a new source and again for the same bytes, so a failed
        registration can be completed by repeating the upload or calling this method directly.
        A source that is not current records nothing. Existing mappings, approved or pending, are
        left untouched: the call never changes a decision and never duplicates a row.
        """
        library_id = _library_id(library_id)
        source_id = _source_id(source_id)
        library = self.libraries.get(library_id)
        with library.locked():
            record = library.record(source_id)
            if record["status"] != "current":
                return []
            source = _mapped_source(
                record,
                library.source_versions().get(record["path"], library.revision()),
            )
        added = []
        with connect_database(self.conninfo) as conn, conn.transaction():
            networks = conn.execute(
                "SELECT network_id FROM public.network_library "
                "WHERE library_id = %s ORDER BY network_id FOR SHARE",
                (library_id,),
            ).fetchall()
            for (network_id,) in networks:
                added.extend(self._record_sources(conn, network_id, library_id, [source], "pending"))
            conn.execute(
                "DELETE FROM public.network_source_pending WHERE library_id = %s AND source_id = %s",
                (library_id, source_id),
            )
        return added

    def list_pending(self, network_id, *, library_id=None):
        """The mappings of selected libraries that wait for the user's consent."""
        return self.list_mappings(network_id, library_id=library_id, status="pending")

    def approve(self, network_id, library_id, source_id, version):
        """Approve the pending source ``source_id`` of a selected library at ``version``.

        The call names the version the user confirms. The source is resolved in the library
        again: if the library now holds another version, the old action is refused and nothing is
        approved. A source that is no longer current, has moved from its mapped path, was removed
        or cannot be read is not a valid basis either. When the confirmed live version differs
        from the pending snapshot, the snapshot is brought up to the confirmed source before the
        mapping becomes ``approved``. Approving an already approved mapping of the same version
        changes nothing.
        """
        network = _network_uuid(network_id)
        library_id = _library_id(library_id)
        source_id = _source_id(source_id)
        version = _version(version)
        with connect_database(self.conninfo) as conn, conn.transaction():
            self._require_network(conn, network)
            if not self._is_selected(conn, network, library_id):
                raise NetworkError("library-not-selected", library_id)
            row = conn.execute(
                f"SELECT {MAPPING_SELECT} FROM public.network_source s "
                "JOIN public.network_library l "
                "ON l.network_id = s.network_id AND l.library_id = s.library_id "
                "WHERE s.network_id = %s AND s.library_id = %s AND s.source_id = %s "
                "FOR UPDATE OF s",
                (network, library_id, source_id),
            ).fetchone()
            if row is None:
                raise NetworkError("mapping-not-found", f"{library_id}/{source_id}")
            mapping = _mapping(row)
            library = self.libraries.get(library_id)
            with library.locked():
                live = self._live_source(library, source_id, mapping)
                if live["version"] != version:
                    raise NetworkError(
                        "version-changed",
                        f"source {source_id} is at version {live['version']}, not {version}",
                    )
                if mapping["version"] == version:
                    if not _same_snapshot(mapping, live):
                        raise NetworkError(
                            "source-changed", f"source {source_id} changed without a new version"
                        )
                    if mapping["status"] == "approved":
                        return mapping
                updated = conn.execute(
                    "UPDATE public.network_source SET version = %s, content_sha256 = %s, "
                    "title = %s, filename = %s, line_count = %s, line_offset = %s, summary = %s, "
                    "status = 'approved' "
                    "WHERE network_id = %s AND library_id = %s AND source_id = %s "
                    f"RETURNING {MAPPING_COLUMNS}",
                    (
                        live["version"],
                        live["content_sha256"],
                        live["title"],
                        live["filename"],
                        live["line_count"],
                        live["line_offset"],
                        live["summary"],
                        network,
                        library_id,
                        source_id,
                    ),
                ).fetchone()
                return _mapping(updated)

    @staticmethod
    def _live_source(library, source_id, mapping):
        """The current source ``source_id`` of ``library``, for approval of ``mapping``.

        The library raises its own ``LibraryError`` for a source that is gone or cannot be read.
        A source that is not current or no longer lies at the mapped path is refused here. The
        version is the commit that added the raw file, or the library revision when that commit
        cannot be told.
        """
        record = library.record(source_id)
        if record["status"] != "current":
            raise NetworkError("source-not-current", f"{record['path']}: {record['status']}")
        if record["path"] != mapping["path"]:
            raise NetworkError("source-moved", record["path"])
        version = library.source_versions().get(record["path"], library.revision())
        return _mapped_source(record, version)

    def _require_network_alone(self, network_id):
        with connect_database(self.conninfo) as conn:
            self._require_network(conn, network_id)

    @staticmethod
    def _is_selected(conn, network_id, library_id):
        return (
            conn.execute(
                "SELECT 1 FROM public.network_library WHERE network_id = %s AND library_id = %s",
                (network_id, library_id),
            ).fetchone()
            is not None
        )

    @staticmethod
    def _record_sources(conn, network_id, library_id, sources, status):
        added = []
        for source in sources:
            row = conn.execute(
                "INSERT INTO public.network_source ("
                "network_id, library_id, source_id, path, version, content_sha256, title, filename, "
                "line_count, line_offset, summary, status) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT DO NOTHING "
                f"RETURNING {MAPPING_COLUMNS}",
                (
                    network_id,
                    library_id,
                    source["source_id"],
                    source["path"],
                    source["version"],
                    source["content_sha256"],
                    source["title"],
                    source["filename"],
                    source["line_count"],
                    source["line_offset"],
                    source["summary"],
                    status,
                ),
            ).fetchone()
            if row is not None:
                added.append(_mapping(row))
        return added

    # -- reading the membership and mapping -----------------------------------------------

    def register_default_upload_library(self, network_id, library_id):
        """Mark the selected ``library_id`` as the network's default upload library.

        The system upload flow records this; no membership is added and no source is read or
        mapped. Recording the current default again changes nothing. A network with another
        default refuses with ``default-library-conflict``; a concurrent competing registration
        leaves exactly one default.
        """
        network = _network_uuid(network_id)
        library_id = _library_id(library_id)
        with connect_database(self.conninfo) as conn, conn.transaction():
            self._require_network(conn, network)
            if not self._is_selected(conn, network, library_id):
                raise NetworkError("library-not-selected", library_id)
            try:
                with conn.transaction():
                    row = conn.execute(
                        "UPDATE public.network_library SET is_default = true "
                        "WHERE network_id = %s AND library_id = %s AND NOT is_default "
                        "RETURNING network_id::text, library_id, selected_at",
                        (network, library_id),
                    ).fetchone()
            except psycopg.errors.UniqueViolation:
                row = None
            if row is None:
                row = conn.execute(
                    "SELECT network_id::text, library_id, selected_at FROM public.network_library "
                    "WHERE network_id = %s AND library_id = %s AND is_default",
                    (network, library_id),
                ).fetchone()
                if row is None:
                    raise NetworkError("default-library-conflict", library_id)
        return {"network_id": row[0], "library_id": row[1], "selected_at": _instant(row[2])}

    def default_upload_library(self, network_id):
        """The network's default upload library by its stable id, or ``None`` when it has none."""
        network = _network_uuid(network_id)
        with connect_database(self.conninfo) as conn:
            self._require_network(conn, network)
            row = conn.execute(
                "SELECT network_id::text, library_id, selected_at FROM public.network_library "
                "WHERE network_id = %s AND is_default",
                (network,),
            ).fetchone()
        if row is None:
            return None
        return {"network_id": row[0], "library_id": row[1], "selected_at": _instant(row[2])}

    def ensure_default_upload_library(self, network_id):
        """Resolve the network's default upload library for an already prechecked upload.

        The network row is locked for the transaction, so concurrent first uploads create one
        ordinary personal library and every caller gets that same stable id. Without a default,
        the library is made through the library root with the generated name
        ``upload_library_name(network, generation)`` (``upload-<network uuid>`` first, a
        deterministic digest name after a default upload library was removed) and title from
        the network name, then recorded as the selected default in one transaction; a user
        library of a similar name is never taken over. A failure to record it raises
        ``upload-library-unregistered`` naming the created library, records no default and
        deletes nothing; the generation is unchanged, so retrying still refuses an orphan
        library with ``library-exists``. The library already bound is checked through the
        open-library accessor, so an archived or missing one is refused rather than replaced.
        """
        network = _network_uuid(network_id)
        created = None
        with connect_database(self.conninfo) as conn:
            try:
                with conn.transaction():
                    row = conn.execute(
                        "SELECT name, upload_library_generation FROM public.network WHERE id = %s FOR UPDATE",
                        (network,),
                    ).fetchone()
                    if row is None:
                        raise NetworkError("network-not-found", str(network))
                    found = conn.execute(
                        "SELECT network_id::text, library_id, selected_at FROM public.network_library "
                        "WHERE network_id = %s AND is_default",
                        (network,),
                    ).fetchone()
                    if found is not None:
                        result = {
                            "network_id": found[0],
                            "library_id": found[1],
                            "selected_at": _instant(found[2]),
                            "created": False,
                        }
                    else:
                        if self.hub is None:
                            raise NetworkError("upload-unavailable", "the service holds no library root")
                        generation = row[1]
                        name = upload_library_name(network, generation)
                        library = self.hub.create(name=name, title=f"{row[0]} 上传库")
                        try:
                            library_id = library.config()["wiki_id"]
                        finally:
                            library.close()
                        created = (library_id, name)
                        inserted = conn.execute(
                            "INSERT INTO public.network_library "
                            "(network_id, library_id, is_default) VALUES (%s, %s, true) "
                            "RETURNING network_id::text, library_id, selected_at",
                            (network, library_id),
                        ).fetchone()
                        result = {
                            "network_id": inserted[0],
                            "library_id": inserted[1],
                            "selected_at": _instant(inserted[2]),
                            "created": True,
                        }
            except psycopg.Error as error:
                if created is None:
                    raise
                raise NetworkError(
                    "upload-library-unregistered",
                    f"library {created[0]} ({created[1]}) was created but not registered "
                    f"for network {network}: {type(error).__name__}",
                ) from error
        self.libraries.get(result["library_id"])
        return result

    def list_libraries(self, network_id):
        """The libraries selected in the network, ordered by selection time and then library."""
        network = _network_uuid(network_id)
        with connect_database(self.conninfo) as conn:
            self._require_network(conn, network)
            rows = conn.execute(
                "SELECT network_id::text, library_id, selected_at, is_default "
                "FROM public.network_library "
                "WHERE network_id = %s ORDER BY selected_at, library_id",
                (network,),
            ).fetchall()
        return [
            {
                "network_id": row[0],
                "library_id": row[1],
                "selected_at": _instant(row[2]),
                "is_default": row[3],
            }
            for row in rows
        ]

    def list_mappings(self, network_id, *, library_id=None, status=None):
        """The source mappings of selected libraries, optionally narrowed to one library or status."""
        network = _network_uuid(network_id)
        if library_id is not None:
            library_id = _library_id(library_id)
        if status is not None and status not in STATUSES:
            raise NetworkError("invalid-input", f"status is one of {', '.join(STATUSES)}")
        clauses = ["s.network_id = %s"]
        parameters = [network]
        if library_id is not None:
            clauses.append("s.library_id = %s")
            parameters.append(library_id)
        if status is not None:
            clauses.append("s.status = %s")
            parameters.append(status)
        query = (
            f"SELECT {MAPPING_SELECT} FROM public.network_source s "
            "JOIN public.network_library l "
            "ON l.network_id = s.network_id AND l.library_id = s.library_id "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY s.library_id, s.path, s.source_id"
        )
        with connect_database(self.conninfo) as conn:
            self._require_network(conn, network)
            rows = conn.execute(query, parameters).fetchall()
        return [_mapping(row) for row in rows]

    def locate(self, network_id, library_id, *, source_id=None, path=None):
        """One mapping of a selected library by its source identity and/or original path.

        Returns ``None`` when the network has no selected library matching ``library_id`` or no
        source matching the given identity and path; an unselected library is not visible.
        """
        network = _network_uuid(network_id)
        library_id = _library_id(library_id)
        if source_id is None and path is None:
            raise NetworkError("invalid-input", "a source_id or a path is required")
        clauses = ["s.network_id = %s", "s.library_id = %s"]
        parameters = [network, library_id]
        for column, value in (("source_id", source_id), ("path", path)):
            if value is None:
                continue
            if not isinstance(value, str) or not value:
                raise NetworkError("invalid-input", f"{column} is non-empty text")
            clauses.append(f"s.{column} = %s")
            parameters.append(value)
        query = (
            f"SELECT {MAPPING_SELECT} FROM public.network_source s "
            "JOIN public.network_library l "
            "ON l.network_id = s.network_id AND l.library_id = s.library_id "
            f"WHERE {' AND '.join(clauses)}"
        )
        with connect_database(self.conninfo) as conn:
            self._require_network(conn, network)
            row = conn.execute(query, parameters).fetchone()
        return _mapping(row) if row is not None else None
