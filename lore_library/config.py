"""Local service configuration and bounded PostgreSQL connections."""

import os
from dataclasses import dataclass

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from lore_library.source_store import SourceStore

CONNECTION_TIMEOUT = 5
STATEMENT_TIMEOUT = 5000


@dataclass(frozen=True)
class Settings:
    database_url: str
    host: str
    port: int
    source_root: SourceStore | None

    @classmethod
    def from_env(cls):
        url = os.environ.get("LORE_LIBRARY_DATABASE_URL", "")
        parameters = conninfo_to_dict(url)
        if not url or not all(parameters.get(key) for key in ("dbname", "user", "host")):
            raise ValueError("Database configuration is incomplete")
        host = os.environ.get("LORE_LIBRARY_HOST", "127.0.0.1")
        if host not in ("127.0.0.1", "::1"):
            raise ValueError("Local service requires a loopback host")
        port = int(os.environ.get("LORE_LIBRARY_PORT", "8000"))
        if not 1 <= port <= 65535:
            raise ValueError("Invalid service port")
        return cls(url, host, port, SourceStore.configured(os.environ.get("LORE_LIBRARY_SOURCE_ROOT")))


def connect_database(conninfo):
    """Use bounded waits and deterministic schema/time-zone settings."""
    return psycopg.connect(
        make_conninfo(
            conninfo,
            connect_timeout=CONNECTION_TIMEOUT,
            options=f"-c statement_timeout={STATEMENT_TIMEOUT} -c lock_timeout={STATEMENT_TIMEOUT}"
            " -c timezone=UTC -c search_path=public",
        )
    )
