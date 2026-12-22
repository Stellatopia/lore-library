"""The routes of the ``files`` storage and the checks the service makes before it starts (LL-L2d-1a).

Under ``files`` a library is a directory and a Git repository of its own below one library root,
and nothing is kept in a database. This module is the entry of the routes of that storage: each
capability has a router, hung here by one line. No route opens a library by itself, and an archived
library is not opened at all: what a route says of one is in the registry. Each route that reads or
writes a library in use declares ``library: DiskLibrary = Depends(opened_library)`` and takes the
root from ``request.app.state.hub``; the routes that archive or restore one read the registry
first, an archived library being what they are asked of. The libraries themselves (LL-L2d-1b:
making, listing, reading, changing, archiving and restoring one) are the router of this module, on
``LibraryHub``: the route reads what was asked, calls the root, and answers what the root lists for
the library.

The service starts only when the root can be used; otherwise it refuses to start, says why on
standard error (``Service startup refused: <reason>``) and exits with a non-zero status. These are
faults of the configuration and of the environment, which would not heal while the process runs, so
they are not answered with 503.
"""

import asyncio
import fcntl
import hashlib
import json
import logging
import os
import re
import sys
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from lore_library import contracts
from lore_library.clock import today
from lore_library.config import FILES, Settings
from lore_library.library_disk import DiskLibrary, raw_file
from lore_library.library_git import LibraryError
from lore_library.library_hub import HUB, STATUSES, TOPICS, LibraryHub
from lore_library.problems import Problem
from lore_library.sources import FORMATS, MAX_BYTES, validate_upload

LIBRARY_CONTRACT = "library-and-sources.openapi.json"
REFUSED = "Service startup refused: "
LOGGER = logging.getLogger(__name__)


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
    "invalid-source-file": "invalid-source-file",
    "source-not-found": "source-not-found",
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


# -- the libraries: what a request asks -------------------------------------------------------

COLLECTION = "/v1/libraries"
ITEM = COLLECTION + "/{library_id}"
TITLE_LONGEST = 200
DESCRIPTION_LONGEST = 2000
LIMIT = (50, 1, 100)  # of a listing: the default, the least and the most
OFFSET_MOST = 2147483647
QUOTED = re.compile(r'"([1-9][0-9]*)"')  # a strong ETag: the revision in quotes
CHANGES = {"title": TITLE_LONGEST, "description": DESCRIPTION_LONGEST}  # by the most characters


def invalid():
    raise Problem("invalid-input")


def reject_constant(value):
    raise ValueError("Non-JSON constant")


async def metadata_body(request: Request):
    """The JSON object of the body that makes a library (``name``, ``title``, ``description``) or
    changes one (``title``, ``description``, at least one; its name cannot be changed).

    Not JSON is 400. Not an object, a field that is not allowed, a name that is not text or is
    blank once trimmed, a title or a description that is not text, is too long or holds NUL, or text
    that is not Unicode is 422. Whether the name can name a library is left to the root, which says
    why it cannot. A title that is null counts as not given. So does a description that is null
    when the library is made; when one is changed it clears the description, as an empty text does.
    A change that gives no title and no description, a null title being none, is 422.
    """
    media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media not in ("", "application/json"):
        raise invalid()
    raw = await request.body()
    if not raw and not media:
        raise invalid()
    try:
        values = json.loads(raw.decode("utf-8"), parse_constant=reject_constant)
    except ValueError:
        raise Problem("malformed-json") from None
    making = request.method == "POST"
    fields = {"name", *CHANGES} if making else set(CHANGES)
    if not isinstance(values, dict) or not values or set(values) - fields:
        raise invalid()
    if making and "name" not in values:
        raise invalid()
    if not making and values.get("title") is None and "description" not in values:
        raise invalid()  # a title that is null is one not given: nothing is asked for
    if "name" in values:
        if not isinstance(values["name"], str):
            raise invalid()
        values["name"] = values["name"].strip()
        if not values["name"] or "\0" in values["name"]:
            raise invalid()
    for field, longest in CHANGES.items():
        value = values.get(field)
        if value is not None and (not isinstance(value, str) or len(value) > longest or "\0" in value):
            raise invalid()
    try:
        for value in values.values():
            if isinstance(value, str):
                value.encode("utf-8")
    except UnicodeError:
        raise invalid() from None
    return values


