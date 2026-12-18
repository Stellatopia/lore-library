"""Library persistence and transactional behavior."""

import threading
from contextlib import contextmanager, suppress
from datetime import UTC
from uuid import uuid4

import psycopg

from lore_library.migrate import expected_history, validate_history
from lore_library.problems import Problem

MAX_CONNECTIONS = 4  # below the environment's runtime login limit
ADMISSION_TIMEOUT = 5  # seconds
COLUMNS = "id, name, description, status, revision, created_at, updated_at"
EXPECTED_COLUMNS = {
    "id": ("uuid", "NO"),
    "name": ("text", "NO"),
    "description": ("text", "YES"),
    "status": ("text", "NO"),
    "revision": ("bigint", "NO"),
    "created_at": ("timestamp with time zone", "NO"),
    "updated_at": ("timestamp with time zone", "NO"),
}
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
WIKI_COLUMNS = {
    "library_id": ("uuid", "NO"),
    "filename": ("text", "NO"),
    "title": ("text", "NO"),
    "content": ("text", "NO"),
    "sha256": ("text", "NO"),
    "citations": ("integer", "NO"),
    "unverified": ("integer", "NO"),
    "created_at": ("timestamp with time zone", "NO"),
}
LIFECYCLE_COLUMNS = {
    "source_id": ("uuid", "NO"),
    "library_id": ("uuid", "NO"),
    "status": ("text", "NO"),
    "revision": ("integer", "NO"),
    "predecessor_source_id": ("uuid", "YES"),
}
STATE_COLUMNS = {
    "library_id": ("uuid", "NO"),
    "knowledge_revision": ("bigint", "NO"),
    "corpus_revision": ("bigint", "NO"),
    "generation_corpus_revision": ("bigint", "YES"),
}
STATE = "knowledge_revision, corpus_revision, generation_corpus_revision"
UNAVAILABLE = (
    psycopg.OperationalError,
    psycopg.InterfaceError,
    psycopg.errors.QueryCanceled,
    psycopg.errors.LockNotAvailable,
)


def knowledge_state(conn, library_id, *, tracked=False):
    """(knowledge_revision, corpus_revision, generation_corpus_revision) of one library.

    A library inserted outside the service has no state row and is at the initial 0/0/None;
    ``tracked`` creates that row first, so a change set under the library's row lock can advance it.
    """
    if tracked:
        conn.execute(
            "INSERT INTO public.library_knowledge_state (library_id) VALUES (%s) ON CONFLICT DO NOTHING",
            (library_id,),
        )
    row = conn.execute(
        f"SELECT {STATE} FROM public.library_knowledge_state WHERE library_id = %s", (library_id,)
    ).fetchone()
    return row or (0, 0, None)


def advance_corpus(conn, library_id):
    """Count one corpus change (an upload, a replacement or a removal); returns the new revision."""
    knowledge_state(conn, library_id, tracked=True)
    return conn.execute(
        "UPDATE public.library_knowledge_state SET corpus_revision = corpus_revision + 1 "
        "WHERE library_id = %s RETURNING corpus_revision",
        (library_id,),
    ).fetchone()[0]


def serialize(row):
    return {
        "id": str(row[0]),
        "name": row[1],
        "description": row[2],
        "status": row[3],
        "revision": row[4],
        "created_at": row[5].astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "updated_at": row[6].astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z"),
    }


