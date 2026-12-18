"""Raw source ingestion (LL-F18) and its personal lifecycle (LL #50 B1).

Original bytes live in managed local storage, metadata in PostgreSQL. A source is one immutable
edition of one uploaded text file (Markdown, CSV or JSONL read as UTF-8 text): the first upload is
version 1, an owner replacement publishes a new UUID as the next version and keeps its predecessor
resolvable. Its UUID is the stable identity; the filename is display metadata only. A source the
owner removed stays stored but is no longer evidence: it is absent from listings, resolution and
citation credit.
"""

import hashlib
import json
import re
import unicodedata
from datetime import UTC
from uuid import UUID, uuid4

from psycopg import sql

from lore_library.lifecycle import validate_source_precondition
from lore_library.problems import Problem
from lore_library.repository import advance_corpus

MAX_BYTES = 1_048_576
FORMATS = {".md": "md", ".csv": "csv", ".jsonl": "jsonl"}
META = "id, library_id, filename, format, version, byte_size, sha256, created_at"
STATUS = 9  # position of the lifecycle status in an edition row (META, line_count, status)
SOURCE_COLUMNS = {
    "id": ("uuid", "NO"),
    "library_id": ("uuid", "NO"),
    "filename": ("text", "NO"),
    "format": ("text", "NO"),
    "version": ("integer", "NO"),
    "byte_size": ("integer", "NO"),
    "line_count": ("integer", "NO"),
    "sha256": ("text", "NO"),
    "created_at": ("timestamp with time zone", "NO"),
}
RUNTIME_PRIVILEGES = {"SELECT", "INSERT"}  # originals are immutable: no mutation for the runtime
CURRENT, SUPERSEDED, REMOVED = "current", "superseded", "removed"


def editions(suffix):
    """The library's edition rows, each joined with its lifecycle status, filtered by ``suffix``."""
    columns = sql.SQL(", ").join(sql.SQL(f"s.{name}") for name in (META + ", line_count").split(", "))
    return sql.SQL(
        "SELECT {columns}, COALESCE(l.status, 'current') FROM public.raw_source s "
        "LEFT JOIN public.raw_source_lifecycle l "
        "ON (l.source_id, l.library_id) = (s.id, s.library_id) WHERE s.library_id = %s"
    ).format(columns=columns) + sql.SQL(suffix)


def require_store(store):
    if store is None:
        raise Problem("persistence-unavailable")


def stem(filename):
    return filename.rsplit(".", 1)[0]


def count_lines(data):
    """Lines end with LF; a trailing LF does not start another line."""
    return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)


def validate_upload(filename, data):
    """Return the format, or raise invalid-input / source-too-large / unsupported-media-type."""
    if not isinstance(filename, str) or not 1 <= len(filename) <= 255:
        raise Problem("invalid-input")
    name = stem(filename)
    if (
        not name
        or not name.strip()
        or name in (".", "..")
        or any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") or c in "/\\" for c in filename)
    ):
        raise Problem("invalid-input")
    suffix = "." + filename.rsplit(".", 1)[1].lower() if "." in filename else ""
    if suffix not in FORMATS:
        raise Problem("unsupported-media-type")
    if len(data) > MAX_BYTES:
        raise Problem("source-too-large")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Problem("invalid-input") from None
    if not text.strip() or "\0" in text or text.startswith("﻿"):
        raise Problem("invalid-input")
    return FORMATS[suffix]


def serialize(row):
    return {
        "id": str(row[0]),
        "library_id": str(row[1]),
        "filename": row[2],
        "format": row[3],
        "version": row[4],
        "byte_size": row[5],
        "sha256": row[6],
        "created_at": row[7].astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z"),
    }


def require_library(conn, library_id, *, lock=False, active=False):
    statement = "SELECT status FROM public.library WHERE id = %s" + (" FOR UPDATE" if lock else "")
    row = conn.execute(statement, (library_id,)).fetchone()
    if row is None:
        raise Problem("library-not-found")
    if active and row[0] != "active":
        raise Problem("library-archived")
    return row[0]


def insert_edition(conn, source_id, library_id, filename, source_format, version, data):
    return conn.execute(
        sql.SQL(
            "INSERT INTO public.raw_source (id, library_id, filename, format, version, byte_size, "
            "line_count, sha256) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING {}"
        ).format(sql.SQL(META)),
        (
            source_id,
            library_id,
            filename,
            source_format,
            version,
            len(data),
            count_lines(data),
            hashlib.sha256(data).hexdigest(),
        ),
    ).fetchone()