Metadata = Annotated[dict, Depends(metadata_body)]


def revision_seen(request: Request) -> int:
    """The revision the caller saw, from ``If-Match``: 428 when the header is not there, 422 when it
    is not exactly one strong ETag."""
    given = request.headers.getlist("if-match")
    if not given:
        raise Problem("missing-precondition")
    quoted = QUOTED.fullmatch(given[0]) if len(given) == 1 else None
    if quoted is None:
        raise invalid()
    return int(quoted[1])


def listing(request: Request):
    """``(status, limit, offset)`` of a listing, as under ``postgres``: the status among the three the
    root lists, the limit 1 to 100 (50 by default), the offset from 0. Anything else is 422."""
    status = request.query_params.get("status", "active")
    if status not in STATUSES:
        raise invalid()
    return status, integer(request, "limit", *LIMIT), integer(request, "offset", 0, 0, OFFSET_MOST)


def integer(request, name, default, least, most):
    raw = request.query_params.get(name, str(default))
    if not re.fullmatch(r"[0-9]+", raw) or not least <= int(raw) <= most:
        raise invalid()
    return int(raw)


# -- the libraries: what a response says ------------------------------------------------------

# A record is what a response says of a library before its revision and its times are added: its
# id, name, title, description, status and path below the root. It has the fields ``LibraryHub``
# writes for a listing, so that a library reads the same alone and in a listing.


def registered(hub, library_id):
    """``(name, entry)`` of the library whose id is ``library_id``, in use or archived, from the
    registry as it is now. ``library-not-found`` when no entry names it."""
    for name, entry in hub.registry()["wikis"].items():
        if name != HUB and entry.get("id") == library_id:
            return name, entry
    raise LibraryError("library-not-found", str(library_id))


def record_of(hub, status, library_id):
    """The record of the library ``library_id`` among those ``hub.libraries(status)`` lists.
    ``library-not-found`` when it is not among them."""
    for found in hub.libraries(status)[0]:  # the warnings are for a listing, which says them
        if found["id"] == library_id:
            return found
    raise LibraryError("library-not-found", f"no library that is {status} has the id {library_id}")


def title_of(library):
    """The title of the open library ``library``, as its ``config.md`` writes it: empty when it
    names none. The name is not spelled in its place; the root does so where it lists, and a
    library is answered the same alone and in a listing."""
    return str(library.config().get("title") or "")


def record_held(hub, library):
    """The record of the library in use that is open as ``library``: its id and its title from its
    ``config.md``, its name and its description from its entry in the registry, its place below
    ``topics/``. It is read from the library and the registry alone, not from a listing: a library
    beside it that cannot be listed stands in the way of nothing here."""
    config = library.config()
    name, entry = hub.entry(config["wiki_id"])
    return {
        "id": config["wiki_id"],
        "name": name,
        "title": title_of(library),
        "description": str(entry.get("description") or ""),
        "status": "active",
        "path": f"{TOPICS}/{name}",
    }


def record_registered(name, entry, title):
    """The record of a library from its entry in the registry as the root wrote it last, and the
    title of the library: nothing here is read from the library's directory."""
    return {
        "id": entry.get("id"),
        "name": name,
        "title": title,
        "description": str(entry.get("description") or ""),
        "status": "archived" if entry.get("status") == "archived" else "active",
        "path": str(entry.get("path") or f"{TOPICS}/{name}"),
    }


def described(record, library, revision):
    """The library in a response: its record, its ``revision``, and when it was made and when it was
    last changed, which are the times of its first commit and of its last one."""
    history = library.history()
    return {
        **record,
        "revision": revision,
        "created_at": written(history[-1]["time"]),
        "updated_at": written(history[0]["time"]),
    }


def unopened(record, revision=None):
    """The library in a response when its repository is not opened to answer: an archived library,
    which no route opens. Its record is all there is, so its revision and its times are null, the
    revision unless the root has just made one and gave it."""
    return {**record, "revision": revision, "created_at": None, "updated_at": None}


