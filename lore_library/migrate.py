"""Apply ordered SQL migrations using a separately authorized connection."""

import os
import sys
from hashlib import sha256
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


def migration_plan(migrations_dir=None):
    # Hash and execute the same bytes, without newline normalization.
    plan = []
    for path in migration_files(migrations_dir):
        content = path.read_bytes()
        plan.append((path.stem, sha256(content).hexdigest(), content.decode("utf-8")))
    return plan


def expected_history(migrations_dir=None):
    return [(version, checksum) for version, checksum, _ in migration_plan(migrations_dir)]


def validate_history(conn, expected, *, complete=False):
    try:
        current = conn.execute(
            "SELECT version, checksum FROM public.schema_migration ORDER BY version"
        ).fetchall()
    except psycopg.errors.UndefinedColumn:
        raise ValueError("Migration history lacks checksums; verified ledger transition required") from None
    prefix = expected[: len(current)]
    if [version for version, _ in current] != [version for version, _ in prefix]:
        raise ValueError("Incompatible migration history")
    if current != prefix:
        raise ValueError("Migration checksum mismatch")
    if complete and current != expected:
        raise ValueError("Incompatible schema version")
    return current


def applied(conninfo, migrations_dir=None):
    with connect_database(conninfo) as conn:
        return [version for version, _ in validate_history(conn, expected_history(migrations_dir))]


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
    plan = migration_plan(migrations_dir)
    expected = [(version, checksum) for version, checksum, _ in plan]
    completed = []
    with connect_database(conninfo) as conn:
        with conn.transaction():
            conn.execute(
                "CREATE TABLE IF NOT EXISTS public.schema_migration ("
                "version text PRIMARY KEY, "
                "checksum text NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}
    return completed


def main():
    conninfo = os.environ.get("LORE_LIBRARY_MIGRATION_URL")
    if not conninfo:
        print("Migration connection is required", file=sys.stderr)
        return 1
    try:
        completed = apply(conninfo)
    except (psycopg.Error, ValueError, OSError):
        print("Migration failed: database, migration history or content validation", file=sys.stderr)
        return 1
    print(f"Applied {len(completed)} migration(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
), "
                "applied_at timestamptz NOT NULL DEFAULT now())"
            )
            conn.execute("LOCK TABLE public.schema_migration IN EXCLUSIVE MODE")
            validate_history(conn, expected)
            protect_history(conn)
        for version, checksum, content in plan:
            with conn.transaction():
                conn.execute("LOCK TABLE public.schema_migration IN EXCLUSIVE MODE")
                current = validate_history(conn, expected)
                if (version, checksum) in current:
                    continue
                conn.execute(content, prepare=False)
                conn.execute(
                    "INSERT INTO public.schema_migration (version, checksum) VALUES (%s, %s)",
                    (version, checksum),
                )
            completed.append(version)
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
