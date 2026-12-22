"""The routes of the ``files`` storage and the checks the service makes before it starts (LL-L2d-1a).

Under ``files`` a library is a directory and a Git repository of its own below one library root,
and nothing is kept in a database. This module is the entry of the routes of that storage: each
capability has a router, hung here by one line. No route opens a library by itself; each one that
addresses a library declares ``library: DiskLibrary = Depends(opened_library)`` and takes the root
from ``request.app.state.hub``.

The service starts only when the root can be used; otherwise it refuses to start, says why on
standard error (``Service startup refused: <reason>``) and exits with a non-zero status. These are
faults of the configuration and of the environment, which would not heal while the process runs, so
they are not answered with 503.
"""

import fcntl
import hashlib
import os
import sys
import threading
from contextlib import contextmanager

from fastapi import Request

from lore_library import contracts
from lore_library.config import FILES, Settings
from lore_library.library_disk import DiskLibrary
from lore_library.library_git import LibraryError
from lore_library.library_hub import LibraryHub
from lore_library.problems import Problem

LIBRARY_CONTRACT = "library-and-sources.openapi.json"
REFUSED = "Service startup refused: "


class StartupRefused(Exception):
    """The service does not start. The message is the reason, one fixed sentence per cause."""


def refuse(reason):
    """Print the refusal on standard error and raise it. The line is printed here because the server
    only reports that the application failed to start."""
    print(REFUSED + reason, file=sys.stderr, flush=True)
    raise StartupRefused(reason)


# -- startup: the library root, its lock -----------------------------------------------------


def opened_root(path):
    """The library root at ``path``, open: it is there, outside every repository, reached through no
    symbolic link, and empty or laid out as a library root. The check is the opening."""
    try:
        return LibraryHub.open(path)
    except LibraryError as error:
        refuse(str(error))


def lock_path(runtime_dir, root):
    """``<runtime directory>/locks/<sha256 of the absolute path of the root>.lock``: the file one
    service process of a library root holds. It is kept below the runtime directory, not in the
    root, where another tool could move it."""
    return runtime_dir / "locks" / f"{hashlib.sha256(os.fsencode(str(root))).hexdigest()}.lock"


@contextmanager
def locked(runtime_dir, root):
    """The exclusive lock of the library root ``root``, held while the block runs and released when
    the file is closed. Another service process holding it refuses the start."""
    path = lock_path(runtime_dir, root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("a")  # not inherited by the Git processes the service starts
    except OSError as error:
        refuse(f"{path} cannot be opened: {error.strerror}")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            refuse(f"another process holds the library root {root}")
        except OSError as error:
            refuse(f"{path} cannot be locked: {error.strerror}")
        yield
    finally:
        handle.close()


@contextmanager
def started(app, *, root, runtime_dir, libraries):
    """Have the service hold, while it runs, what every route under ``files`` needs. It is what
    ``lifespan`` runs, in order:

    1. the configuration: the library root and the runtime directory, both given and absolute;
    2. and 4. the library root, checked and opened by one call, kept as ``app.state.hub``;
    3. the lock of the root, so that one root is used by one service process.

    ``libraries`` is what routes take an open library from (``app.state.libraries``): the one given,
    or one made here. All of it is closed when the service stops.

    ``root`` and ``runtime_dir`` replace what the environment says, for a test.
    """
    try:
        settings = Settings.from_env(storage=FILES, root=root, runtime_dir=runtime_dir)
    except ValueError as error:
        refuse(str(error))
    hub = opened_root(settings.root)
    with locked(settings.runtime_dir, hub.path):
        app.state.hub = hub
        app.state.libraries = OpenLibraries(hub) if libraries is None else libraries
        try:
            yield
        finally:
            app.state.libraries.close()  # the libraries, then the root that lists them
            hub.close()


# -- how a route gets a library ---------------------------------------------------------------


class OpenLibraries:
    """The libraries of one root that this process has open: one object per library, however many
    routes ask for it, so that the writes of a library queue up behind one another."""

    def __init__(self, hub):
        self.hub = hub
        self._open = {}  # by library id
        self._lock = threading.Lock()

    def get(self, library_id):
        """The library whose id is ``library_id``, open; the caller does not close it.

        The registry is read first, every time. ``library-not-found`` when no entry names it,
        ``library-archived`` when the one that does is archived: neither is opened.
        """
        with self._lock:
            self.hub.entry(library_id)
            if library_id not in self._open:
                self._open[library_id] = self.hub.open_library(library_id)
            return self._open[library_id]

    def forget(self, library_id):
        """Close the library ``library_id`` and drop its object: its directory was moved, by an
        archive or a restore. The next ``get`` opens it where it is then."""
        with self._lock:
            library = self._open.pop(library_id, None)
        if library is not None:
            library.close()

    def close(self):
        """Close every library: the service stops. They are taken out under the lock and closed
        outside it: the lock is not reentrant, and closing holds no lock of this object."""
        with self._lock:
            held, self._open = self._open, {}
        for library in held.values():
            library.close()


def opened_library(library_id: str, request: Request) -> DiskLibrary:
    """The dependency of every route whose path holds ``{library_id}``."""
    return request.app.state.libraries.get(library_id)


# -- what a route answers when the library modules refuse ------------------------------------

# The reasons the modules raise that have a kind of their own. Every other reason is a failure of
# the storage (``storage-failure``, 503): a read, a write or Git that went wrong, a library or a root
# that is not what it should be. ``tests/files/test_problems.py`` holds every reason up to this.
KINDS = {
    "commit-outcome-unknown": "commit-outcome-unknown",
    "invalid-library": "invalid-input",
    "not-a-library": "storage-failure",
    "library-unavailable": "storage-failure",
    "library-not-found": "library-not-found",
    "library-archived": "library-archived",
    "library-exists": "duplicate-library-name",
    "stale-revision": "stale-revision",
    "hub-unavailable": "storage-failure",
    "hub-misconfigured": "storage-failure",
    "library-inside-repository": "storage-failure",
}
OUTCOME_UNKNOWN = "The library cannot be read or written until it is opened again"


def problem_for(error):
    """The public problem for a ``LibraryError`` raised by the library modules, by its reason. The
    message of the error, which names the reason and what the modules say of it, is the ``detail``:
    a reason nobody has given a kind yet is a failure of the storage and still says what it was."""
    kind = KINDS.get(error.reason, "storage-failure")
    return Problem(kind, detail=OUTCOME_UNKNOWN if error.reason == "commit-outcome-unknown" else str(error))


async def library_problem(request, error):
    return problem_for(error).response()


# -- the application -------------------------------------------------------------------------


def served_contract():
    """The OpenAPI document of the ``files`` storage: the contracts below ``specs/contracts/files/``,
    merged."""
    return contracts.merged(contracts.SPECS / "files", LIBRARY_CONTRACT)


def register(app):
    """Hang on ``app`` what is common to the routes of ``files``, then one router per capability.
    The routes of the ``postgres`` storage are not hung here: the knowledge pipeline and ``/runtime``
    join when their Issues do."""
    app.add_exception_handler(LibraryError, library_problem)
