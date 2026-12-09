"""Run the local service using its runtime login."""

import sys

import psycopg
import uvicorn

from lore_library.app import create_app
from lore_library.config import Settings, connect_database
from lore_library.problems import Problem
from lore_library.repository import Repository


def main():
    try:
        settings = Settings.from_env()
        Repository(lambda: connect_database(settings.database_url)).check_ready()
        app = create_app()
    except (Problem, psycopg.Error, ValueError, OSError):
        print(
            "Service startup refused: invalid configuration or unavailable schema/database",
            file=sys.stderr,
        )
        return 1
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        access_log=False,
        timeout_graceful_shutdown=30,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