class Repository:
    def __init__(self, connect):
        self.connect = connect
        self._connections = threading.BoundedSemaphore(MAX_CONNECTIONS)

    @contextmanager
    def transaction(self, *, mutation=False):
        if not self._connections.acquire(timeout=ADMISSION_TIMEOUT):
            raise Problem("persistence-unavailable")
        try:
            with self._transact(mutation) as conn:
                yield conn
        finally:
            self._connections.release()

    @contextmanager
    def _transact(self, mutation):
        conn = None
        try:
            conn = self.connect()
            yield conn
            if mutation:
                try:
                    conn.commit()
                except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
                    state = exc.sqlstate
                    if state is None or state.startswith("08") or state in ("57P01", "57P02"):
                        raise Problem("commit-outcome-unknown") from None
                    raise
            else:
                conn.rollback()
        except Problem:
            raise
        except UNAVAILABLE:
            raise Problem("persistence-unavailable") from None
        except psycopg.Error:
            raise Problem("internal-error") from None
        finally:
            if conn is not None:
                with suppress(psycopg.Error):
                    conn.close()

    def check_ready(self):
        with self.transaction() as conn:
            privileges = conn.execute(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
                "FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
            if privileges != (False, False, False, False, False):
                raise ValueError("Runtime login is privileged")
            ddl = conn.execute(
                "SELECT has_database_privilege(current_database(), 'CREATE'), "
                "has_schema_privilege('public', 'CREATE')"
            ).fetchone()
            if ddl != (False, False):
                raise ValueError("Runtime login has DDL authority")
            validate_history(conn, expected_history(), complete=True)
            for table, expected in (
                ("library", EXPECTED_COLUMNS),
                ("raw_source", SOURCE_COLUMNS),
                ("wiki_article", WIKI_COLUMNS),
                ("raw_source_lifecycle", LIFECYCLE_COLUMNS),
                ("library_knowledge_state", STATE_COLUMNS),
            ):
                columns = dict(
                    conn.execute(
                        "SELECT column_name, data_type || '/' || is_nullable FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = %s",
                        (table,),
                    ).fetchall()
                )
                if columns != {
                    name: f"{data_type}/{nullable}" for name, (data_type, nullable) in expected.items()
                }:
                    raise ValueError(f"Incompatible {table} schema")
                if not conn.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_constraint "
                    "WHERE conrelid = %s::regclass AND contype = 'p')",
                    (f"public.{table}",),
                ).fetchone()[0]:
                    raise ValueError(f"Incompatible {table} identity constraint")
            if not conn.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_constraint "
                "WHERE conrelid = 'public.library'::regclass AND contype = 'p' "
                "AND pg_get_constraintdef(oid) = 'PRIMARY KEY (id)')"
            ).fetchone()[0]:
                raise ValueError("Incompatible library identity constraint")
            if conn.execute(
                "SELECT has_table_privilege('public.schema_migration', 'INSERT, UPDATE, DELETE, TRUNCATE')"
            ).fetchone()[0]:
                raise ValueError("Runtime login may modify migration history")
            # Verify that the available privileges are exactly the expected ones: originals cannot be
            # mutated and lifecycle state is never deleted; the other tables keep their accepted row
            # privileges.
            for table, required, exact in (
                ("library", {"SELECT", "INSERT", "UPDATE", "DELETE"}, False),
                ("raw_source", {"SELECT", "INSERT"}, True),
                ("wiki_article", {"SELECT", "INSERT", "UPDATE", "DELETE"}, False),
                ("raw_source_lifecycle", {"SELECT", "INSERT", "UPDATE"}, True),
                ("library_knowledge_state", {"SELECT", "INSERT", "UPDATE"}, True),
            ):
                held = {
                    privilege
                    for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
                    if conn.execute(
                        "SELECT has_table_privilege(%s, %s)", (f"public.{table}", privilege)
                    ).fetchone()[0]
                }
                if not required <= held or (exact and held - required):
                    raise ValueError("Unexpected runtime table privilege")

    def create(self, values):
        with self.transaction(mutation=True) as conn:
            row = conn.execute(
                f"INSERT INTO public.library (id, name, description) VALUES (%s, %s, %s) RETURNING {COLUMNS}",
                (uuid4(), values["name"], values.get("description")),
            ).fetchone()
            conn.execute("INSERT INTO public.library_knowledge_state (library_id) VALUES (%s)", (row[0],))
            return serialize(row)

    def get(self, library_id):
        with self.transaction() as conn:
            row = self._find(conn, library_id)
            return serialize(row)

    @staticmethod
    def _find(conn, library_id, *, lock=False):
        suffix = " FOR UPDATE" if lock else ""
        row = conn.execute(
            f"SELECT {COLUMNS} FROM public.library WHERE id = %s{suffix}", (library_id,)
        ).fetchone()
        if row is None:
            raise Problem("library-not-found")
        return row

    def list(self, status, limit, offset):
        with self.transaction() as conn:
            rows = conn.execute(
                f"SELECT {COLUMNS} FROM public.library WHERE (%s = 'all' OR status = %s) "
                "ORDER BY created_at, id LIMIT %s OFFSET %s",
                (status, status, limit + 1, offset),
            ).fetchall()
            return {
                "items": [serialize(row) for row in rows[:limit]],
                "next_offset": offset + limit if len(rows) > limit else None,
            }

    def change(self, library_id, etag, *, values=None, target=None):
        with self.transaction(mutation=True) as conn:
            row = self._find(conn, library_id, lock=True)
            if etag != f'"{row[4]}"':
                raise Problem("stale-revision")
            name, description, status = row[1:4]
            if values is not None:
                if status == "archived":
                    raise Problem("library-archived")
                name = values.get("name", name)
                description = values.get("description", description)
            else:
                status = target
            if (name, description, status) != row[1:4]:
                row = conn.execute(
                    "UPDATE public.library SET name = %s, description = %s, status = %s, "
                    "revision = revision + 1, updated_at = greatest(updated_at, clock_timestamp()) "
                    f"WHERE id = %s RETURNING {COLUMNS}",
                    (name, description, status, library_id),
                ).fetchone()
            return serialize(row)
