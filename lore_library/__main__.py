"""Run the local service using its runtime login.

Under ``postgres`` the schema is checked before the service starts. Under ``files`` there is no
database to reach; the library root is checked and locked when the service starts, and a refusal
is printed from there.
"""

import sys

import psycopg
import uvicorn

from lore_library.app import create_app
from lore_library.config import POSTGRES, Settings, configured_storage, connect_database
from lore_library.files_api import REFUSED
from lore_library.problems import Problem
from lore_library.repository import Repository

POSTGRES_REFUSAL = "invalid configuration or unavailable schema/database"


def main():
    storage = None  # read in the try: a refusal before it was read is not about the database
    try:
        storage = configured_storage()
        settings = Settings.from_env()
        if storage == POSTGRES:
            Repository(lambda: connect_database(settings.database_url)).check_ready()
        app = create_app()
    except (Problem, psycopg.Error, ValueError, OSError) as error:
        # Under ``postgres`` the reason is not printed: it could name the database. Otherwise what
        # is raised names the configuration, or the library root, and nothing else.
        reason = POSTGRES_REFUSAL if storage == POSTGRES else str(error)
        print(REFUSED + reason, file=sys.stderr)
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