def start_lifecycle(conn, source_id, library_id, predecessor=None):
    """Open the lifecycle of a new edition as current; returns its revision (1)."""
    return conn.execute(
        "INSERT INTO public.raw_source_lifecycle (source_id, library_id, predecessor_source_id) "
        "VALUES (%s, %s, %s) RETURNING revision",
        (source_id, library_id, predecessor),
    ).fetchone()[0]


PROVISIONS = ("direct", "agent")


def check_digest(data, declared):
    """``sha-256=<hex>`` (or a bare hex digest) must equal the digest of the bytes, or nothing is stored."""
    if not isinstance(declared, str):
        raise Problem("invalid-input")
    value = declared.strip()
    if value[:8].lower() == "sha-256=":
        value = value[8:]
    if not re.fullmatch(r"[0-9a-fA-F]{64}", value) or value.lower() != hashlib.sha256(data).hexdigest():
        raise Problem("invalid-input")
    return value.lower()


# RFC 9562 UUIDv8 layout for new managed source IDs. Four custom bits
# bind the storage form to the committed row, leaving 118 random bits.
# Never use the tag as authority, publisher identity, or a validity date.
_DIRECT, _AGENT, _DECLARED = 0x80, 0x81, 0x82


def _identity(tag):
    value = bytearray(uuid4().bytes)
    value[6] = tag
    return UUID(bytes=bytes(value))


def _form(source_id):
    return UUID(str(source_id)).bytes[6]


def _locked_original(conn, store, library_id, sha256):
    """An anonymous retry may reuse only an original without a publication claim."""
    require_library(conn, library_id, lock=True, active=True)
    cursor = conn.execute(
        editions(
            " AND s.sha256 = %s ORDER BY (COALESCE(l.status, 'current') = 'current') DESC, s.created_at, s.id"
        ),
        (library_id, sha256),
    )
    while (row := cursor.fetchone()) is not None:
        if row[STATUS] != CURRENT:
            raise Problem("inactive-original")
        if _receipt(store, library_id, row[0], sha256) is None:
            return serialize(row)
    return None


def _receipt(store, library_id, source_id, digest):
    # Addressed only by committed UUIDs. No user-supplied filename or path.
    form = _form(source_id)
    if form in (_DIRECT, _AGENT):
        return None
    data = store.read_optional(str(library_id), str(source_id) + ".origin")
    if data is None:
        if form == _DECLARED:
            raise Problem("source-integrity-failure")
        # Pre-tag UUIDv4 sources have no durable declaration marker.
        return None
    try:
        record = json.loads(data)
        if record["source_id"] != str(source_id) or record["sha256"] != digest:
            raise ValueError
        claims = record["claims"]
        if not isinstance(claims, dict) or claims.get("verification") != "unverified":
            raise ValueError
        return claims
    except (ValueError, KeyError, TypeError):
        raise Problem("source-integrity-failure") from None


def provenance(repo, store, library_id, source_id):
    require_store(store)
    with repo.transaction() as conn:
        row = find_source(conn, library_id, source_id)
        if row[STATUS] == REMOVED:
            raise Problem("source-not-found")
        claims = _receipt(store, library_id, source_id, row[6])
        return {
            "source_id": str(source_id),
            "ingested_at": serialize(row)["created_at"],
            "sha256": row[6],
            **(
                claims
                or {
                    "verification": "unknown",
                    "published_at": None,
                    "provision": {_DIRECT: "direct", _AGENT: "agent"}.get(_form(source_id), "unknown"),
                }
            ),
        }


def _match_claim(conn, store, library_id, digest, claims):
    require_library(conn, library_id, lock=True, active=True)
    for row in conn.execute(
        editions(" AND s.sha256 = %s ORDER BY s.created_at, s.id"), (library_id, digest)
    ).fetchall():
        if _receipt(store, library_id, row[0], digest) == claims:
            if row[STATUS] != CURRENT:
                raise Problem("inactive-original")
            return serialize(row)
    return None


