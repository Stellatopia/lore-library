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

One network can also reject a pending source with a reason (issue #475). The rejection ends the
approval of the whole source for every network, keeps the reason and the rejecting network by
the source identity of the library, and survives the removal of associations and a restart.
A late or repeated approval cannot revive a rejected source or overwrite its reason.

A selected library may also be marked as the network's single default upload library by the
system upload flow; a network without one reads ``None``. The first valid upload of a network
creates one ordinary personal library through the library root and records it as the empty
default library; later uploads reuse it by its stable id.

Removing a library from one network removes that network's approved and pending source mappings
and its membership in one transaction. Other networks' memberships and decisions and the
personal library itself are untouched. A network whose index is rebuilding refuses the removal
until the build ends, and repeating the removal changes nothing. While the network exists its
default upload library cannot be removed from it (``default-upload-library``); another network
that merely selects and maps that library may remove its ordinary association.
"""

from contextlib import ExitStack, contextmanager
from datetime import UTC
from logging import getLogger
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from lore_library import clock
from lore_library.clock import today
from lore_library.config import connect_database
from lore_library.files_compile import release_changes
from lore_library.files_relations import RELATIONS_FILE, relations_bytes
from lore_library.library_disk import LibraryError
from lore_library.network.lightrag import LightRAGError
from lore_library.wiki_candidates import WikiCandidates, active_source

MAPPING_COLUMNS = (
    "network_id::text, library_id, source_id, path, version, content_sha256, "
    "title, filename, line_count, line_offset, summary, status, recorded_at, joined_via"
)
MAPPING_SELECT = (
    "s.network_id::text, s.library_id, s.source_id, s.path, s.version, s.content_sha256, "
    "s.title, s.filename, s.line_count, s.line_offset, s.summary, s.status, s.recorded_at, "
    "s.joined_via"
)
STATUSES = ("approved", "pending", "rejected")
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
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise NetworkError("invalid-input", "a network name must be valid Unicode") from None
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


def _reason(value):
    if not isinstance(value, str):
        raise NetworkError("invalid-input", "a rejection reason is text")
    text = value.strip()
    if not 1 <= len(text) <= 1000 or "\0" in text:
        raise NetworkError("invalid-input", "a rejection reason is 1 to 1000 characters")
    return text


def _same_snapshot(mapping, live):
    return all(mapping[field] == live[field] for field in SNAPSHOT_FIELDS)


def _lock_library_membership(conn, library_id):
    """Serialize new memberships with the final vote, including when no row exists yet."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 472))", (library_id,))


def _instant(value):
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _vote_members(conn, library_id):
    """Keep both joins and departures out until the vote is recorded."""
    _lock_library_membership(conn, library_id)
    rows = conn.execute(
        "SELECT network_id::text, selected_at FROM public.network_library WHERE library_id = %s "
        "ORDER BY network_id FOR SHARE",
        (library_id,),
    ).fetchall()
    return {network: _instant(selected) for network, selected in rows}


def _wiki_approvals(batch, members):
    votes = batch.get("approvals", {})
    return {member for member, since in members.items() if votes.get(member) == since}


def _repair_release_record(store, library, batch, change_id):
    """Complete a publication whose record save failed after its commit stood (issue #538 R2).

    The release commit names the change ID in its summary, so finding that line in the history
    means the batch is already out and only the record needs saving. Nothing is published again,
    and a batch without such a commit is left for the ordinary checks.
    """
    if not batch or batch.get("published"):
        return None
    found = library.git.run(
        "log", "--max-count=1", "--format=%H", "--fixed-strings", "--grep", f"wiki release {change_id}"
    ).strip()
    if not found:
        return None
    commit = found.splitlines()[0]
    # Only the release itself may be claimed: its operation names the release and the commit
    # carries every article of the batch. A message that merely quotes the release text, or a
    # commit that touched only part of the batch, is not evidence and refuses the claim.
    subject = library.git.run("log", "-1", "--format=%s", commit)
    touched = set(library.git.run("diff-tree", "--no-commit-id", "--name-only", "-r", commit).split())
    if not subject.startswith("wiki-release:") or not {item["path"] for item in batch["items"]} <= touched:
        return None
    history = library.history()
    revision = next(
        (len(history) - position for position, entry in enumerate(history) if entry["commit"] == commit),
        None,
    )
    if revision is None:
        return None
    try:
        return store.record_publication(change_id, commit, revision)
    except (OSError, ValueError):
        return None


def _published_result(library_id, change_id, batch):
    """What a publication reports, the first time and on every repeat."""
    published = batch["published"]
    return {
        "library_id": library_id,
        "change_id": change_id,
        "status": "published",
        "commit": published["commit"],
        "revision": published["revision"],
        "approved": sorted(batch.get("approvals", {})),
        "items": len(batch["items"]),
    }


def _verify_release(conn, library_id, library, store, batch, members):
    """The whole recheck of one release, under the membership lock: the reviewed evidence and the
    approval state of every cited source, against the memberships the votes named (#553)."""
    if batch["reason"]:
        raise NetworkError("wiki-rejected", batch["change_id"])
    if _wiki_approvals(batch, members) != members.keys():
        raise NetworkError("wiki-votes-pending", batch["change_id"])
    try:
        store.verify_evidence(batch)
        day = today().isoformat()
        for path, source in batch["sources"].items():
            record = library.record(source["source_id"])
            if record["path"] != path or not active_source(record, day):
                raise NetworkError("version-changed", path)
            live = _mapped_source(record, source["version"])
            state = NetworkService._approval_state(conn, library_id, live)
            if not state["effective"] or set(state["network_ids"]) != members.keys():
                raise NetworkError("version-changed", path)
    except (ValueError, LibraryError) as error:
        raise NetworkError("version-changed", "invalid Wiki evidence") from error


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
        "joined_via": row[13],
    }