def written(when):
    """A time Git gives, as the API writes it: UTC ending in ``Z``, as under ``postgres``, whatever
    the zone the commit was made in."""
    moment = datetime.fromisoformat(when)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).replace(tzinfo=None).isoformat() + "Z"


def library_response(body, *, created=False):
    headers = {"ETag": f'"{body["revision"]}"'} if body["revision"] is not None else {}
    if created:
        headers["Location"] = f"{COLLECTION}/{body['id']}"
    return JSONResponse(body, status_code=201 if created else 200, headers=headers)


def changes_nothing(record, values):
    """Whether a change leaves the library as ``record`` says it is: every field it gives is the one
    the library has. Such a change is not written and moves no revision, as under ``postgres``."""
    title, description = values.get("title"), values.get("description")
    return (title is None or title == record["title"]) and (
        description is None or description == record["description"]
    )


# -- the libraries: the routes ----------------------------------------------------------------

libraries = APIRouter()


@libraries.post(COLLECTION, status_code=201, operation_id="createLibrary")
def create_library(request: Request, values: Metadata):
    hub = request.app.state.hub
    library = hub.create(
        name=values["name"], title=values.get("title"), description=values.get("description")
    )
    try:
        return library_response(
            described(record_held(hub, library), library, library.revision()), created=True
        )
    finally:
        library.close()  # the next request takes the library from ``app.state.libraries``


@libraries.post(COLLECTION + "/adopt", operation_id="adoptLibrary")
def adopt_library(request: Request, values: Metadata):
    """The library of llm-wiki at ``topics/<name>``, adopted: it keeps every file and is a library
    of LoreLibrary afterwards. The title and the description are read from its ``config.md``.
    Only ``name`` is taken: a body that gives a title or a description is 422, the library owns
    them and they are not changed by adopting it."""
    if set(values) - {"name"}:
        raise invalid()
    hub = request.app.state.hub
    library = hub.adopt(name=values["name"])
    try:
        return library_response(
            described(record_held(hub, library), library, library.revision()), created=True
        )
    finally:
        library.close()  # the next request takes the library from ``app.state.libraries``


@libraries.get(COLLECTION, operation_id="listLibraries")
def list_libraries(request: Request):
    hub = request.app.state.hub
    status, limit, offset = listing(request)
    records, warnings = hub.libraries(status)
    for warning in warnings:  # a library registered and not there to be listed
        LOGGER.warning("A registered library is not listed: %s", warning)
    items = []
    for found in records[offset : offset + limit]:  # the page alone is read
        if found["status"] == "archived":
            items.append(unopened(found))  # no route opens an archived library: its record is all there is
        else:
            # The one object the service holds for this library, not closed here: opened again for
            # each listing, it would recover the repository under a write in progress.
            library = request.app.state.libraries.get(found["id"])
            items.append(described({**found, "title": title_of(library)}, library, library.revision()))
    return {"items": items, "next_offset": offset + limit if len(records) > offset + limit else None}


@libraries.get(ITEM, operation_id="getLibrary")
def get_library(request: Request, library_id: str, library: DiskLibrary = Depends(opened_library)):  # noqa: B008 - as the design writes it
    return library_response(
        described(record_held(request.app.state.hub, library), library, library.revision())
    )


