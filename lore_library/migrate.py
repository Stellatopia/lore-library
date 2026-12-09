"""Apply ordered SQL migrations using a separately authorized connection."""

import os
import sys
from pathlib import Path

import psycopg
from psycopg import sql

from lore_library.config import connect_database

MIGRATIONS = Path(__file__).with_name("migrations")


def migration_files(migrations_dir=None):
    directory = Path(migrations_dir) if migrations_dir is not None else MIGRATIONS
    paths = sorted(directory.glob("*.sql"))
    if not paths:
        raise ValueError("No migrations found")
    return paths


def versions(conn):
    return [
        row[0]
        for row in conn.execute("SELECT version FROM public.schema_migration ORDER BY version")
    ]


def expected_versions(migrations_dir=None):
    return [path.stem for path in migration_files(migrations_dir)]


def applied(conninfo, migrations_dir=None):
    with connect_database(conninfo) as conn:
        return versions(conn)


def protect_history(conn):
    """Keep migration history read-only for runtime roles receiving F51 default grants."""
    conn.execute("REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.schema_migration FROM PUBLIC")
    roles = conn.execute(
        "SELECT DISTINCT r.rolname FROM pg_class c "
        "CROSS JOIN LATERAL aclexplode(c.relacl) a "
        "JOIN pg_roles r ON r.oid = a.grantee "
        "WHERE c.oid = 'public.schema_migration'::regclass AND a.grantee <> c.relowner "
        "AND a.privilege_type IN ('INSERT', 'UPDATE', 'DELETE', 'TRUNCATE')"
    ).fetchall()
    for (role,) in roles:
        conn.execute(
            sql.SQL("REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.schema_migration FROM {}").format(
                sql.Identifier(role)
            )
        )


def apply(conninfo, migrations_dir=None):
    paths = migration_files(migrations_dir)
    expected = [path.stem for path in paths]
    completed = []
    with connect_database(conninfo) as conn:
        with conn.transaction():
            conn.execute(
                "CREATE TABLE IF NOT EXISTS public.schema_migration ("
                "version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
            )
            protect_history(conn)
        for path in paths:
            with conn.transaction():
                conn.execute("LOCK TABLE public.schema_migration IN EXCLUSIVE MODE")
                current = versions(conn)
                if current != expected[: len(current)]:
                    raise ValueError("Incompatible migration history")
                if path.stem in current:
                    continue
                conn.execute(path.read_text(encoding="utf-8"), prepare=False)
                conn.execute(
                    "INSERT INTO public.schema_migration (version) VALUES (%s)", (path.stem,)
                )
            completed.append(path.stem)
    return completed


def main():
    conninfo = os.environ.get("LORE_LIBRARY_MIGRATION_URL")
    if not conninfo:
        print("Migration connection is required", file=sys.stderr)
        return 1
    try:
        completed = apply(conninfo)
    except (psycopg.Error, ValueError, OSError):
        print("Migration failed", file=sys.stderr)
        return 1
    print(f"Applied {len(completed)} migration(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