def _past_validity(record):
    """Whether the original's own ``lore_valid_until`` fell before today. A file can still say
    ``current`` on the day after its validity ended, and it is then no current source either.
    """
    until = record["frontmatter"].get("lore_valid_until")
    return isinstance(until, str) and until < clock.today().isoformat()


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

    def __init__(self, conninfo, libraries, runtime_dir=None):
        self.conninfo = conninfo
        self.libraries = libraries
        self.hub = getattr(libraries, "hub", None)
        # Where a whole-batch candidate record lives. A membership change uses it to claim a
        # release the change completed (issue #540); without it, votes and publications keep
        # working through the explicit calls that name the directory.
        self.runtime_dir = runtime_dir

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

        First selection admits ordinary existing sources and released snapshots. A new member
        joins an open approval round with a pending vote. Repeating selection preserves decisions.
        """
        network = _network_uuid(network_id)
        library_id = _library_id(library_id)
        self._require_network_alone(network)
        sources = self._current_sources(library_id)
        with connect_database(self.conninfo) as conn, conn.transaction():
            _lock_library_membership(conn, library_id)
            # The sources above were read before this lock. An archive that read zero references
            # may have run while this call waited for it (issue #541): the library is opened
            # again here, so an archived one refuses the selection instead of leaving the
            # network a membership and mappings that point at it.
            self.libraries.get(library_id)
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
            marked = {
                row[0]
                for row in conn.execute(
                    "SELECT source_id FROM public.network_source_pending WHERE library_id = %s",
                    (library_id,),
                )
            }
            # A pre-0006 database has first-selection grants but no approval receipts yet.
            rounds = {}
            if conn.execute("SELECT to_regclass('public.network_source_activation')").fetchone()[0]:
                for source_id, version, snapshot in conn.execute(
                    "SELECT source_id, version, snapshot FROM public.network_source_activation "
                    "WHERE library_id = %s",
                    (library_id,),
                ):
                    rounds.setdefault(source_id, {})[version] = snapshot
                if not first:
                    # Previous releases could record first selection as approved without a vote.
                    # Restore that member's outstanding task without altering any explicit decision.
                    conn.execute(
                        "UPDATE public.network_source s SET status = 'pending' "
                        "FROM public.network_source_activation a WHERE s.network_id = %s "
                        "AND s.library_id = %s AND (s.library_id, s.source_id, s.version) = "
                        "(a.library_id, a.source_id, a.version) AND a.snapshot IS NULL "
                        "AND s.status = 'approved' AND NOT (s.explicit_vote OR s.reinstated_grant)",
                        (network, library_id),
                    )
            added = []
            for source in sources:
                source_id = source["source_id"]
                released = (
                    rounds[source_id].get(source["version"]) == source if source_id in rounds else first
                )
                status = "approved" if released and source_id not in marked else "pending"
                added.extend(self._record_sources(conn, network, library_id, [source], status))
        return {
            "network_id": str(network),
            "library_id": library_id,
            "selected_at": _instant(selected_at),
            "first": first,
            "added": added,
        }

    def remove_library(self, network_id, library_id, *, on_activated=None):
        """Remove the selected ``library_id`` from the network and drop its source mappings.

        Approved and pending mappings and the membership are removed in one transaction. The
        personal library and every other network's memberships and mappings are untouched.
        Removing the network's own default upload library is refused with
        ``default-upload-library`` and changes nothing; another network that only associates it
        may remove its membership. Repeating the call, or naming a library the network does not
        select, changes nothing and reports ``removed`` false. While the network index is
        rebuilding the call is refused with ``build-in-progress`` so a build that read the
        library earlier cannot publish it after the removal commits. Remaining unanimous votes
        claim their release in this transaction; on_activated receives each result after commit.
        At the last unlink the release is personal only, with no network indexing target.
        A still-pending whole-batch Wiki candidate the removal makes unanimous is claimed after
        the commit stands, under a fresh membership rejudgement (issue #540 rework): a removal
        whose commit fails leaves the round waiting, publishes nothing, and a retry claims the
        release exactly once. At the last unlink the empty electorate releases the valid
        pending batch ordinarily. A departed network is never a sync target of that release.
        """
        network = _network_uuid(network_id)
        library_id = _library_id(library_id)
        # Take the original's lock before database locks, as for a manual vote. A removed
        # library can still be unlinked, but it cannot supply a current source for release.
        with ExitStack() as source_lock, connect_database(self.conninfo) as conn, conn.transaction():
            try:
                library = self.libraries.get(library_id)
            except LibraryError as error:
                if error.reason not in ("library-not-found", "library-archived"):
                    raise
                library = None
            if library is not None:
                source_lock.enter_context(library.locked())
            locked = conn.execute(
                "SELECT 1 FROM public.network WHERE id = %s FOR UPDATE", (network,)
            ).fetchone()
            if locked is None:
                raise NetworkError("network-not-found", str(network))
            _lock_library_membership(conn, library_id)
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
            if membership[0]:
                raise NetworkError("default-upload-library", library_id)
            build = conn.execute(
                "SELECT status FROM public.network_index_build "
                "WHERE network_id = %s ORDER BY generation DESC LIMIT 1",
                (network,),
            ).fetchone()
            if build is not None and build[0] == "running":
                raise NetworkError("build-in-progress", str(network))
            removed = conn.execute(
                "DELETE FROM public.network_source WHERE network_id = %s AND library_id = %s "
                f"RETURNING {MAPPING_COLUMNS}",
                (network, library_id),
            ).fetchall()
            deletion = conn.execute(
                "DELETE FROM public.network_library WHERE network_id = %s AND library_id = %s RETURNING 1",
                (network, library_id),
            ).fetchone()
            if deletion is None:
                raise NetworkError("library-not-removed", library_id)
            releases = []
            if library is not None:
                remaining = conn.execute(
                    "SELECT 1 FROM public.network_library WHERE library_id = %s LIMIT 1", (library_id,)
                ).fetchone()
                if remaining:
                    releases = self._release_after_removal(conn, library_id, library)
                else:
                    self._release_to_personal_library(conn, library_id, library, removed)
        if on_activated is not None:
            for release in releases:
                on_activated(release)
        # The whole-batch Wiki claim runs only after the removal commit stands: a commit that
        # fails here leaves the round exactly as it was, waiting on the remaining votes (issue
        # #540 rework). The per-network sync of a claimed release runs after it, isolated per
        # network (issues #540, #544).
        wiki_release = self._claim_pending_wiki_after_removal(library_id, library) if library else None
        if wiki_release is not None:
            self._sync_release(wiki_release)
        return {
            "network_id": str(network),
            "library_id": library_id,
            "removed": True,
            "mappings_removed": len(removed),
            "was_default": False,
        }

    def _release_after_removal(self, conn, library_id, library):
        # Only unreleased rounds with surviving manual votes can become effective.
        rows = conn.execute(
            f"SELECT DISTINCT ON (s.source_id, s.version) {MAPPING_SELECT} FROM public.network_source s "
            "JOIN public.network_source_activation a USING (library_id, source_id, version) "
            "WHERE s.library_id = %s AND a.snapshot IS NULL AND (s.explicit_vote OR s.reinstated_grant) "
            "AND s.status = 'approved' "
            "AND NOT EXISTS (SELECT 1 FROM public.network_source_rejection r "
            "WHERE (r.library_id, r.source_id) = (s.library_id, s.source_id)) "
            "ORDER BY s.source_id, s.version, s.network_id",
            (library_id,),
        ).fetchall()
        releases = []
        for row in rows:
            mapping = _mapping(row)
            live = self._current_mapped_source(library, mapping)
            if live is None:
                continue
            state = self._approval_state(conn, library_id, live)
            targets = self._claim_activation(conn, library_id, live, state)
            if targets:
                releases.append({"mapping": mapping, "effective": True, "activated_network_ids": targets})
        return releases

    def _release_to_personal_library(self, conn, library_id, library, removed):
        # The deleted association and its recorded source identify a real final unlink.
        # Save the same release receipt used by first selection, without a network target.
        pending = set(
            conn.execute(
                "SELECT a.source_id, a.version FROM public.network_source_activation a "
                "WHERE a.library_id = %s AND a.snapshot IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM public.network_source_rejection r "
                "WHERE (r.library_id, r.source_id) = (a.library_id, a.source_id)) "
                "AND NOT EXISTS (SELECT 1 FROM public.network_source_pending p "
                "WHERE (p.library_id, p.source_id) = (a.library_id, a.source_id))",
                (library_id,),
            )
        )
        for row in removed:
            mapping = _mapping(row)
            if (mapping["source_id"], mapping["version"]) in pending and mapping["status"] != "rejected":
                live = self._current_mapped_source(library, mapping)
                if live is not None:
                    self._save_activation(conn, library_id, live)

    def _current_mapped_source(self, library, mapping):
        try:
            live = self._live_source(library, mapping["source_id"])
        except LibraryError as error:
            if error.reason not in ("source-not-found", "invalid-source-file"):
                raise
            return None
        except NetworkError as error:
            if error.reason != "source-not-current":
                raise
            return None
        return live if _same_snapshot(mapping, live) else None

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

    def register_source(self, library_id, source_id, *, direct_network_id=None, replace=False):
        """Record the current source ``source_id`` of ``library_id`` as ``pending`` in every
        network selecting the library.

        Uploads call this after committing a new source and again for the same bytes, so a failed
        registration can be completed by repeating the upload or calling this method directly.
        A source that is not current records nothing. Existing mappings whose snapshot still
        matches the file keep their decision, so the call never changes a decision and never
        duplicates a row. With ``replace`` — the upload wrote the original anew, as after the
        path was removed — a mapping at that path restarts its admission with the current
        snapshot, without the stale votes. A retry after a failed registration (the marker of
        the interrupted attempt is still there) replaces in the same way. A mapping
        for ``direct_network_id`` records that this network uploaded the source directly; every
        other mapping records that the source came from the library.
        """
        library_id = _library_id(library_id)
        source_id = _source_id(source_id)
        direct = _network_uuid(direct_network_id) if direct_network_id is not None else None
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
            if not replace:
                # An unremoved marker means an earlier registration of this source started but
                # did not commit: the current snapshot at the path still needs its registration,
                # so the retry replaces the mappings at the path just like the upload did.
                replace = (
                    conn.execute(
                        "SELECT 1 FROM public.network_source_pending "
                        "WHERE library_id = %s AND source_id = %s",
                        (library_id, source_id),
                    ).fetchone()
                    is not None
                )
            networks = conn.execute(
                "SELECT network_id FROM public.network_library "
                "WHERE library_id = %s ORDER BY network_id FOR SHARE",
                (library_id,),
            ).fetchall()
            for (network_id,) in networks:
                joined_via = "direct-upload" if network_id == direct else "library"
                added.extend(
                    self._record_sources(
                        conn, network_id, library_id, [source], "pending", joined_via, replace=replace
                    )
                )
            conn.execute(
                "DELETE FROM public.network_source_pending WHERE library_id = %s AND source_id = %s",
                (library_id, source_id),
            )
        return added

    def prepare_reinstatement(self, library_id, library, record):
        """Reconcile the prospective current snapshot before the original is made readable.

        The caller holds the original's lock. A failed DB commit leaves the file expired.
        A failed file commit leaves an expired source whose decisions can be checked again.
        """
        source_id = record["source_id"]
        with connect_database(self.conninfo) as conn, conn.transaction():
            _lock_library_membership(conn, library_id)
            if self._saved_rejection(conn, library_id, source_id) is not None:
                raise NetworkError("invalid-source-state", "此原件已被拒绝。")
            members = conn.execute(
                f"SELECT l.network_id::text, {MAPPING_SELECT}, s.explicit_vote, s.reinstated_grant "
                "FROM public.network_library l LEFT JOIN public.network_source s "
                "ON (s.network_id, s.library_id) = (l.network_id, l.library_id) AND s.source_id = %s "
                "WHERE l.library_id = %s ORDER BY l.network_id FOR SHARE OF l",
                (source_id, library_id),
            ).fetchall()
            if not members:
                return None
            if conn.execute(
                "SELECT 1 FROM public.network_source_pending WHERE library_id = %s AND source_id = %s",
                (library_id, source_id),
            ).fetchone():
                raise NetworkError("source-registration-pending", source_id)
            if not library.original_matches_ingest(record):
                raise NetworkError("invalid-source-state", "无法核验原件或引用位置，请作为新文件上传。")
            version = library.source_versions().get(record["path"])
            # For an unversioned file the API uses the revision after the reinstatement commit.
            live = _mapped_source(record, version if version is not None else library.revision() + 1)
            identity = (library_id, source_id, live["version"])
            old_round = conn.execute(
                "SELECT version, snapshot FROM public.network_source_activation "
                "WHERE library_id = %s AND source_id = %s ORDER BY (version = %s) DESC, version DESC LIMIT 1",
                identity,
            ).fetchone()
            verified = [live]
            if version is not None:
                prior = library.current_before_expiry(record["path"])
                if prior is not None:
                    earlier = _mapped_source(prior, version)
                    if dict(earlier, line_offset=live["line_offset"]) == live:
                        verified.append(earlier)
            admitted = []
            for member, *row, manual, carried in members:
                if row[0] is None:
                    self._record_sources(conn, member, library_id, [live], "pending")
                    continue
                previous = _mapping(row)
                matches = (
                    version is not None
                    and previous["status"] == "approved"
                    and any(_same_snapshot(previous, evidence) for evidence in verified)
                )
                # A matching released snapshot or an ordinary first-selection grant is evidence.
                # An open round requires a real vote or a grant already verified in this round.
                if old_round is None:
                    basis = not manual and not carried
                elif old_round[0] != version:
                    basis = False
                elif old_round[1] is None:
                    basis = manual or carried
                else:
                    basis = old_round[1] in verified
                if matches and basis:
                    admitted.append(member)
                    conn.execute(
                        "UPDATE public.network_source SET line_offset = %s, reinstated_grant = %s "
                        "WHERE network_id = %s AND library_id = %s AND source_id = %s",
                        (live["line_offset"], not manual, member, library_id, source_id),
                    )
                    continue
                conn.execute(
                    "UPDATE public.network_source SET path = %s, version = %s, content_sha256 = %s, "
                    "title = %s, filename = %s, line_count = %s, line_offset = %s, summary = %s, "
                    "status = 'pending', "
                    "explicit_vote = false, reinstated_grant = false "
                    "WHERE network_id = %s AND library_id = %s AND source_id = %s",
                    (*(live[field] for field in SNAPSHOT_FIELDS), member, library_id, source_id),
                )
            complete = len(admitted) == len(members)
            conn.execute(
                "INSERT INTO public.network_source_activation (library_id, source_id, version, snapshot) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (library_id, source_id, version) "
                "DO UPDATE SET snapshot = EXCLUDED.snapshot",
                (*identity, Jsonb(live) if complete else None),
            )
        return (
            {"mapping": dict(live, library_id=library_id), "activated_network_ids": admitted}
            if complete
            else None
        )

    def list_pending(self, network_id, *, library_id=None):
        """The mappings of selected libraries that wait for the user's consent."""
        return self.list_mappings(network_id, library_id=library_id, status="pending")

    def wiki_vote_progress(self, library_id, change_id, *, runtime_dir):
        """Current votes on a whole compilation, independent of source admission."""
        return self._wiki_vote(library_id, change_id, runtime_dir)

    def approve_wiki(self, network_id, library_id, change_id, *, runtime_dir, selected_at=None):
        member = self._wiki_member(network_id, library_id, selected_at)
        return self._wiki_vote(library_id, change_id, runtime_dir, member)

    def reject_wiki(self, network_id, library_id, change_id, reason, *, runtime_dir, selected_at=None):
        member = self._wiki_member(network_id, library_id, selected_at)
        return self._wiki_vote(library_id, change_id, runtime_dir, member, _reason(reason))

    def _wiki_member(self, network_id, library_id, selected_at):
        """Delayed actions pass the selection observed at review. Bind direct calls at entry."""
        network = str(_network_uuid(network_id))
        _library_id(library_id)
        if selected_at is None:
            for row in self.list_libraries(network):
                if row["library_id"] == library_id:
                    return network, row["selected_at"]
            raise NetworkError("library-not-selected", library_id)
        return network, selected_at

    def _wiki_vote(self, library_id, change_id, runtime_dir, member=None, reason=None):
        """Only the vote completing the batch returns ready. Publication must recheck it."""
        library = self.libraries.get(_library_id(library_id))
        store = WikiCandidates(runtime_dir, library)
        with library.locked(), connect_database(self.conninfo) as conn, conn.transaction():
            members = _vote_members(conn, library_id)
            network = None
            if member is not None:
                network, selected_at = member
                if network not in members:
                    raise NetworkError("library-not-selected", library_id)
                if selected_at != members[network]:
                    raise NetworkError("version-changed", "stale library selection")
            batch = store.current(change_id)
            if not batch:
                raise NetworkError("version-changed", "stale Wiki candidate")
            # A network leaving and selecting the same library again needs a fresh vote.
            approved = _wiki_approvals(batch, members)
            if batch["reason"] and network is not None and reason is None:
                raise NetworkError("wiki-rejected", change_id)
            if network in approved and reason is not None:
                raise NetworkError("already-approved", change_id)
            # A released batch is frozen: no membership that joined later, and no later decision,
            # reaches the record the publication kept.
            if batch.get("published"):
                if network is not None and network not in approved:
                    raise NetworkError("wiki-published", change_id)
                return {
                    "library_id": library_id,
                    "change_id": change_id,
                    "status": "approved",
                    "selected_at": members,
                    "approved": sorted(batch.get("approvals", {})),
                    "waiting": [],
                    "reason": None,
                    "rejected_by": None,
                    "ready": False,
                }

            added = False
            if network is not None and network not in approved and not batch["reason"]:
                if reason is not None:
                    batch = store.record_rejection(change_id, reason, network_id=network)
                else:
                    store.record_approval(change_id, network, members[network])
                    approved.add(network)
                    added = True

            waiting = sorted(members.keys() - approved)
            status = "approved" if members and not waiting else "pending"
            if batch["reason"]:
                status, waiting = "rejected", []
            return {
                "library_id": library_id,
                "change_id": change_id,
                "status": status,
                "selected_at": members,
                "approved": sorted(approved),
                "waiting": waiting,
                "reason": batch["reason"],
                "rejected_by": batch.get("rejected_by"),
                "ready": added and status == "approved",
            }

    @contextmanager
    def wiki_publish_guard(self, library_id, change_id, *, runtime_dir, selected_at):
        """Use the full selected_at from the vote or progress read. Commit only inside this block.

        Each entry reads the exact batch and its live evidence afresh. No grant is persisted.
        """
        library = self.libraries.get(_library_id(library_id))
        store = WikiCandidates(runtime_dir, library)
        with library.locked(), connect_database(self.conninfo) as conn, conn.transaction():
            members = _vote_members(conn, library_id)
            batch = store.current(change_id)
            if not batch or not members or members != selected_at:
                raise NetworkError("version-changed", "stale Wiki candidate or membership")
            _verify_release(conn, library_id, library, store, batch, members)
            yield batch

    def publish_wiki(self, library_id, change_id, *, runtime_dir, selected_at=None):
        """Publish the whole checked batch in one commit once every network has voted (issue #538).

        The call rechecks, in the scope that holds the membership lock, the same things the vote
        judged: the exact batch, the unanimity of the current memberships, the reviewed evidence
        and the approval state of every cited source. The release is the reviewed texts with the
        backlinks between them, every link to a dropped article taken out and the rebuilt
        ``lore/relations.jsonl`` — one ``library.apply``, so no partial switch can appear. The
        commit is kept beside the approvals it carried, and a repeat of the call returns that
        record without publishing again; a failed call can be retried the same way, and one whose
        commit outcome stayed unknown must be settled against the Git history first. Without
        ``selected_at`` the current memberships are the ones judged; the search index and the
        manual rebuilds stay out of this call. Once the release commit stands, each network that
        approved it receives exactly one incremental sync, run after the transaction and isolated
        per network: a failure is reported on the result under ``sync`` and retried per network,
        and it never fails the publication itself (issue #544).
        """
        library_id = _library_id(library_id)
        library = self.libraries.get(library_id)
        store = WikiCandidates(runtime_dir, library)
        with library.locked(), connect_database(self.conninfo) as conn, conn.transaction():
            members = _vote_members(conn, library_id)
            batch = store.current(change_id)
            if batch and batch.get("published"):
                try:
                    # A repeat of the call also rewrites a history copy a failure may have lost.
                    batch = store.record_publication(
                        change_id, batch["published"]["commit"], batch["published"]["revision"]
                    )
                except OSError:
                    pass  # the records stay as they are; the result is still the commit
                # A repeat never syncs again: the first call already did, per network once.
                return dict(_published_result(library_id, change_id, batch), sync=None)
            repaired = _repair_release_record(store, library, batch, change_id)
            if repaired is not None:
                return dict(_published_result(library_id, change_id, repaired), sync=None)
            if selected_at is None:
                selected_at = members
            if not batch or not members or members != selected_at:
                raise NetworkError("version-changed", "stale Wiki candidate or membership")
            saved = self._release_wiki_batch(conn, library_id, library, store, batch, members)
            published = _published_result(library_id, change_id, saved)
        # Past the membership lock and the database transaction, so no remote call can ever run
        # inside them: the release commit stands on its own, and each network that approved the
        # release receives exactly one incremental sync, isolated from the others (issue #544).
        published["sync"] = self._sync_release(saved)
        return published

    def _release_wiki_batch(self, conn, library_id, library, store, batch, members):
        """Commit one whole batch under the held membership lock and save the release record.

        The caller has already judged the batch and the memberships (issue #538). The release
        is the reviewed texts with the backlinks between them, every link to a dropped article
        taken out and the rebuilt ``lore/relations.jsonl`` — one ``library.apply``, so no
        partial switch can appear. The ordinary release path and the release that a membership
        change claims (issue #540) share this core.
        """
        change_id = batch["change_id"]
        _verify_release(conn, library_id, library, store, batch, members)
        changes = release_changes(library, batch["items"])
        relations = relations_bytes(library, changes, [])
        if relations is not None:
            changes[RELATIONS_FILE] = relations
        actions = [item["action"] for item in batch["items"]]
        summary = (
            f"wiki release {change_id}: {actions.count('create')} new, "
            f"{actions.count('update')} updated, {actions.count('remove')} removed"
        )
        try:
            revision, commit = library.apply(changes, "wiki-release", summary)
        except LibraryError as error:
            if error.reason == "commit-outcome-unknown":
                # The commit may exist: settle it against the history before any retry.
                raise NetworkError("commit-outcome-unknown", str(error)) from error
            raise NetworkError("version-changed", f"the release did not commit: {error}") from error
        try:
            return store.record_publication(change_id, commit, revision)
        except OSError:
            # The commit stands on its own; a later call repairs the record from the history.
            return dict(batch, published={"commit": commit, "revision": revision})

    def _claim_pending_wiki_after_removal(self, library_id, library):
        """Claim a whole-batch release that the committed removal completed (issue #540 rework).

        Runs after the removal transaction committed, in the same lock order as a manual vote:
        the library lock first (reentrant when the caller already holds it), then the membership
        lock, with the pending candidate, the members right now and the reviewed evidence read
        and rejudged inside both. The old order — membership first, the library again for the
        candidate record — starved against a vote holding the library lock and waiting for the
        membership one. The remote sync of a claimed release belongs to the caller, outside
        both locks. A batch the removal made unanimous — or the valid pending batch at the last
        unlink, where the empty electorate judges it ordinarily — commits exactly once. A
        rejected, published, stale or unverifiable candidate is left standing: nothing revives
        it, and if the removal itself failed, this is never reached and the round keeps waiting
        on the remaining votes.
        """
        if self.runtime_dir is None:
            # A service assembled without the candidate directory leaves the rejudgement to the
            # explicit vote and publication calls, as before this entry existed.
            return None
        store = WikiCandidates(self.runtime_dir, library)
        with library.locked(), connect_database(self.conninfo) as conn, conn.transaction():
            try:
                batch = store.pending()
                if batch is None:
                    return None
                members = _vote_members(conn, library_id)
                if _wiki_approvals(batch, members) != members.keys():
                    return None
                return self._release_wiki_batch(conn, library_id, library, store, batch, members)
            except (NetworkError, LibraryError, ValueError):
                # An expired original or broken evidence is not revived by a membership change.
                return None

    def _sync_release(self, saved):
        """One incremental sync per approving member network; a failure is reported, never raised.

        The sync runs after the publication transaction and outside the membership lock. Only
        networks that are members right now are updated (issue #540): an approval a network
        carried before it departed is history, not a target. A network whose index is not
        configured or whose sync fails is named on the result; the page retry per network
        resumes exactly what failed.
        """
        index = getattr(self, "index", None)
        if index is None:
            return None
        with connect_database(self.conninfo) as conn:
            members = {
                row[0]
                for row in conn.execute(
                    "SELECT network_id::text FROM public.network_library WHERE library_id = %s",
                    (saved["library_id"],),
                ).fetchall()
            }
        results = {}
        for network in sorted((saved.get("approvals") or {}).keys() & members):
            try:
                results[network] = index.sync_wiki_release(network, saved["library_id"])
            except (LightRAGError, NetworkError, LibraryError, psycopg.Error) as error:
                getLogger(__name__).warning("Release sync failed for network %s: %s", network, error)
                results[network] = {"state": "failed", "error": str(error), "items": []}
        return results

    def pending_items(self, network_id):
        """Actionable versions of the network's pending originals, without excerpts."""
        items = []
        mappings = self.list_pending(network_id)
        if not mappings:
            return items
        with connect_database(self.conninfo) as conn:
            for mapping in mappings:
                library_id = mapping["library_id"]
                try:
                    library = self.libraries.get(library_id)
                except LibraryError as error:
                    if error.reason in ("library-not-found", "library-archived"):
                        continue
                    raise
                with library.locked():
                    live = self._current_mapped_source(library, mapping)
                    if live is None:
                        continue
                    state = self._approval_state(conn, library_id, live)
                    if (
                        state["unregistered"]
                        or state["rejected"]
                        or state["effective"]
                        or mapping["network_id"] not in state["members"]
                        or mapping["network_id"] in state["accepted"]
                    ):
                        continue
                    items.append({k: mapping[k] for k in ("library_id", "source_id", "version", "filename")})
        return items

    def source_admission(self, library_id, source_id):
        """Current personal-library decision and the required networks for that exact original."""
        library = self.libraries.get(_library_id(library_id))
        with library.locked(), connect_database(self.conninfo) as conn:
            live = self._live_source(library, _source_id(source_id))
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            state = self._approval_state(conn, library_id, live)
            rejection = self._saved_rejection(conn, library_id, source_id) if state["rejected"] else None

        if rejection:
            decision = "rejected"
        elif not state["effective"]:
            decision = "pending"
        elif state["members"]:
            decision = "approved"
        else:
            decision = "not_required"
        networks, waiting = [], []
        accepted = set(state["accepted"])
        for member in state["members"]:
            if rejection:
                status = "rejected" if member == rejection["network_id"] else "closed"
            elif state["effective"] or member in accepted:
                status = "approved"
            else:
                status = "pending"
                waiting.append(member)
            networks.append({"network_id": member, "status": status})
        return {
            "library_id": library_id,
            "source_id": source_id,
            "version": live["version"],
            "decision": decision,
            "networks": networks,
            "pending_network_ids": waiting,
            "rejection": {k: rejection[k] for k in ("network_id", "version", "reason")}
            if rejection
            else None,
        }

    def reject(self, network_id, library_id, source_id, version, reason):
        """Reject the source ``source_id`` of a selected library at ``version`` with a reason.

        One rejection ends the approval of the whole source for every network: the votes already
        cast stop counting, every mapping of the source becomes ``rejected`` and no incremental
        update is announced. The call names the version it judged; the live source must still be
        at that version and match its snapshot, and a round the votes have already completed is
        not overturned: an effective approval refuses the rejection with ``source-approved``.
        The reason is required. The rejection is kept with the identity of the rejecting
        network, so removing an association loses neither; repeating the call keeps the first
        saved reason and changes nothing.
        """
        network = _network_uuid(network_id)
        library_id = _library_id(library_id)
        source_id = _source_id(source_id)
        version = _version(version)
        reason = _reason(reason)
        with ExitStack() as source_lock, connect_database(self.conninfo) as conn, conn.transaction():
            self._require_network(conn, network)
            if not self._is_selected(conn, network, library_id):
                raise NetworkError("library-not-selected", library_id)
            library = self.libraries.get(library_id)
            source_lock.enter_context(library.locked())
            _lock_library_membership(conn, library_id)
            saved = self._saved_rejection(conn, library_id, source_id)
            if saved is not None:
                return saved
            row = conn.execute(
                f"SELECT {MAPPING_COLUMNS} FROM public.network_source "
                "WHERE network_id = %s AND library_id = %s AND source_id = %s FOR UPDATE",
                (network, library_id, source_id),
            ).fetchone()
            if row is None:
                raise NetworkError("mapping-not-found", f"{library_id}/{source_id}")
            mapping = _mapping(row)
            live = self._live_source(library, source_id)
            if live["path"] != mapping["path"]:
                raise NetworkError("source-moved", live["path"])
            if live["version"] != version:
                raise NetworkError(
                    "version-changed", f"source {source_id} is at version {live['version']}, not {version}"
                )
            if mapping["version"] == version and not _same_snapshot(mapping, live):
                raise NetworkError("source-changed", f"source {source_id} changed without a new version")
            state = self._approval_state(conn, library_id, live)
            if state["unregistered"]:
                raise NetworkError("source-registration-pending", source_id)
            if state["effective"]:
                raise NetworkError("source-approved", f"source {source_id} was already approved")
            conn.execute(
                "INSERT INTO public.network_source_rejection "
                "(library_id, source_id, version, network_id, reason) VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (library_id, source_id) DO NOTHING",
                (library_id, source_id, version, network, reason),
            )
            # The whole material is refused: the decision of every network ends here.
            conn.execute(
                "UPDATE public.network_source SET status = 'rejected' "
                "WHERE library_id = %s AND source_id = %s AND status <> 'rejected'",
                (library_id, source_id),
            )
            return self._saved_rejection(conn, library_id, source_id)

    def rejections_for_sources(self, library_id, source_ids):
        """Saved decisions for management pages, including decisions by a since-removed network."""
        with connect_database(self.conninfo) as conn:
            rows = conn.execute(
                "SELECT r.source_id, COALESCE(n.name, r.network_id::text), r.reason "
                "FROM public.network_source_rejection r LEFT JOIN public.network n ON n.id = r.network_id "
                "WHERE r.library_id = %s AND r.source_id = ANY(%s)",
                (_library_id(library_id), source_ids),
            ).fetchall()
        return {source_id: {"network": name, "reason": reason} for source_id, name, reason in rows}

    def source_rejection(self, library_id, source_id):
        """The saved rejection of this source with its reason and rejecting network, or ``None``
        while the source is not rejected. Reads only the rejection record, so it survives the
        removal of associations and a restart of the service.
        """
        library_id = _library_id(library_id)
        source_id = _source_id(source_id)
        with connect_database(self.conninfo) as conn:
            return self._saved_rejection(conn, library_id, source_id)

    @staticmethod
    def _saved_rejection(conn, library_id, source_id):
        row = conn.execute(
            "SELECT r.library_id, r.source_id, r.version, r.network_id::text, r.reason, r.decided_at "
            "FROM public.network_source_rejection r "
            "WHERE r.library_id = %s AND r.source_id = %s",
            (library_id, source_id),
        ).fetchone()
        if row is None:
            return None
        return {
            "library_id": row[0],
            "source_id": row[1],
            "version": row[2],
            "network_id": row[3],
            "reason": row[4],
            "decided_at": _instant(row[5]),
        }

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
        return self.approve_with_result(network_id, library_id, source_id, version)["mapping"]

    def approve_with_result(self, network_id, library_id, source_id, version):
        """Record this network's vote. Only the transaction completing the snapshot returns
        networks to update. The mapping retains the local decision used by management callers,
        and ``progress`` is the overall decision and member progress read from the same
        transaction, so the vote commits or the caller sees neither.
        """
        network = _network_uuid(network_id)
        library_id = _library_id(library_id)
        source_id = _source_id(source_id)
        version = _version(version)
        # Keep the original stable until the database transaction has actually committed.
        with ExitStack() as source_lock, connect_database(self.conninfo) as conn, conn.transaction():
            self._require_network(conn, network)
            if not self._is_selected(conn, network, library_id):
                raise NetworkError("library-not-selected", library_id)
            library = self.libraries.get(library_id)
            source_lock.enter_context(library.locked())
            if str(network) not in _vote_members(conn, library_id):
                raise NetworkError("library-not-selected", library_id)
            # A late vote cannot revive a rejected source or touch its saved reason.
            if self._saved_rejection(conn, library_id, source_id) is not None:
                raise NetworkError("source-rejected", f"source {source_id} was rejected")
            row = conn.execute(
                f"SELECT {MAPPING_COLUMNS} FROM public.network_source "
                "WHERE network_id = %s AND library_id = %s AND source_id = %s FOR UPDATE",
                (network, library_id, source_id),
            ).fetchone()
            if row is None:
                raise NetworkError("mapping-not-found", f"{library_id}/{source_id}")
            mapping = _mapping(row)
            live = self._live_source(library, source_id)
            if live["path"] != mapping["path"]:
                raise NetworkError("source-moved", live["path"])
            if live["version"] != version:
                raise NetworkError(
                    "version-changed", f"source {source_id} is at version {live['version']}, not {version}"
                )
            if mapping["version"] == version and not _same_snapshot(mapping, live):
                raise NetworkError("source-changed", f"source {source_id} changed without a new version")
            before = self._approval_state(conn, library_id, live)
            if before["unregistered"]:
                raise NetworkError("source-registration-pending", source_id)
            changed = mapping["status"] != "approved" or mapping["version"] != version
            # A newly associated network's first-selection grant cannot stand in for a
            # manual vote on a still pending source. Its explicit approval can confirm it.
            if not changed and (before["effective"] or str(network) in before["voters"]):
                return {
                    "mapping": mapping,
                    "effective": before["effective"],
                    "activated_network_ids": [],
                    "progress": self._admission_progress(library_id, source_id, version, before),
                }
            self._track_approval(conn, library_id, live)
            updated = conn.execute(
                "UPDATE public.network_source SET version = %s, content_sha256 = %s, "
                "title = %s, filename = %s, line_count = %s, line_offset = %s, summary = %s, "
                "status = 'approved', explicit_vote = true "
                "WHERE network_id = %s AND library_id = %s AND source_id = %s "
                f"RETURNING {MAPPING_COLUMNS}",
                (
                    version,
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
            mapping = _mapping(updated)
            state = self._approval_state(conn, library_id, live)
            activate = [] if before["effective"] else self._claim_activation(conn, library_id, live, state)
            return {
                "mapping": mapping,
                "effective": state["effective"],
                "activated_network_ids": activate,
                "progress": self._admission_progress(library_id, source_id, version, state),
            }

    @staticmethod
    def _admission_progress(library_id, source_id, version, state):
        """The overall decision and member progress of the source, from the same transaction
        snapshot as the vote: approval is not retrieval, and a rejection cannot be reached here
        because the vote refuses one first.
        """
        networks, waiting = [], []
        accepted = set(state["accepted"])
        for member in state["members"]:
            if state["effective"] or member in accepted:
                status = "approved"
            else:
                status = "pending"
                waiting.append(member)
            networks.append({"network_id": member, "status": status})
        return {
            "library_id": library_id,
            "source_id": source_id,
            "version": version,
            "decision": ("approved" if state["members"] else "not_required")
            if state["effective"]
            else "pending",
            "networks": networks,
            "pending_network_ids": waiting,
            "rejection": None,
        }

    @staticmethod
    def _save_activation(conn, library_id, live):
        return conn.execute(
            "UPDATE public.network_source_activation SET snapshot = %s "
            "WHERE library_id = %s AND source_id = %s AND version = %s AND snapshot IS NULL "
            "RETURNING version",
            (Jsonb(live), library_id, live["source_id"], live["version"]),
        ).fetchone()

    @classmethod
    def _claim_activation(cls, conn, library_id, live, state):
        if state["effective"] and state["network_ids"] and cls._save_activation(conn, library_id, live):
            return state["network_ids"]
        return []

    def source_approval(self, library_id, source_id, version):
        """Whether this live source version is effective, and which current networks can use it.
        A valid ordinary source can be effective with no networks. Unavailable, stale or
        incompletely approved sources have no eligible networks.
        """
        library_id = _library_id(library_id)
        source_id = _source_id(source_id)
        version = _version(version)
        unavailable = {"effective": False, "network_ids": []}
        try:
            library = self.libraries.get(library_id)
            with library.locked(), connect_database(self.conninfo) as conn:
                record = library.record(source_id)
                if not active_source(record, today().isoformat()):
                    return unavailable
                live = self._live_source(library, source_id)
                if live["version"] != version:
                    return unavailable
                state = self._approval_state(conn, library_id, live)
        except LibraryError:
            return unavailable
        except NetworkError as error:
            if error.reason == "source-not-current":
                return unavailable
            raise
        return {"effective": state["effective"], "network_ids": state["network_ids"]}

    @staticmethod
    def _approval_state(conn, library_id, live):
        # One SQL snapshot for the registration marker, release receipt, memberships and
        # all votes. Keep an empty electorate distinguishable from a missing decision.
        rows = conn.execute(
            "SELECT p.unregistered, r.version IS NOT NULL, "
            "a.version IS NOT NULL OR (l.network_id IS NULL AND EXISTS ("
            "SELECT 1 FROM public.network_source_activation history "
            "WHERE history.library_id = %s AND history.source_id = %s)), a.snapshot, "
            "l.network_id::text, "
            f"{MAPPING_SELECT}, (s.explicit_vote OR s.reinstated_grant) "
            "FROM (SELECT EXISTS(SELECT 1 FROM public.network_source_pending "
            "WHERE library_id = %s AND source_id = %s) AS unregistered) p "
            "LEFT JOIN public.network_source_rejection r ON r.library_id = %s AND r.source_id = %s "
            "LEFT JOIN public.network_source_activation a ON a.library_id = %s AND a.source_id = %s "
            "AND a.version = %s LEFT JOIN public.network_library l ON l.library_id = %s "
            "LEFT JOIN public.network_source s ON s.network_id = l.network_id "
            "AND s.library_id = l.library_id AND s.source_id = %s ORDER BY l.network_id",
            (
                library_id,
                live["source_id"],
                library_id,
                live["source_id"],
                library_id,
                live["source_id"],
                library_id,
                live["source_id"],
                live["version"],
                library_id,
                live["source_id"],
            ),
        ).fetchall()
        unregistered, rejected, tracked, receipt = rows[0][:4]
        members, approved, voters = [], [], []
        for _, _, _, _, member, *fields, explicit in rows:
            if member is None:
                continue
            members.append(member)
            mapping = _mapping(fields) if fields[0] is not None else None
            if mapping and mapping["status"] == "approved" and _same_snapshot(mapping, live):
                approved.append(member)
                if explicit:
                    voters.append(member)
        if receipt is not None:
            effective = receipt == live
        elif tracked:
            effective = bool(members) and voters == members
        else:
            # Ordinary or historically selected material has no pending approval round.
            effective = approved == members
        effective = effective and not unregistered and not rejected
        return {
            "effective": effective,
            "network_ids": approved if effective else [],
            "members": members,
            "accepted": approved if receipt == live or not tracked else voters,
            "voters": voters,
            "unregistered": unregistered,
            "rejected": rejected,
        }

    @staticmethod
    def _track_approval(conn, library_id, source):
        conn.execute(
            "INSERT INTO public.network_source_activation (library_id, source_id, version) "
            "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (library_id, source["source_id"], source["version"]),
        )

    @staticmethod
    def _live_source(library, source_id):
        record = library.record(source_id)
        if record["status"] != "current" or _past_validity(record):
            raise NetworkError("source-not-current", record["path"])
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
    def _record_sources(
        conn, network_id, library_id, sources, status, joined_via="library", *, replace=False
    ):
        # Only the through-0005 upgrade fixture records mappings before 0008 exists; there is
        # nothing to refuse yet, and no production path runs this code on an older schema.
        rejections_tracked = conn.execute(
            "SELECT to_regclass('public.network_source_rejection') IS NOT NULL"
        ).fetchone()[0]
        added = []
        for source in sources:
            # A rejected source stays refused: first selection, refresh and registration record
            # only a rejected mapping and never reopen its approval.
            recorded = (
                "rejected"
                if rejections_tracked
                and conn.execute(
                    "SELECT 1 FROM public.network_source_rejection WHERE library_id = %s AND source_id = %s",
                    (library_id, source["source_id"]),
                ).fetchone()
                else status
            )
            snapshot = (
                source["source_id"],
                source["path"],
                source["version"],
                source["content_sha256"],
                source["title"],
                source["filename"],
                source["line_count"],
                source["line_offset"],
                source["summary"],
            )
            # Only a re-upload that wrote the original anew (``replace``) restarts the admission
            # of a mapping at this path: it takes the current snapshot and loses the stale votes.
            # Reading the library again or repeating a registration never touches a mapping.
            # Only schemas from 0006 on carry the vote columns the reset clears.
            votes = (
                "".join(
                    f", {name} = false"
                    for (name,) in conn.execute(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = 'network_source' "
                        "AND column_name IN ('explicit_vote', 'reinstated_grant') "
                        "ORDER BY column_name DESC"
                    ).fetchall()
                )
                if replace
                else ""
            )
            row = (
                conn.execute(
                    "UPDATE public.network_source SET source_id = %s, version = %s, content_sha256 = %s, "
                    "title = %s, filename = %s, line_count = %s, line_offset = %s, summary = %s, "
                    f"status = %s{votes} "
                    "WHERE network_id = %s AND library_id = %s AND path = %s "
                    "AND (source_id, version, content_sha256, title, filename, line_count, line_offset, "
                    "summary) IS DISTINCT FROM (%s, %s, %s, %s, %s, %s, %s, %s) "
                    f"RETURNING {MAPPING_COLUMNS}",
                    (
                        *snapshot[:1],
                        *snapshot[2:],
                        recorded,
                        network_id,
                        library_id,
                        source["path"],
                        *snapshot[:1],
                        *snapshot[2:],
                    ),
                ).fetchone()
                if replace
                else None
            )
            if row is None:
                row = conn.execute(
                    "INSERT INTO public.network_source ("
                    "network_id, library_id, source_id, path, version, content_sha256, title, filename, "
                    "line_count, line_offset, summary, status, joined_via) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT DO NOTHING "
                    f"RETURNING {MAPPING_COLUMNS}",
                    (
                        network_id,
                        library_id,
                        *snapshot,
                        recorded,
                        joined_via,
                    ),
                ).fetchone()
            if row is not None:
                if recorded == "pending":
                    NetworkService._track_approval(conn, library_id, source)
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
        the library is made through the library root with the generated name ``upload-<network
        uuid>`` and title from the network name, then recorded as the selected default in one
        transaction; a user library of a similar name is never taken over. A failure to record
        it raises ``upload-library-unregistered`` naming the created library, records no default
        and deletes nothing. The library already bound is checked through the open-library
        accessor, so an archived or missing one is refused rather than replaced.
        """
        network = _network_uuid(network_id)
        created = None
        with connect_database(self.conninfo) as conn:
            try:
                with conn.transaction():
                    row = conn.execute(
                        "SELECT name FROM public.network WHERE id = %s FOR UPDATE", (network,)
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
                        name = f"upload-{network.hex}"
                        library = self.hub.create(name=name, title=f"{row[0]} 上传库")
                        try:
                            library_id = library.config()["wiki_id"]
                        finally:
                            library.close()
                        created = (library_id, name)
                        _lock_library_membership(conn, library_id)
                        # The library was created before this lock; an archive that read zero
                        # references may have run meanwhile (issue #541). Opened again here, an
                        # archived one is refused before a default membership can point at it.
                        self.libraries.get(library_id)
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
            except (psycopg.Error, LibraryError) as error:
                if created is None:
                    raise
                raise NetworkError(
                    "upload-library-unregistered",
                    f"library {created[0]} ({created[1]}) was created but not registered "
                    f"for network {network}: {type(error).__name__}",
                ) from error
        self.libraries.get(result["library_id"])
        return result

    @contextmanager
    def archive_reference_guard(self, library_id):
        """Hold the membership lock of ``library_id`` and report the networks selecting it.

        The archive caller of the ``files`` storage uses this to check the current references and
        to archive while no new membership can be recorded (issue #541): the session-level
        advisory lock is the one ``select_library`` takes for its transaction, so a first
        association either commits before the reported read and is reported, or waits and then
        finds the library archived. The reported rows are ``{network_id, network_name,
        is_default}``. The caller decides what the references mean; the guard itself changes
        nothing. A failure of the network query raises: a check that could not be read is never
        read as no references. Contention longer than the connection's lock timeout raises
        ``library-unavailable``.
        """
        library_id = _library_id(library_id)
        with connect_database(self.conninfo) as conn:
            try:
                conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 472))", (library_id,))
            except (psycopg.errors.LockNotAvailable, psycopg.errors.QueryCanceled):
                # The wait hit the lock or the statement timeout: another membership write of
                # this library holds the lock. Said as busy, never read as no references.
                raise NetworkError("library-unavailable", f"library {library_id} is busy") from None
            try:
                rows = conn.execute(
                    "SELECT l.network_id::text, n.name, l.is_default FROM public.network_library l "
                    "JOIN public.network n ON n.id = l.network_id "
                    "WHERE l.library_id = %s ORDER BY n.created_at, n.name",
                    (library_id,),
                ).fetchall()
                yield [{"network_id": row[0], "network_name": row[1], "is_default": row[2]} for row in rows]
            finally:
                # The read may have failed mid-transaction; the rollback lets the unlock run.
                conn.rollback()
                conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 472))", (library_id,))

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

    def voted_mappings(self, network_id, *, library_id=None, source_id=None, include_selected=False):
        """Votes and verified reinstatement grants; index progress also includes ordinary initial grants."""
        clauses = ["s.network_id = %s", "s.status = 'approved'"]
        if not include_selected:
            clauses.extend(["(s.explicit_vote OR s.reinstated_grant)", "a.version IS NOT NULL"])
        params = [_network_uuid(network_id)]
        if library_id is not None:
            clauses.append("s.library_id = %s")
            params.append(_library_id(library_id))
        if source_id is not None:
            clauses.append("s.source_id = %s")
            params.append(_source_id(source_id))
        with connect_database(self.conninfo) as conn:
            rows = conn.execute(
                f"SELECT {MAPPING_SELECT}, a.version, a.snapshot FROM public.network_source s "
                "LEFT JOIN public.network_source_activation a USING (library_id, source_id, version) "
                f"WHERE {' AND '.join(clauses)}",
                params,
            ).fetchall()
        votes = []
        for row in rows:
            mapping = _mapping(row)
            mapping["released"] = row[-2] is None or (
                row[-1] is not None and _same_snapshot(mapping, row[-1])
            )
            votes.append(mapping)
        return votes

    def pending_vote_progress(self, network_id):
        """Count matching manual votes for open rounds against today's library memberships."""
        matches = " AND ".join(f"v.{field} IS NOT DISTINCT FROM m.{field}" for field in SNAPSHOT_FIELDS)
        with connect_database(self.conninfo) as conn:
            rows = conn.execute(
                "SELECT m.library_id, m.source_id, m.version, count(*), "
                "array_agg(n.name ORDER BY n.name) FILTER (WHERE v.network_id IS NULL) "
                "FROM public.network_source m JOIN public.network_source_activation a "
                "USING (library_id, source_id, version) "
                "JOIN public.network_library member ON member.library_id = m.library_id "
                "JOIN public.network n ON n.id = member.network_id "
                "LEFT JOIN public.network_source v ON v.network_id = member.network_id "
                "AND v.library_id = m.library_id AND v.source_id = m.source_id "
                f"AND v.status = 'approved' AND (v.explicit_vote OR v.reinstated_grant) AND {matches} "
                "WHERE m.network_id = %s AND m.status IN ('approved', 'pending') AND a.snapshot IS NULL "
                "GROUP BY m.library_id, m.source_id, m.version",
                (_network_uuid(network_id),),
            ).fetchall()
        return {
            (library_id, source_id, version): {"total": total, "waiting": waiting or []}
            for library_id, source_id, version, total, waiting in rows
        }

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