def intake(
    repo,
    store,
    library_id,
    filename,
    data,
    *,
    provision="direct",
    save=True,
    declared_digest=None,
    origin=None,
    verified_statements=None,
):
    """One intake for an owner's file and for an external Agent's submission (LL #62).

    ``provision`` is ``direct`` or ``agent``. Saving needs the caller's explicit request
    (``save``); a request that is not a save returns before anything is read or written, so a
    temporary question leaves no trace. With a declared digest the bytes must match it before
    anything is stored. An Agent's retry of bytes the library already holds returns that original
    instead of storing a second copy; the same file name with other bytes stays a separate source.
    The size limit and the stored metadata are those of the ordinary upload.
    """
    from lore_library.locate import save_decision

    if provision not in PROVISIONS:
        raise Problem("invalid-input")
    if not save_decision(requested=save):
        return {"saved": False, "provision": provision, "source": None}
    if declared_digest is not None:
        check_digest(data, declared_digest)
    claims = (
        None
        if origin is None
        else {**origin, "provision": provision, "verified_statements": verified_statements}
    )
    source, reused = _store(
        repo, store, library_id, filename, data, deduplicate=provision == "agent", claims=claims
    )
    return {"saved": True, "provision": provision, "source": source, "reused": reused}


def create(repo, store, library_id, filename, data):
    source, _ = _store(repo, store, library_id, filename, data, deduplicate=False)
    return source


def _store(repo, store, library_id, filename, data, *, deduplicate, claims=None):
    """Publish the file, then commit its metadata under the library's active-state lock.

    The file is durable before the commit. A failure known to precede the commit removes the file this
    request published; when the commit outcome is unknown the file stays, whatever the database did.
    """
    source_format = validate_upload(filename, data)
    require_store(store)
    source_id = _identity(_DECLARED if claims is not None else (_AGENT if deduplicate else _DIRECT))
    digest = hashlib.sha256(data).hexdigest()
    published = receipt_saved = False
    try:
        with repo.transaction(mutation=True) as conn:
            if deduplicate:
                held = (
                    _locked_original(conn, store, library_id, digest)
                    if claims is None
                    else _match_claim(conn, store, library_id, digest, claims)
                )
                if held is not None:
                    return held, True
            require_library(conn, library_id, lock=True, active=True)
            row = insert_edition(conn, source_id, library_id, filename, source_format, 1, data)
            start_lifecycle(conn, source_id, library_id)
            advance_corpus(conn, library_id)
            store.publish(str(library_id), str(source_id), data)
            published = True
            if claims is not None:
                record = {"source_id": str(source_id), "sha256": digest, "claims": claims}
                store.publish(str(library_id), str(source_id) + ".origin", json.dumps(record).encode())
                receipt_saved = True
    except BaseException as exc:
        uncertain = isinstance(exc, Problem) and exc.kind == "commit-outcome-unknown"
        if receipt_saved and not uncertain:
            store.discard(str(library_id), str(source_id) + ".origin")
        if published and not uncertain:
            store.discard(str(library_id), str(source_id))
        raise
    return serialize(row), False


def replace(repo, store, library_id, source_id, filename, data, if_match):
    """Publish the next edition of a current source and supersede its predecessor in one transaction.

    Returns (edition metadata, lifecycle ETag). Only one replacement of an edition can commit:
    the loser sees the superseded state. File and fault semantics are those of ``create``.
    """
    source_format = validate_upload(filename, data)
    require_store(store)
    new_id = _identity(_DIRECT)
    published = False
    try:
        with repo.transaction(mutation=True) as conn:
            require_library(conn, library_id, lock=True, active=True)
            row = find_source(conn, library_id, source_id)
            _admit_lifecycle_change(conn, library_id, source_id, if_match)
            new_row = insert_edition(conn, new_id, library_id, filename, source_format, row[4] + 1, data)
            revision = start_lifecycle(conn, new_id, library_id, predecessor=source_id)
            _transition(conn, library_id, source_id, SUPERSEDED)
            advance_corpus(conn, library_id)
            store.publish(str(library_id), str(new_id), data)
            published = True
    except BaseException as exc:
        uncertain = isinstance(exc, Problem) and exc.kind == "commit-outcome-unknown"
        if published and not uncertain:
            store.discard(str(library_id), str(new_id))
        raise
    return serialize(new_row), f'"{revision}"'


def remove(repo, library_id, source_id, if_match):
    """Logically remove a current source: its lifecycle, not its bytes, changes. Returns its state."""
    with repo.transaction(mutation=True) as conn:
        require_library(conn, library_id, lock=True, active=True)
        row = find_source(conn, library_id, source_id)
        _admit_lifecycle_change(conn, library_id, source_id, if_match)
        _transition(conn, library_id, source_id, REMOVED)
        advance_corpus(conn, library_id)
        return lifecycle(conn, library_id, source_id) | {"source": serialize(row)}


