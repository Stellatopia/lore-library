"""Apply the knowledge-network SQL migrations with their own ledger and authority.

The network schema is isolated from the phase-1 schema: its files live in ``network_migrations/``,
its ledger is ``public.network_schema_migration``, and ``LORE_LIBRARY_NETWORK_MIGRATION_URL`` names
the migration authority. Running it does not change the phase-1 migrations, their ledger or the
phase-1 startup check.
"""

import os
import sys
from pathlib import Path

import psycopg

from lore_library.config import connect_database
from lore_library.migrate import migration_plan as _plan
from lore_library.migrate import protect

MIGRATIONS = Path(__file__).with_name("network_migrations")
LEDGER = "public.network_schema_migration"


def migration_plan(migrations_dir=None):
    directory = Path(migrations_dir) if migrations_dir is not None else MIGRATIONS
    return _plan(directory)


def expected_history(migrations_dir=None):
    return [(version, checksum) for version, checksum, _ in migration_plan(migrations_dir)]


def validate_history(conn, expected, *, complete=False):
    try:
        current = conn.execute(f"SELECT version, checksum FROM {LEDGER} ORDER BY version").fetchall()
    except psycopg.errors.UndefinedTable:
        return []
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


def apply(conninfo, migrations_dir=None):
    plan = migration_plan(migrations_dir)
    expected = [(version, checksum) for version, checksum, _ in plan]
    completed = []
    with connect_database(conninfo) as conn:
        with conn.transaction():
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {LEDGER} ("
                "version text PRIMARY KEY, "
                "checksum text NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'), "
                "applied_at timestamptz NOT NULL DEFAULT now())"
            )
            conn.execute(f"LOCK TABLE {LEDGER} IN EXCLUSIVE MODE")
            validate_history(conn, expected)
            protect(conn, "network_schema_migration", ("INSERT", "UPDATE", "DELETE", "TRUNCATE"))
        for version, checksum, content in plan:
            with conn.transaction():
                conn.execute(f"LOCK TABLE {LEDGER} IN EXCLUSIVE MODE")
                current = validate_history(conn, expected)
                if (version, checksum) in current:
                    continue
                conn.execute(content, prepare=False)
                conn.execute(
                    f"INSERT INTO {LEDGER} (version, checksum) VALUES (%s, %s)",
                    (version, checksum),
                )
            completed.append(version)
    return completed


def main():
    conninfo = os.environ.get("LORE_LIBRARY_NETWORK_MIGRATION_URL")
    if not conninfo:
        print("Network migration connection is required", file=sys.stderr)
        return 1
    try:
        completed = apply(conninfo)
    except (psycopg.Error, ValueError, OSError):
        print("Network migration failed: database, migration history or content validation", file=sys.stderr)
        return 1
    print(f"Applied {len(completed)} network migration(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
