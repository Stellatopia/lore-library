"""Library persistence and transactional behavior."""

from contextlib import contextmanager, suppress
from datetime import UTC
from uuid import uuid4

import psycopg

from lore_library.migrate import expected_versions, versions
from lore_library.problems import Problem

COLUMNS = "id, name, description, status, revision, created_at, updated_at"
EXPECTED_COLUMNS = {
    "id": "uuid",
    "name": "text",
    "description": "text",
    "status": "text",
    "revision": "bigint",
    "created_at": "timestamp with time zone",
    "updated_at": "timestamp with time zone",
}
UNAVAILABLE = (
    psycopg.OperationalError,
    psycopg.InterfaceError,
    psycopg.errors.QueryCanceled,
    psycopg.errors.LockNotAvailable,
)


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

    @contextmanager
    def transaction(self, *, mutation=False):
        conn = None
        try:
            conn = self.connect()
            yield conn
            if mutation:
                try:
                    conn.commit()
                except (psycopg.OperationalError, psycopg.InterfaceError):
                    raise Problem("commit-outcome-unknown") from None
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
            if versions(conn) != expected_versions():
                raise ValueError("Incompatible schema version")
            columns = dict(conn.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'library'"
            ).fetchall())
            if columns != EXPECTED_COLUMNS:
                raise ValueError("Incompatible library schema")
            # Verify that the expected runtime privileges are actually available.
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                if not conn.execute(
                    "SELECT has_table_privilege('public.library', %s)", (privilege,)
                ).fetchone()[0]:
                    raise ValueError("Missing runtime table privilege")

    def create(self, values):
        with self.transaction(mutation=True) as conn:
            row = conn.execute(
                f"INSERT INTO public.library (id, name, description) VALUES (%s, %s, %s) "
                f"RETURNING {COLUMNS}",
                (uuid4(), values["name"], values.get("description")),
            ).fetchone()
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