def get_lifecycle(repo, library_id, source_id):
    with repo.transaction() as conn:
        row = find_source(conn, library_id, source_id)
        return lifecycle(conn, library_id, source_id) | {"source": serialize(row)}


def lifecycle(conn, library_id, source_id):
    """The public lifecycle of one source; an edition without a row is current at revision 1."""
    status, revision, predecessor = conn.execute(
        "SELECT status, revision, predecessor_source_id FROM public.raw_source_lifecycle "
        "WHERE source_id = %s AND library_id = %s",
        (source_id, library_id),
    ).fetchone() or (CURRENT, 1, None)
    return {
        "status": status,
        "revision": revision,
        "predecessor_source_id": str(predecessor) if predecessor is not None else None,
    }


def _admit_lifecycle_change(conn, library_id, source_id, if_match):
    """A lifecycle change needs the ETag of a current edition; a superseded or removed one is stale."""
    state = lifecycle(conn, library_id, source_id)
    validate_source_precondition(if_match, state["revision"])
    if state["status"] != CURRENT:
        raise Problem("stale-revision")


def _transition(conn, library_id, source_id, status):
    """Move an edition to ``status`` and advance its lifecycle revision (row created if absent)."""
    conn.execute(
        "INSERT INTO public.raw_source_lifecycle (source_id, library_id, status, revision) "
        "VALUES (%s, %s, %s, 2) ON CONFLICT (source_id, library_id) DO UPDATE "
        "SET status = EXCLUDED.status, revision = public.raw_source_lifecycle.revision + 1",
        (source_id, library_id, status),
    )


def list_sources(repo, library_id, limit, offset):
    """The current editions of the library; superseded and removed ones are retained, not listed."""
    with repo.transaction() as conn:
        require_library(conn, library_id)
        rows = conn.execute(
            editions(
                " AND COALESCE(l.status, 'current') = 'current' "
                "ORDER BY s.created_at, s.id LIMIT %s OFFSET %s"
            ),
            (library_id, limit + 1, offset),
        ).fetchall()
        return {
            "items": [serialize(row) for row in rows[:limit]],
            "next_offset": offset + limit if len(rows) > limit else None,
        }


def find_source(conn, library_id, source_id):
    row = conn.execute(editions(" AND s.id = %s"), (library_id, source_id)).fetchone()
    if row is None:
        # An unknown library and a source of another library are indistinguishable.
        require_library(conn, library_id)
        raise Problem("source-not-found")
    return row


def get_source(repo, library_id, source_id):
    with repo.transaction() as conn:
        return serialize(find_source(conn, library_id, source_id)[:8])


def stored_bytes(store, library_id, source_id, byte_size, sha256):
    """Exact stored bytes, checked against the committed size and digest first."""
    require_store(store)
    data = store.read(str(library_id), str(source_id))
    if len(data) != byte_size or hashlib.sha256(data).hexdigest() != sha256:
        raise Problem("source-integrity-failure")  # no corrupt bytes leave the service
    return data


def load_source(repo, store, library_id, source_id):
    """Return (metadata, exact bytes) of a retained edition; a removed source is not served."""
    with repo.transaction() as conn:
        row = find_source(conn, library_id, source_id)
    if row[STATUS] == REMOVED:
        raise Problem("source-not-found")
    return serialize(row), stored_bytes(store, library_id, source_id, row[5], row[6])


def catalog(conn, library_id):
    """Lightweight catalog of the library's retained originals, for citation lookup and planning."""
    rows = conn.execute(
        "SELECT s.id, s.filename, s.line_count, s.sha256, s.version, s.byte_size "
        "FROM public.raw_source s "
        "LEFT JOIN public.raw_source_lifecycle l ON (l.source_id, l.library_id) = (s.id, s.library_id) "
        "WHERE s.library_id = %s AND COALESCE(l.status, 'current') <> %s ORDER BY s.created_at, s.id",
        (library_id, REMOVED),
    ).fetchall()
    return [
        {
            "source_id": str(r[0]),
            "filename": r[1],
            "line_count": r[2],
            "content_sha256": r[3],
            "version": r[4],
            "byte_size": r[5],
        }
        for r in rows
    ]


def library_sources(repo, library_id):
    """The catalog as seen by a model run; removed originals are not inputs."""
    with repo.transaction() as conn:
        require_library(conn, library_id)
        return catalog(conn, library_id)