@libraries.patch(ITEM, operation_id="updateLibrary")
def update_library(
    request: Request,
    values: Metadata,
    library_id: str,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    hub = request.app.state.hub
    if "description" in values and values["description"] is None:
        values["description"] = ""  # a description given as null clears it, as under ``postgres``
    seen = revision_seen(request)
    held = record_held(hub, library)
    # What changes nothing is not written and moves no revision, as under ``postgres``. The
    # revision is looked at first, as it is for a change that writes: another one is 412.
    if library.revision() == seen and changes_nothing(held, values):
        return library_response(described(held, library, seen))
    # The root compares the revision, commits what others left and then writes, under the lock of
    # the library: the route does not ``sync`` first, which would move the revision.
    revision, _ = hub.update(
        library,
        expected_revision=seen,
        title=values.get("title"),
        description=values.get("description"),
    )
    return library_response(described(record_held(hub, library), library, revision))


@libraries.post(ITEM + "/archive", operation_id="archiveLibrary")
def archive_library(request: Request, library_id: str):
    # No ``opened_library`` here: the status in the registry is read first. An archived library is
    # answered as it is, 200 and nothing written, as under ``postgres``; that door would say 409.
    hub, libraries = request.app.state.hub, request.app.state.libraries
    name, entry = registered(hub, library_id)
    seen = revision_seen(request)
    if entry.get("status") == "archived":
        # Said as a listing says it, which is the one place that reads an archived library's
        # ``config.md`` (the root does, from its record): no revision to compare, no ETag to give.
        return unopened(record_of(hub, "archived", library_id))
    library = libraries.get(library_id)
    title = title_of(library)  # read while the library is open: it is not opened once it is archived
    revision, _ = hub.archive(library_id, expected_revision=seen)
    libraries.forget(library_id)  # the directory was moved: the object is stale
    # Said from what the root gave and from the entry as it wrote it, not from a new listing: the
    # step succeeded, and a library beside it that cannot be listed is no reason to say otherwise.
    name, entry = registered(hub, library_id)
    return library_response(unopened(record_registered(name, entry, title), revision))


@libraries.post(ITEM + "/restore", operation_id="restoreLibrary")
def restore_library(request: Request, library_id: str):
    # No ``opened_library`` here either: an archived library, the one there is to restore, is
    # refused by that door.
    hub, libraries = request.app.state.hub, request.app.state.libraries
    name, entry = registered(hub, library_id)
    seen = revision_seen(request)
    if entry.get("status") != "archived":  # in use already: 200 and nothing written, as under ``postgres``
        library = libraries.get(library_id)
        if library.revision() != seen:
            raise LibraryError(
                "stale-revision", f"the library is at revision {library.revision()}, not {seen}"
            )
        return library_response(described(record_held(hub, library), library, library.revision()))
    revision, _ = hub.restore(library_id, expected_revision=seen)
    libraries.forget(library_id)
    # The library is in use now, and is opened where it is, as the service holds every library in use.
    library = libraries.get(library_id)
    return library_response(described(record_held(hub, library), library, revision))


# -- the sources: what a request asks ---------------------------------------------------------

SOURCE_COLLECTION = ITEM + "/sources"
SOURCE_ITEM = SOURCE_COLLECTION + "/{source_id}"
UPLOAD_DEADLINE = 15  # seconds for receiving one upload body, counted from request admission


async def upload_body(request: Request):
    """The bytes of the body, at most ``MAX_BYTES`` of them within ``UPLOAD_DEADLINE`` seconds.

    Not ``application/octet-stream``, or encoded another way than identity, is 415. A longer or
    stalled body is rejected with 413 or 408 and its connection closed: the rest of the request is
    neither read nor buffered.
    """
    encoding = request.headers.get("content-encoding", "identity").strip().lower()
    media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media != "application/octet-stream" or encoding not in ("", "identity"):
        raise Problem("unsupported-media-type")
    declared = request.headers.get("content-length")
    if declared and (not declared.isdigit() or int(declared) > MAX_BYTES):
        raise Problem("source-too-large", close=True)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + UPLOAD_DEADLINE
    chunks, received = [], 0
    try:
        async with asyncio.timeout_at(deadline):
            async for chunk in request.stream():
                if loop.time() > deadline:
                    raise Problem("upload-timeout", close=True)
                received += len(chunk)
                if received > MAX_BYTES:
                    raise Problem("source-too-large", close=True)
                chunks.append(chunk)
    except (TimeoutError, ClientDisconnect):
        raise Problem("upload-timeout", close=True) from None
    return b"".join(chunks)


async def filename_parameter(request: Request):
    values = request.query_params.getlist("filename")
    if len(values) != 1 or set(request.query_params) - {"filename"}:
        raise invalid()
    return values[0]


Body = Annotated[bytes, Depends(upload_body)]
Filename = Annotated[str, Depends(filename_parameter)]


# -- the sources: what a response says ---------------------------------------------------------


def held_source(library, digest):
    """The record of the raw file whose id is ``digest``, or None when no file is known by it."""
    return next((record for record in library.sources() if record["source_id"] == digest), None)


def source_body(library_id, record, versions, revision):
    """The source of one raw file in a response: what ``postgres`` says of one, and what ``files``
    says besides.

    ``id`` and ``sha256`` are the source id, the 64 digits of the sha256 of the upload (of the body,
    of a file the library stored without ``lore_`` fields). ``version`` is the revision of the
    commit that added the raw file, the revision of the library now when that commit cannot be
    told. ``created_at`` is the day the file says it was ingested, at midnight: the day alone is
    exact. A file stored by hand names no ``lore_filename`` and no ``lore_format``: its own name
    and extension stand in for them.
    """
    path = record["path"]
    name = path.rsplit("/", 1)[-1]
    suffix = name.rsplit(".", 1)[1].lower() if "." in name else ""
    ingested = record["ingested"]
    return {
        "id": record["source_id"],
        "library_id": library_id,
        "filename": record["filename"] or name,
        "format": record["format"] or FORMATS.get(f".{suffix}", "md"),
        "version": versions.get(path, revision),
        "byte_size": record["byte_size"],
        "sha256": record["source_id"],
        "created_at": f"{ingested}T00:00:00Z" if ingested else None,
        "path": path,
        "type": record["type"],
        "line_count": record["line_count"],
        "status": record["status"],
    }


def said(library, library_id, record):
    """The source in a response, its version read through the cache of the library."""
    return source_body(library_id, record, library.source_versions(), library.revision())


# -- the sources: the routes -------------------------------------------------------------------

sources = APIRouter()


@sources.post(SOURCE_COLLECTION, status_code=201, operation_id="createSource")
def create_source(
    library_id: str,
    data: Body,
    filename: Filename,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    """One upload, one commit of the library (``ingest``), the bytes the body of its raw file.

    The name and the bytes are checked as ``postgres`` checks them: an extension it does not take
    is 415, more than ``MAX_BYTES`` 413, bytes that are not text without a BOM or a NUL, or no
    bytes at all, 422. The bytes the library holds already are answered 200, as they were answered
    the first time, and nothing is written. A new upload goes where the extension of the name puts
    it (``.md`` below ``raw/articles/``, ``.csv`` and ``.jsonl`` below ``raw/data/``): what others
    left uncommitted is committed by ``sync`` first, then ``apply`` swaps the file in and commits
    it, under the lock of the library.
    """
    validate_upload(filename, data)  # the format it gives names nothing here: the file name does
    digest = hashlib.sha256(data).hexdigest()
    if (record := held_source(library, digest)) is None:
        taken = [other["path"].rsplit("/", 1)[-1] for other in library.sources()]
        path, content = raw_file(filename, data, ingested=today(), taken=taken)
        library.sync()
        library.apply({path: content}, "ingest", filename)
        record = held_source(library, digest)  # the commit carries the file: it is there now
        created, location = True, {"Location": f"{SOURCE_COLLECTION.format(library_id=library_id)}/{digest}"}
    else:
        created, location = False, {}
    return JSONResponse(
        said(library, library_id, record), status_code=201 if created else 200, headers=location
    )


@sources.get(SOURCE_COLLECTION, operation_id="listSources")
def list_sources(
    request: Request,
    library_id: str,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    """The sources of the library, by the day each was ingested and then by name, a page as under
    ``postgres``. A raw file whose front matter cannot be read costs its own place alone: it is
    left out of the page, and its path is said in ``warnings``."""
    limit = integer(request, "limit", *LIMIT)
    offset = integer(request, "offset", 0, 0, OFFSET_MOST)
    unreadable = []
    records = library.sources(unreadable=unreadable)
    items = [said(library, library_id, record) for record in records[offset : offset + limit]]
    page = {
        "items": items,
        "next_offset": offset + limit if len(records) > offset + limit else None,
    }
    if unreadable:
        page["warnings"] = unreadable
    return page


@sources.get(SOURCE_ITEM, operation_id="getSource")
def get_source(
    library_id: str,
    source_id: str,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    """The source whose id is ``source_id``: 404 when no raw file of the library is known by it,
    422 ``invalid-source-file`` when the one that is cannot be read."""
    return said(library, library_id, library.record(source_id))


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
    app.include_router(libraries)
    app.include_router(sources)
