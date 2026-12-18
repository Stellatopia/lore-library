"""Raw source ingestion (LL-F18): original bytes in managed local storage, metadata in PostgreSQL.

A source is immutable version 1 of one uploaded text file (Markdown, CSV or JSONL read as UTF-8
text). Its UUID is the stable identity; the filename is display metadata only.
"""

import hashlib
import re
import unicodedata
from datetime import UTC
from uuid import uuid4

from psycopg import sql

from lore_library.problems import Problem

MAX_BYTES = 1_048_576
FORMATS = {".md": "md", ".csv": "csv", ".jsonl": "jsonl"}
META = "id, library_id, filename, format, version, byte_size, sha256, created_at"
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


def _locked_original(conn, library_id, sha256):
    """Lock before the lookup so the next writer sees the previous commit at READ COMMITTED."""
    require_library(conn, library_id, lock=True, active=True)
    row = conn.execute(
        sql.SQL(
            "SELECT {} FROM public.raw_source WHERE library_id = %s AND sha256 = %s "
            "ORDER BY created_at, id LIMIT 1"
        ).format(sql.SQL(META)),
        (library_id, sha256),
    ).fetchone()
    return serialize(row) if row else None


def intake(repo, store, library_id, filename, data, *, provision="direct", save=True, declared_digest=None):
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
    source, reused = _store(repo, store, library_id, filename, data, deduplicate=provision == "agent")
    return {"saved": True, "provision": provision, "source": source, "reused": reused}


def create(repo, store, library_id, filename, data):
    source, _ = _store(repo, store, library_id, filename, data, deduplicate=False)
    return source


def _store(repo, store, library_id, filename, data, *, deduplicate):
    """Publish the file, then commit its metadata under the library's active-state lock.

    The file is durable before the commit. A failure known to precede the commit removes the file this
    request published; when the commit outcome is unknown the file stays, whatever the database did.
    """
    source_format = validate_upload(filename, data)
    require_store(store)
    source_id = uuid4()
    digest = hashlib.sha256(data).hexdigest()
    published = False
    try:
        with repo.transaction(mutation=True) as conn:
            if deduplicate:
                held = _locked_original(conn, library_id, digest)
                if held is not None:
                    return held, True
            require_library(conn, library_id, lock=True, active=True)
            row = conn.execute(
                sql.SQL(
                    "INSERT INTO public.raw_source (id, library_id, filename, format, byte_size, line_count, "
                    "sha256) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING {}"
                ).format(sql.SQL(META)),
                (
                    source_id,
                    library_id,
                    filename,
                    source_format,
                    len(data),
                    count_lines(data),
                    digest,
                ),
            ).fetchone()
            store.publish(str(library_id), str(source_id), data)
            published = True
    except BaseException as exc:
        uncertain = isinstance(exc, Problem) and exc.kind == "commit-outcome-unknown"
        if published and not uncertain:
            store.discard(str(library_id), str(source_id))
        raise
    return serialize(row), False


def list_sources(repo, library_id, limit, offset):
    with repo.transaction() as conn:
        require_library(conn, library_id)
        rows = conn.execute(
            sql.SQL(
                "SELECT {} FROM public.raw_source WHERE library_id = %s "
                "ORDER BY created_at, id LIMIT %s OFFSET %s"
            ).format(sql.SQL(META)),
            (library_id, limit + 1, offset),
        ).fetchall()
        return {
            "items": [serialize(row) for row in rows[:limit]],
            "next_offset": offset + limit if len(rows) > limit else None,
        }


def find_source(conn, library_id, source_id):
    row = conn.execute(
        sql.SQL("SELECT {} FROM public.raw_source WHERE library_id = %s AND id = %s").format(
            sql.SQL(META + ", line_count")
        ),
        (library_id, source_id),
    ).fetchone()
    if row is None:
        # An unknown library and a source of another library are indistinguishable.
        require_library(conn, library_id)
        raise Problem("source-not-found")
    return row


def get_source(repo, library_id, source_id):
    with repo.transaction() as conn:
        return serialize(find_source(conn, library_id, source_id)[:8])


def load_source(repo, store, library_id, source_id):
    """Return (metadata, exact bytes); bytes are checked against the committed size and digest first."""
    with repo.transaction() as conn:
        row = find_source(conn, library_id, source_id)
    require_store(store)
    data = store.read(str(library_id), str(source_id))
    if len(data) != row[5] or hashlib.sha256(data).hexdigest() != row[6]:
        raise Problem("source-integrity-failure")  # no corrupt bytes leave the service
    return serialize(row), data


def library_sources(repo, library_id):
    """Lightweight catalog used by citation lookup: id, filename, line count, digest."""
    with repo.transaction() as conn:
        require_library(conn, library_id)
        rows = conn.execute(
            "SELECT id, filename, line_count, sha256 FROM public.raw_source "
            "WHERE library_id = %s ORDER BY created_at, id",
            (library_id,),
        ).fetchall()
    return [
        {
            "source_id": str(r[0]),
            "filename": r[1],
            "line_count": r[2],
            "content_sha256": r[3],
        }
        for r in rows
    ]
