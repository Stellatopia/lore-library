"""Local service configuration and bounded PostgreSQL connections.

The service keeps its libraries in one of two storages, named by ``LORE_LIBRARY_STORAGE``:
``postgres`` (the default, until ``files`` is accepted) or ``files``, one Git repository per
library below ``LORE_LIBRARY_ROOT``. Under ``files`` no database is configured or reached.
"""

import os
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from lore_library.source_store import SourceStore

CONNECTION_TIMEOUT = 5
STATEMENT_TIMEOUT = 5000
POSTGRES = "postgres"
FILES = "files"
STORAGES = (POSTGRES, FILES)


def configured_storage(given=None):
    """The storage the service runs on: ``given`` when the caller names one, else what
    ``LORE_LIBRARY_STORAGE`` says, else ``postgres``."""
    value = given if given is not None else os.environ.get("LORE_LIBRARY_STORAGE", POSTGRES)
    if value not in STORAGES:
        raise ValueError(f"LORE_LIBRARY_STORAGE is one of {', '.join(STORAGES)}")
    return value


def _given_path(variable, value):
    """The absolute path named by the variable ``variable``, or given as ``value`` by a test. It is
    taken as written: ``~`` is not expanded and no link is resolved."""
    text = os.environ.get(variable, "") if value is None else str(value)
    if not text:
        raise ValueError(f"{variable} is required when the storage is {FILES}")
    if not Path(text).is_absolute():
        raise ValueError(f"{variable} must be an absolute path")
    return Path(text)


@dataclass(frozen=True)
class Settings:
    storage: str
    database_url: str  # empty under ``files``: no database is used, whatever the variable says
    host: str
    port: int
    source_root: SourceStore | None
    root: Path | None  # the library root, under ``files``
    runtime_dir: Path | None  # under ``files``: the lock of the library root is kept below it

    @classmethod
    def from_env(cls, **given):
        """The settings of the environment. ``storage``, ``root`` and ``runtime_dir`` in ``given``
        replace what the variables say: the service is started by the environment alone, a test
        passes a storage and temporary directories instead of changing the environment."""
        storage = configured_storage(given.get("storage"))
        if storage == POSTGRES:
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
        if storage == FILES:
            root = _given_path("LORE_LIBRARY_ROOT", given.get("root"))
            runtime_dir = _given_path("LORE_LIBRARY_RUNTIME_DIR", given.get("runtime_dir"))
            return cls(storage, "", host, port, None, root, runtime_dir.resolve())
        return cls(
            storage,
            url,
            host,
            port,
            SourceStore.configured(os.environ.get("LORE_LIBRARY_SOURCE_ROOT")),
            None,
            None,
        )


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
