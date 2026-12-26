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
from contextlib import contextmanager, nullcontext
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from lore_library import contracts
from lore_library.citations import check_citation, make_citation
from lore_library.clock import today
from lore_library.config import FILES, MOST_PAGE_CONTEXT_PAGES, Settings
from lore_library.html_extract import HtmlRejected, extract_html
from lore_library.library_disk import LORE, RAW, RAW_TYPES, DiskLibrary, raw_file
from lore_library.library_git import LibraryError
from lore_library.library_hub import HUB, STATUSES, TOPICS, LibraryHub
from lore_library.pdf_extract import PDF_MAGIC, PdfRejected, extract_pdf
from lore_library.problems import Problem
from lore_library.source_view import page_around, read_lines
from lore_library.sources import FORMATS, MAX_BYTES, check_text, count_lines, validate_name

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
def started(
    app,
    *,
    root,
    runtime_dir,
    libraries,
    max_upload_bytes=None,
    page_context_pages=None,
    model=None,
    hooks=None,
    qmd=None,
):
    """Have the service hold, while it runs, what every route under ``files`` needs. It is what
    ``lifespan`` runs, in order:

    1. the configuration: the library root and the runtime directory, both given and absolute, and
       the limit of one PDF upload, at least 1 MiB;
    2. and 4. the library root, checked and opened by one call, kept as ``app.state.hub``;
    3. the lock of the root, so that one root is used by one service process.

    ``libraries`` is what routes take an open library from (``app.state.libraries``): the one given,
    or one made here. The settings are kept as ``app.state.settings``; the upload route takes the
    limit of a PDF from them. ``model`` is what the compile calls (``app.state.model``; ``None``
    makes one from the environment the first time one is needed) and ``hooks`` what it calls back
    (``app.state.hooks``; ``None`` is two empty implementations). All of it is closed when the
    service stops.

    ``root``, ``runtime_dir`` and ``max_upload_bytes`` replace what the environment says, for a
    test.
    """
    try:
        settings = Settings.from_env(
            storage=FILES,
            root=root,
            runtime_dir=runtime_dir,
            max_upload_bytes=max_upload_bytes,
            page_context_pages=page_context_pages,
        )
    except ValueError as error:
        refuse(str(error))
    hub = opened_root(settings.root)
    with locked(settings.runtime_dir, hub.path):
        app.state.hub = hub
        app.state.settings = settings
        app.state.runtime_dir = settings.runtime_dir
        app.state.libraries = OpenLibraries(hub) if libraries is None else libraries
        app.state.model = model
        if hooks is None:
            from lore_library.files_relations import CompileHooks

            hooks = CompileHooks()  # [L4d] #142: the rebuild of lore/relations.jsonl is real
        # The one call of QMD, and the home of its directories below the runtime directory. A test
        # injects its own ``qmd``; None is the real one (LL-L6a-1 #143).
        from lore_library.files_index import RefreshHooks, home_of, qmd_factory

        app.state.qmd_home = home_of(settings.runtime_dir)
        app.state.qmd = qmd if qmd is not None else qmd_factory(app.state.qmd_home)
        app.state.hooks = RefreshHooks(hooks, app.state.qmd, app.state.qmd_home)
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
    "article-not-found": "wiki-not-found",
    "source-integrity-failure": "source-integrity-failure",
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
    try:
        return int(quoted[1])
    except ValueError:
        raise invalid() from None  # more digits than Python converts: not a number it reads


def listing(request: Request):
    """``(status, limit, offset)`` of a listing, as under ``postgres``: the status among the three the
    root lists, the limit 1 to 100 (50 by default), the offset from 0. Anything else is 422."""
    status = request.query_params.get("status", "active")
    if status not in STATUSES:
        raise invalid()
    return status, integer(request, "limit", *LIMIT), integer(request, "offset", 0, 0, OFFSET_MOST)


def integer(request, name, default, least, most):
    raw = request.query_params.get(name, str(default))
    if not re.fullmatch(r"[0-9]+", raw):
        raise invalid()
    try:
        value = int(raw)
    except ValueError:
        raise invalid() from None  # more digits than Python converts: not a number it reads
    if not least <= value <= most:
        raise invalid()
    return value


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
    which no route opens. Its record is all there is of the library itself, so its times are null,
    and its revision is the one the caller gives: a listing counts it on the repository without
    opening the library (``archived_revision``), archiving gives what the root answered, and it is
    ``None`` when Git cannot count it."""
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
            # No route opens an archived library: its revision is counted on its repository by one
            # Git process (LL-204), the one restoring it needs. Its times stay null.
            items.append(unopened(found, hub.archived_revision(found["name"])))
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
    seen = revision_seen(request)
    return update_library_at(request, library_id, library, seen, values)


def update_library_at(request: Request, library_id: str, library: DiskLibrary, seen: int, values: dict):
    """The change of the title and the description of the library ``library``, at the revision
    ``seen`` the caller declared: what the route does once the request is read. The page routes
    call it with the values of their form, which they checked themselves."""
    hub = request.app.state.hub
    if "description" in values and values["description"] is None:
        values["description"] = ""  # a description given as null clears it, as under ``postgres``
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
    seen = revision_seen(request)
    return archive_library_at(request, library_id, seen)


def archive_library_at(request: Request, library_id: str, seen: int, reason: str | None = None):
    """The archiving of the library ``library_id`` at the revision ``seen`` the caller declared:
    what the route does once the request is read. The page routes call it with the revision of
    their form and the reason their confirmation page took (``reason`` is ``None`` unless one was
    given; the Issue's signature sketch omits it, but the reason is to be written in the registry).
    The JSON route takes no reason: it has no request body."""
    # No ``opened_library`` here: the status in the registry is read first. An archived library is
    # answered as it is, 200 and nothing written, as under ``postgres``; that door would say 409.
    hub, libraries = request.app.state.hub, request.app.state.libraries
    name, entry = registered(hub, library_id)
    if entry.get("status") == "archived":
        # Said as a listing says it, revision and all (LL-204): no revision to compare, no ETag to give.
        return unopened(record_of(hub, "archived", library_id), hub.archived_revision(name))
    library = libraries.get(library_id)
    title = title_of(library)  # read while the library is open: it is not opened once it is archived
    # The knowledge networks that select the library are re-checked here, at the one entrance the
    # JSON route and the page routes share (issue #541): a still-referenced library is refused
    # with the networks to disassociate it from first, and no membership is dropped in passing.
    # Without a configured network the archive runs as it always did.
    from lore_library.network.service import NetworkError  # noqa: PLC0415 - avoids a cycle

    network = network_service(request)
    guard = network.archive_reference_guard(library_id) if network is not None else nullcontext([])
    with guard as referencing:
        if network is not None:
            default = next((row for row in referencing if row["is_default"]), None)
            if default is not None:
                raise NetworkError(
                    "default-upload-library",
                    f"库 {library_id} 是知识网“{default['network_name']}”的默认上传库；"
                    "该网存续期间不能解绑或归档，请保留原库。",
                )
            if referencing:
                names = "、".join(f"“{row['network_name']}”" for row in referencing)
                raise NetworkError(
                    "library-referenced",
                    f"库 {library_id} 仍被知识网引用：{names}。先在这些知识网解除关联，再归档。",
                )
        revision, _ = hub.archive(library_id, expected_revision=seen, reason=reason)
        libraries.forget(library_id)  # the directory was moved: the object is stale
        # Said from what the root gave and from the entry as it wrote it, not from a new listing: the
        # step succeeded, and a library beside it that cannot be listed is no reason to say otherwise.
        name, entry = registered(hub, library_id)
        return library_response(unopened(record_registered(name, entry, title), revision))


@libraries.post(ITEM + "/restore", operation_id="restoreLibrary")
def restore_library(request: Request, library_id: str):
    seen = revision_seen(request)
    return restore_library_at(request, library_id, seen)


def restore_library_at(request: Request, library_id: str, seen: int):
    """The restoring of the library ``library_id`` at the revision ``seen`` the caller declared:
    what the route does once the request is read. The page routes call it with the revision their
    listing of the archived libraries gave."""
    # No ``opened_library`` here either: an archived library, the one there is to restore, is
    # refused by that door.
    hub, libraries = request.app.state.hub, request.app.state.libraries
    name, entry = registered(hub, library_id)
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
SOURCE_CONTENT = SOURCE_ITEM + "/content"
SOURCE_RESOLVE = SOURCE_COLLECTION + "/resolve"
CITATIONS = ITEM + "/citations/verify"
UPLOAD_DEADLINE = 15  # seconds for receiving one upload body, counted from request admission
UPLOAD_FORMATS = {**FORMATS, ".pdf": "pdf", ".html": "html"}  # the suffix of an upload, its format
LINE_MOST = 400  # lines of a body one request to the lines of a source reads
CONTEXT_MOST = 20  # lines of context around a range a resolve gives, as under ``postgres``
KEY = "k1"  # the key of the one citation a resolve or a verify makes of the request
VALIDITY = ("valid_from", "valid_until", "status", "reason")  # what an upload may be given besides
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")  # a day of the calendar, as the front matter writes it
LORE_STATUSES = ("current", "expired")  # what an upload may be marked from the start


def dated(value, name):
    """``value`` as a day of the calendar: ``YYYY-MM-DD`` and a day there is. Anything else is 422,
    the ``detail`` naming the parameter, what was received and what was asked."""
    if isinstance(value, str) and DATE.fullmatch(value):
        try:
            date.fromisoformat(value)
        except ValueError:
            pass
        else:
            return value
    raise Problem("invalid-input", detail=f"`{name}` 收到 {value!r}，要 YYYY-MM-DD，而且是日历上有的日子")


def check_validity(valid_from, valid_until, status, reason):
    """The validity one upload is given, checked the way ``PATCH`` checks it: the days are days of
    the calendar, the reason a text of 1 to 500 characters once trimmed, the status one of
    ``current`` and ``expired``. What comes back is the ``lore_`` fields of what was given; a
    status of ``current``, or none, is the line ``raw_file`` writes anyway.

    A ``valid_from`` after the ``valid_until`` is 422. A status of ``superseded`` is 422: what
    supersedes a source is said by ``expire``. A source that is current and already past its
    ``valid_until`` is 422, the day itself still being within the validity.
    """
    from lore_library.files_versions import CURRENT_PAST_DETAIL  # noqa: PLC0415 - it imports this module

    lore = {}
    days = {}
    for name, value in (("valid_from", valid_from), ("valid_until", valid_until)):
        if value is not None:
            days[name] = dated(value, name)
    if (
        days.get("valid_from") is not None
        and days.get("valid_until") is not None
        and days["valid_from"] > days["valid_until"]
    ):
        raise Problem(
            "invalid-input",
            detail=(
                f"有效期从哪天不能晚于到哪天：`valid_from` 收到 {days['valid_from']}，"
                f"`valid_until` 收到 {days['valid_until']}"
            ),
        )
    if status is not None:
        if status == "superseded":
            raise Problem(
                "invalid-input",
                detail=(
                    "`status` 收到 'superseded'：上传时不能直接标成被取代，"
                    "先上传，再对它用 `expire` 并带 `replaced_by`"
                ),
            )
        if status not in LORE_STATUSES:
            raise Problem("invalid-input", detail=f"`status` 收到 {status!r}，只能填 `current` 或 `expired`")
    if reason is not None:
        if not isinstance(reason, str):
            raise Problem("invalid-input", detail=f"`reason` 收到 {reason!r}，要一段文字")
        text = reason.strip()
        if not 1 <= len(text) <= 500:
            raise Problem(
                "invalid-input",
                detail=f"`reason` 去掉首尾空白后收到 {len(text)} 个字符，要 1 到 500 个字符",
            )
        lore["lore_reason"] = text
    lore.update({"lore_" + name: value for name, value in days.items()})
    if status == "expired":
        lore["lore_status"] = "expired"
    if (
        (status or "current") == "current"
        and "valid_until" in days
        and days["valid_until"] < today().isoformat()
    ):
        raise Problem("invalid-input", detail=CURRENT_PAST_DETAIL)
    return lore


async def upload_request(request: Request):
    """``(filename, type, data, lore)`` of one upload: the name and the optional type from the
    query, the four optional fields of its validity, the bytes of the body, at most the limit of
    its extension of them within ``UPLOAD_DEADLINE`` seconds. A PDF takes
    ``LORE_LIBRARY_MAX_UPLOAD_BYTES``, a text upload 1 MiB. ``lore`` is the validity as it was
    given, what ``create_source`` checks and turns into the front matter ``raw_file`` writes
    besides its own lines.

    A second ``filename``, an unknown query parameter, a ``type`` that is not one of the five, two
    of them, is 422. Not
    ``application/octet-stream``, or encoded another way than identity, is 415. A longer or stalled
    body is rejected with 413 or 408 and its connection closed: the rest of the request is neither
    read nor buffered.

    The validity is returned as it was given, not checked here: the bytes the library holds already
    are answered 200 without the four fields being looked at, so ``create_source`` checks them only
    once it knows the bytes are new.
    """
    names = request.query_params.getlist("filename")
    kinds = request.query_params.getlist("type")
    given = {name: request.query_params.getlist(name) for name in VALIDITY}
    if (
        len(names) != 1
        or set(request.query_params) - {"filename", "type", *VALIDITY}
        or len(kinds) > 1
        or any(len(values) > 1 for values in given.values())
    ):
        raise invalid()
    if kinds and kinds[0] not in RAW_TYPES:
        raise invalid()
    lore = {name: values[0] if values else None for name, values in given.items()}
    filename = names[0]
    limit = upload_byte_limit(filename, request.app.state.settings.max_upload_bytes)
    data = await receive(request, limit)
    return filename, kinds[0] if kinds else None, data, lore


def upload_byte_limit(filename, max_upload_bytes):
    """The most bytes one upload named ``filename`` may have: a PDF takes
    ``max_upload_bytes``, the configured limit of one PDF upload; a text upload ``MAX_BYTES``."""
    return max_upload_bytes if suffix_of(filename) == ".pdf" else MAX_BYTES


async def receive(request: Request, limit: int):
    """The bytes of the body, at most ``limit`` of them within ``UPLOAD_DEADLINE`` seconds."""
    encoding = request.headers.get("content-encoding", "identity").strip().lower()
    media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media != "application/octet-stream" or encoding not in ("", "identity"):
        raise Problem("unsupported-media-type")
    declared = request.headers.get("content-length")
    if declared and (not declared.isdigit() or int(declared) > limit):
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
                if received > limit:
                    raise Problem("source-too-large", close=True)
                chunks.append(chunk)
    except (TimeoutError, ClientDisconnect):
        raise Problem("upload-timeout", close=True) from None
    return b"".join(chunks)


def suffix_of(filename):
    """The lower-cased extension of ``filename``, with the dot; none when it names none."""
    return "." + filename.rsplit(".", 1)[1].lower() if "." in filename else ""


Upload = Annotated[tuple, Depends(upload_request)]


def check_upload(filename, kind, data, max_upload_bytes):
    """One upload as the library takes it: the name is well formed, the extension is one it takes,
    the bytes fit the limit of the extension, and they are what the format asks. A text upload is
    UTF-8, without a BOM or a NUL, and says something; a PDF begins with ``%PDF-``. A PDF of
    another ``type`` than ``papers`` is 422: the type says where the file goes, and a PDF goes
    below ``raw/papers/``. The limit is ``max_upload_bytes`` for a PDF, ``MAX_BYTES`` for text."""
    validate_name(filename)
    suffix = suffix_of(filename)
    if suffix not in UPLOAD_FORMATS:
        raise Problem("unsupported-media-type")
    if len(data) > upload_byte_limit(filename, max_upload_bytes):
        raise Problem("source-too-large")
    if suffix == ".pdf":
        if kind is not None and kind != "papers":
            raise invalid()
        if not data.startswith(PDF_MAGIC):
            raise Problem("unsupported-media-type")
    elif kind == "papers":
        raise invalid()  # papers is the directory of PDFs: a text upload takes none of it
    else:
        check_text(data)


def extract_upload(filename, data):
    """The extracted HTML or PDF content of one upload, or None for a text upload.

    A content the format refuses raises 415 ``unsupported-media-type`` with the reason in
    ``detail``. The network direct upload calls this before making its first library, so invalid
    content never creates one; ``html_changes`` and ``pdf_changes`` reuse the result.
    """
    try:
        if suffix_of(filename) == ".pdf":
            return extract_pdf(data)
        if suffix_of(filename) == ".html":
            return extract_html(data)
    except (HtmlRejected, PdfRejected) as rejected:
        raise Problem("unsupported-media-type", detail=str(rejected)) from None
    return None


def html_changes(filename, data, kind, taken, lore=None, extracted=None):
    """The three files one HTML upload adds to the library, by path: the original as it was sent,
    below ``lore/originals/``; the raw file, whose body is the text that was extracted; and the
    position map of its lines, below ``lore/sources/``.

    An HTML the extraction refuses raises 415, the reason of the refusal in ``detail``; nothing is
    written. ``taken`` are the names the directory below ``raw/`` holds already. ``lore`` is the
    validity of the upload, what ``raw_file`` writes into its front matter. ``extracted`` is an
    already accepted ``extract_html`` result, when the caller checked the content beforehand.
    What comes back is the path of the raw file, the three files, and how many lines the body of
    the raw file has.
    """
    if extracted is None:
        try:
            extracted = extract_html(data)
        except HtmlRejected as rejected:
            raise Problem("unsupported-media-type", detail=str(rejected)) from None
    body = extracted.text.encode("utf-8")
    path, content = raw_file(
        filename,
        data,
        ingested=today(),
        kind=kind,
        taken=taken,
        body=body,
        lore=lore,
        more={
            "content_format": "html",
            "extraction_tool": extracted.tool,
            "extraction_status": "ok",
        },
    )
    name = path.rsplit("/", 1)[-1].removesuffix(".md")
    positions = f"{LORE}/sources/{path.split('/')[1]}/{name}.json"
    line_map = {
        "body_sha256": hashlib.sha256(body).hexdigest(),
        "tool": extracted.tool,
        "source_lines": list(extracted.source_lines),
    }
    changes = {
        f"{LORE}/originals/{hashlib.sha256(data).hexdigest()}.html": data,
        path: content,
        positions: (json.dumps(line_map, ensure_ascii=False) + "\n").encode("utf-8"),
    }
    return path, changes, count_lines(body)


def pdf_changes(filename, data, kind, taken, lore=None, extracted=None):
    """The three files one PDF upload adds to the library, by path: the original as it was sent,
    below ``lore/originals/``; the raw file, whose body is the text that was extracted; and the
    position map of its pages, below ``lore/sources/``.

    A PDF the extraction refuses raises 415, the reason of the refusal in ``detail``; nothing is
    written. ``taken`` are the names the directory below ``raw/`` holds already. ``lore`` is the
    validity of the upload, what ``raw_file`` writes into its front matter. ``extracted`` is an
    already accepted ``extract_pdf`` result, when the caller checked the content beforehand.
    What comes back is the path of the raw file, the three files, and how many lines the body of
    the raw file has.
    """
    if extracted is None:
        try:
            extracted = extract_pdf(data)
        except PdfRejected as rejected:
            raise Problem("unsupported-media-type", detail=str(rejected)) from None
    path, content = raw_file(
        filename,
        data,
        ingested=today(),
        kind=kind,
        taken=taken,
        body=extracted.text.encode("utf-8"),
        lore=lore,
        more={
            "content_format": "pdf",
            "page_count": extracted.page_count,
            "extraction_tool": extracted.tool,
            "extraction_status": "ok",
            # the pages without text, when there are any; a front-matter value may be a list of
            # strings, so the page numbers go in as strings
            **(
                {"textless_pages": [str(page) for page in extracted.textless_pages]}
                if extracted.textless_pages
                else {}
            ),
        },
    )
    name = path.rsplit("/", 1)[-1].removesuffix(".md")
    positions = f"{LORE}/sources/{path.split('/')[1]}/{name}.json"
    body = extracted.text.encode("utf-8")
    page_map = {
        "body_sha256": hashlib.sha256(body).hexdigest(),
        "page_count": extracted.page_count,
        "page_starts": list(extracted.page_starts),
        "tool": extracted.tool,
        "control_chars_replaced": extracted.control_chars_replaced,
    }
    changes = {
        f"{LORE}/originals/{hashlib.sha256(data).hexdigest()}.pdf": data,
        path: content,
        positions: (json.dumps(page_map, ensure_ascii=False) + "\n").encode("utf-8"),
    }
    return path, changes, count_lines(body)


# -- the sources: what a response says ---------------------------------------------------------


def held_source(library, digest):
    """The record of the raw file whose id is ``digest``, or None when no file is known by it."""
    return next((record for record in library.sources() if record["source_id"] == digest), None)


def textless_pages_of(fields):
    """The page numbers of ``textless_pages`` in a front matter; a malformed field or entry is
    skipped rather than failing the read."""
    value = fields.get("textless_pages", [])
    if not isinstance(value, list):
        return []
    return sorted(page for item in value if (page := _page_number(item)) is not None)


def _page_number(item):
    if isinstance(item, bool):
        return None
    try:
        return int(item)
    except (TypeError, ValueError):
        return None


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
    said = {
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
    fields = record["frontmatter"]
    supersedes = fields.get("lore_supersedes")
    if isinstance(supersedes, list):
        supersedes = [str(item) for item in supersedes]
    elif isinstance(supersedes, str) and supersedes:
        supersedes = [supersedes]
    else:
        supersedes = []
    said.update(
        valid_from=fields.get("lore_valid_from") or None,
        valid_until=fields.get("lore_valid_until") or None,
        reason=fields.get("lore_reason") or None,
        supersedes=supersedes,
        superseded_by=fields.get("lore_superseded_by") or None,
    )
    if said["format"] == "pdf" and "page_count" in record["frontmatter"]:
        count = _page_number(record["frontmatter"]["page_count"])
        if count is not None and count >= 1:
            said["page_count"] = count  # a PDF says the pages it has
        said["textless_pages"] = textless_pages_of(record["frontmatter"])  # the pages without text
    return said


def said(library, library_id, record):
    """The source in a response, its version read through the cache of the library."""
    return source_body(library_id, record, library.source_versions(), library.revision())


# -- the sources: the routes -------------------------------------------------------------------

sources = APIRouter()


def network_service(request):
    """The knowledge-network service when configured for this app, else None.

    Without one the library keeps the plain personal-library upload behaviour.
    """
    runtime = getattr(request.app.state, "network", None)
    if runtime is not None:
        return runtime.service
    conninfo = os.environ.get("LORE_LIBRARY_NETWORK_DATABASE_URL", "").strip()
    if not conninfo:
        return None
    from lore_library.network.service import NetworkService

    return NetworkService(conninfo, request.app.state.libraries)


def search_admission(request):
    """The effectiveness check of the knowledge network for search, or None without one.

    Search takes it to leave out originals whose approval round has not released them yet
    (#552). A service without a network admits everything, as before the check existed.
    """
    network = network_service(request)
    return None if network is None else network.source_approval


@sources.post(SOURCE_COLLECTION, status_code=201, operation_id="createSource")
def create_source(
    request: Request,
    library_id: str,
    upload: Upload,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    """One upload, one commit of the library (``ingest``).

    The name and the bytes are checked first: an extension the library does not take is 415, more
    than the limit of the extension is 413, bytes that are not what the format asks are 422. The
    bytes the library holds already are answered 200, as they were answered the first time, and
    nothing is written — the validity the upload carried is neither checked nor applied. A new
    upload goes where its ``type`` puts it, else where its extension
    does (``.md`` and ``.html`` below ``raw/articles/``, ``.csv`` and ``.jsonl`` below
    ``raw/data/``, ``.pdf`` below ``raw/papers/``): what others left uncommitted is committed by
    ``sync`` first, then ``apply`` swaps the files in and commits them once, under the lock of the
    library. A PDF or HTML upload adds three files in that one commit: its original, its raw file
    and its position map.
    """
    filename, kind, data, lore = upload
    check_upload(filename, kind, data, request.app.state.settings.max_upload_bytes)
    digest = hashlib.sha256(data).hexdigest()
    network = network_service(request)
    created, record = write_upload(library, library_id, filename, kind, data, lore, network)
    if network is not None:
        network.register_source(library_id, record["source_id"])
    location = {"Location": f"{SOURCE_COLLECTION.format(library_id=library_id)}/{digest}"} if created else {}
    return JSONResponse(
        said(library, library_id, record), status_code=201 if created else 200, headers=location
    )


def write_upload(library, library_id, filename, kind, data, lore, network, *, extracted=None, checked=None):
    """Save one prechecked upload in ``library``, or reuse the source holding the same bytes.

    A new upload checks its validity, is built and committed in one write; when ``network`` is
    given, the source is marked unregistered before the commit and the marker is removed by the
    caller's registration. ``lore`` is the validity the upload was given; ``checked`` is the
    validity already returned by ``check_validity`` for it, and ``extracted`` the content already
    accepted by ``extract_upload``. Returns whether this call wrote the original and its source
    record.
    """
    digest = hashlib.sha256(data).hexdigest()
    record = held_source(library, digest)
    if record is not None:
        return False, record
    lore = checked if checked is not None else check_validity(*(lore[name] for name in VALIDITY))
    taken = library.raw_names(kind)  # every name of the directory, readable or not
    if suffix_of(filename) == ".pdf":
        path, changes, lines = pdf_changes(filename, data, kind, taken, lore=lore, extracted=extracted)
        summary = f"{path} ({lines} lines)"  # the ingest of a PDF names its raw file and its lines
    elif suffix_of(filename) == ".html":
        path, changes, lines = html_changes(filename, data, kind, taken, lore=lore, extracted=extracted)
        summary = f"{path} ({lines} lines)"  # the ingest of an HTML names its raw file and its lines
    else:
        path, content = raw_file(filename, data, ingested=today(), taken=taken, kind=kind, lore=lore)
        changes, summary = {path: content}, filename
    library.sync()
    if network is not None:
        network.mark_pending_source(library_id, digest)
    library.apply(changes, "ingest", summary)
    record = held_source(library, digest)  # the commit carries the files: they are there now
    return True, record


def direct_upload(network, network_id, filename, kind, data, lore=None, *, max_upload_bytes):
    """Upload one file directly to a knowledge network (issue #458).

    The upload is checked with the same precheck as a personal-library upload before any library
    is touched. The network's default upload library is resolved through the library root when
    this is its first valid upload; later uploads reuse the same stable library id. The original
    is saved once through the personal-library write and reuse of identical bytes. Every
    network associated with the library receives a pending mapping; the mapping of ``network_id``
    records a direct upload of this network (``joined_via`` ``direct-upload``), while the other
    networks record that the source came from the library (``library``). A duplicate submission
    writes nothing, keeps every existing approval or pending row and never approves a pending
    source. A failure to record the pending mappings after the original was written raises
    ``source-registration-failed`` naming the saved library, source and version; repeating the
    upload completes the registration without saving another original.
    """
    import psycopg  # noqa: PLC0415 - only the registration failure needs driver errors

    from lore_library.network.service import NetworkError  # noqa: PLC0415 - avoids a cycle

    check_upload(filename, kind, data, max_upload_bytes)
    values = {name: (lore or {}).get(name) for name in VALIDITY}
    digest = hashlib.sha256(data).hexdigest()
    existing = network.default_upload_library(network_id)
    known = None
    if existing is not None:
        known = held_source(network.libraries.get(existing["library_id"]), digest)
    checked = extracted = None
    if known is None:
        checked = check_validity(*(values[name] for name in VALIDITY))
        extracted = extract_upload(filename, data)
    upload_library = network.ensure_default_upload_library(network_id)
    library_id = upload_library["library_id"]
    library = network.libraries.get(library_id)
    created, record = write_upload(
        library,
        library_id,
        filename,
        kind,
        data,
        values,
        network,
        extracted=extracted,
        checked=checked,
    )
    view = said(library, library_id, record)
    try:
        added = network.register_source(library_id, record["source_id"], direct_network_id=network_id)
    except (psycopg.Error, LibraryError, NetworkError) as error:
        raise NetworkError(
            "source-registration-failed",
            f"原件已保存到库 {library_id}（来源 {record['source_id']}，路径 {record['path']}，"
            f"版本 {view['version']}），但本次待审登记未完成；重新提交同一文件可补齐登记，"
            "不会重复保存原件。",
        ) from error
    return {
        "created": created,
        "library_id": library_id,
        "library_created": upload_library["created"],
        "source": view,
        "mapping": network.locate(network_id, library_id, source_id=record["source_id"]),
        "added": added,
    }


def mistyped_sentence(record):
    """The sentence about a source whose ``lore_status`` is none of the three values, as the
    interface says it (``list_sources``): it is left off the backlog."""
    return (
        f"{record['path']}：文件头里 lore_status 写的是 “{record['status']}”，"
        "不是 current、expired、superseded 之一；这份来源不在待办的任何一张单子里。"
        "把它改成三个值之一。"
    )


@sources.get(SOURCE_COLLECTION, operation_id="listSources")
def list_sources(
    request: Request,
    library_id: str,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    """The sources of the library, by the day each was ingested and then by name, a page as under
    ``postgres``. A raw file whose front matter cannot be read costs its own place alone: it is
    left out of the page, and its path is said in ``warnings``. A file whose ``lore_status`` is
    none of the three values costs no place either — the contract holds no fourth status — and a
    sentence of its own says it in ``warnings``.
    """
    limit = integer(request, "limit", *LIMIT)
    offset = integer(request, "offset", 0, 0, OFFSET_MOST)
    unreadable, mistyped = [], []
    records = library.sources(unreadable=unreadable, mistyped=mistyped)
    mistyped_paths = set(mistyped)
    listed = [record for record in records if record["path"] not in mistyped_paths]
    items = [said(library, library_id, record) for record in listed[offset : offset + limit]]
    page = {
        "items": items,
        "next_offset": offset + limit if len(listed) > offset + limit else None,
    }
    warnings = unreadable + [
        mistyped_sentence(record) for record in records if record["path"] in mistyped_paths
    ]
    if warnings:
        page["warnings"] = warnings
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


# -- the lines of a source, its resolution, the check of one citation ----------------------------


async def json_body(request: Request, allowed: set[str], required: set[str]):
    """The JSON object of the body: every field of ``required`` there, none outside ``allowed``.
    Not JSON, not an object, a field missing or one the route does not take, is 422."""
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() not in (
        "",
        "application/json",
    ):
        raise invalid()
    try:
        values = json.loads((await request.body()).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise Problem("malformed-json") from None
    if not isinstance(values, dict) or not required <= set(values) or set(values) - allowed:
        raise invalid()
    return values


def whole(value):
    """Whether ``value`` is one whole number of JSON, and not one of the booleans."""
    return isinstance(value, int) and not isinstance(value, bool)


def line_of(line):
    """One line of a body as a response says it: its number, the one an editor shows, its page and
    its text, and for an HTML source the line of the original page."""
    said = {"line": line.line, "file_line": line.file_line, "page": line.page, "text": line.text}
    if line.source_line is not None:
        said["source_line"] = line.source_line
    return said


@sources.get(SOURCE_CONTENT, operation_id="readSourceContent")
def read_content(
    request: Request,
    library_id: str,
    source_id: str,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    """A source: the bytes it is of, or, with ``start_line`` and ``end_line``, the lines of its
    body as JSON. The body of a text source is the upload as it was; of a PDF or HTML source it is
    the original below ``lore/originals/``, as ``application/pdf`` or ``text/html``, checked
    against the digest its name carries.

    Lines are counted in the body, from 1. A range that is not within the body, or one that spans
    more than ``LINE_MOST`` lines, one parameter alone, or one that is not a whole number, is 422.
    Reading checks no digest of the body: what the body is now is what is read.
    """
    record = library.record(source_id)
    start, end = integer_query(request, "start_line"), integer_query(request, "end_line")
    page = integer_query(request, "page")
    asked = "context_pages" in request.query_params
    pages = integer_query(request, "context_pages") if asked else None
    if pages is not None and pages > MOST_PAGE_CONTEXT_PAGES:
        raise invalid()
    if page is not None and start is not None:
        raise invalid()  # one page, or a range of lines, not both
    if (start is None) != (end is None):
        raise invalid()  # a range names both of its ends, or neither
    if start is None and page is None:
        # The bytes of the original: no page of context is asked for here.
        if asked:
            raise invalid()
        return original_bytes(library, record)
    # The pages of context the answer brings when it brings lines: what the request asked for, else
    # the default of the setting; a read of one page expands only when the request asked. Zero
    # brings none.
    count = pages if asked else (0 if page is not None else request.app.state.settings.page_context_pages)
    source = library.read_source(record["path"])
    if page is not None:
        starts = source.page_starts
        if starts is None or not 1 <= page <= len(starts):
            raise invalid()  # a page named that no source without pages can answer
        last = record["line_count"]
        ends = starts[page] - 1 if page < len(starts) else last
        around = page_around(source, starts[page - 1], ends, count)
        assert around is not None
        centre, first_page, last_page, first, last = around
        answer = {
            "source_id": record["source_id"],
            "path": record["path"],
            "start_line": first,
            "end_line": last,
            "content_sha256": record["content_sha256"],  # the body as it is on disk, not as it was stored
            "lines": [line_of(line) for line in read_lines(source, first, last)],
        }
        if count > 0:
            answer["context_pages"] = {"page": centre, "from": first_page, "to": last_page}
        return answer
    if not 1 <= start <= end <= record["line_count"] or end - start + 1 > LINE_MOST:
        raise invalid()
    lines = read_lines(source, start, end)
    answer = {
        "source_id": record["source_id"],
        "path": record["path"],
        "start_line": start,
        "end_line": end,
        "content_sha256": record["content_sha256"],  # the body as it is on disk, not as it was stored
        "lines": [line_of(line) for line in lines],
    }
    around = page_around(source, start, end, count)
    if around is not None and count > 0:
        _, first_page, last_page, first, last = around
        near = read_lines(source, first, last)
        answer.update(
            context="\n".join(line.text for line in near),
            context_start_line=first,
            context_end_line=last,
            context_pages={"page": around[0], "from": first_page, "to": last_page},
        )
    return answer


def integer_query(request, name):
    """One whole number from the query, or None when the query names it not; anything else is 422."""
    raw = request.query_params.get(name)
    if raw is None:
        return None
    if not re.fullmatch(r"[0-9]+", raw):
        raise invalid()
    try:
        return int(raw)
    except ValueError:
        raise invalid() from None  # more digits than Python converts: not a number it reads


def original_bytes(library, record):
    """The bytes of a source: the body of a text one, the original of a PDF or HTML upload, checked
    against the digest its name carries."""
    if record["format"] in ("pdf", "html"):
        suffix = record["format"]
        path = f"{LORE}/originals/{record['source_id']}.{suffix}"
        data = library.read_bytes(path)
        if hashlib.sha256(data).hexdigest() != record["source_id"]:
            raise LibraryError("source-integrity-failure", path)
        if suffix == "pdf":
            return PlainTextResponse(data, media_type="application/pdf")
        return Response(data, media_type="text/html; charset=utf-8")
    return PlainTextResponse(library.source(record["source_id"]), media_type="application/octet-stream")


REF_FIELDS = {"source_id", "start_line", "end_line", "version", "filename", "content_sha256", "library_id"}


@sources.post(SOURCE_RESOLVE, operation_id="resolveSource")
async def resolve_source(
    request: Request,
    library_id: str,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    """The lines of the source a reference names, and, with a ``quote``, whether it is in them.

    The reference carries ``source_id``, ``start_line`` and ``end_line``; a ``library_id``,
    ``version`` or ``filename`` it may carry is not looked at, the library being the one of the
    path. A ``content_sha256`` is checked against the body as it is on disk — of a PDF that is the
    digest of the extracted text, not of the original. A reference that is well formed but no
    evidence here is 200 ``failed``, the reason in ``error``: no source, no such range, a range of
    more than ``LINE_MOST`` lines, another content. Anything else is 422.
    """
    values = await json_body(
        request, {"source_ref", "context_lines", "context_pages", "quote"}, {"source_ref"}
    )
    context = values.get("context_lines", 0)
    if not whole(context) or not 0 <= context <= CONTEXT_MOST:
        raise invalid()
    given_pages = values.get("context_pages")
    if given_pages is not None and (
        not whole(given_pages) or not 0 <= given_pages <= MOST_PAGE_CONTEXT_PAGES
    ):
        raise invalid()
    if given_pages is not None and given_pages > 0 and context > 0:
        raise invalid()  # one kind of context at a time
    # When the request names no context at all, the default of the setting holds; when it names a
    # context_pages of 0, the answer carries none. A context_lines above 0 keeps the answer as it
    # was before pages of context existed.
    pages = (
        None
        if context > 0
        else (given_pages if given_pages is not None else request.app.state.settings.page_context_pages)
    )
    quote = values.get("quote")
    if quote is not None and not isinstance(quote, str):
        raise invalid()
    return await run_in_threadpool(
        resolved, library, library_id, values["source_ref"], context, quote, pages, search_admission(request)
    )


def citation_effective(admission, library, library_id, record):
    if admission is None:
        return True
    version = library.source_versions().get(record["path"]) or library.revision()
    return admission(library_id, record["source_id"], version)["effective"]


def resolved(library, library_id, ref, context_lines, quote, context_pages=None, admission=None):
    """The answer of one resolve: ``failed`` with the reason, or the lines, the context asked for
    and the check of the quote."""
    failure = {"status": "failed", "content_hash_verified": False, "library_id": library_id}
    if not isinstance(ref, dict) or set(ref) - REF_FIELDS or not isinstance(ref.get("source_id"), str):
        raise invalid()
    start, end = ref.get("start_line"), ref.get("end_line")
    digest = ref.get("content_sha256")
    if not whole(start) or not whole(end) or (digest is not None and not isinstance(digest, str)):
        raise invalid()
    try:
        with library.locked():
            record, data, fields = library.record_and_bytes(ref["source_id"])
            if not citation_effective(admission, library, library_id, record):
                raise LibraryError("source-not-found", ref["source_id"])
    except LibraryError as error:
        if error.reason == "source-not-found":
            return {
                **failure,
                "error": "source_not_found",
                "message": "no source of this library matches the reference",
            }
        raise
    if start < 1 or start > end:
        return {**failure, "error": "invalid_line_range", "message": "need 1 <= start_line <= end_line"}
    if end > record["line_count"]:
        return {
            **failure,
            "error": "line_range_out_of_bounds",
            "message": f"L{start}-L{end} is outside the source (1-{record['line_count']} lines)",
        }
    if end - start + 1 > LINE_MOST:
        return {
            **failure,
            "error": "range_too_large",
            "message": f"a reference spans at most {LINE_MOST} lines",
        }
    held = record["content_sha256"]  # the body as it is on disk now
    if digest is not None and digest != held:
        return {
            **failure,
            "error": "content_hash_mismatch",
            "message": "the reference expects another content; the locator is stale",
        }
    source = library.source_view(record["path"], data, fields)
    # The body as it is now against the digest the raw file recorded: a body a hand changed before
    # the next sync is no evidence yet, with a quote asked for or without. A file that recorded no
    # digest, as a hand-stored one, is not checked here.
    if (
        source.body_sha256 is not None
        and hashlib.sha256(source.body.encode("utf-8")).hexdigest() != source.body_sha256
    ):
        return {
            **failure,
            "error": "content_hash_mismatch",
            "message": "the body of the raw file is not the body that was stored",
        }
    lines = read_lines(source, start, end)
    result = {
        "status": "resolved",
        "library_id": library_id,
        "source_id": record["source_id"],
        "version": library.revision(),
        "path": record["path"],
        "filename": record["filename"] or record["path"].rsplit("/", 1)[-1],
        "start_line": start,
        "end_line": end,
        "line_count": record["line_count"],
        "content_sha256": held,
        "content_hash_verified": True,
        "text": "\n".join(line.text for line in lines),
        "lines": [line_of(line) for line in lines],
    }
    if context_pages:
        # Pages of context, around the range: the whole pages on both sides, the ``## Page N``
        # headings among them. A source without pages carries none of it, and neither does one
        # where the setting or the request asked for no pages.
        around = page_around(source, start, end, context_pages)
        if around is not None:
            page, first_page, last_page, first, last = around
            near = read_lines(source, first, last)
            result.update(
                context="\n".join(line.text for line in near),
                context_start_line=first,
                context_end_line=last,
                context_pages={"page": page, "from": first_page, "to": last_page},
            )
    elif context_lines:
        first, last = max(1, start - context_lines), min(record["line_count"], end + context_lines)
        around = read_lines(source, first, last)
        result.update(
            context="\n".join(line.text for line in around),
            context_start_line=first,
            context_end_line=last,
        )
    if quote is not None:
        # The path is the one the source is at, the key one this answer alone carries: neither can
        # be written wrong here, so no CitationError leaves this function.
        check = check_citation(make_citation(KEY, record["path"], start, end, quote, ""), source)
        result["citation"] = (
            {"ok": True} if check.ok else {"ok": False, "code": check.code, "detail": check.detail}
        )
    return result


@sources.post(CITATIONS, operation_id="verifyCitation")
async def verify_citation(
    request: Request,
    library_id: str,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    """Whether a quote is in the lines of a raw file of this library, for a program that names the
    file by its path below the library.

    A quote that is found or one that is not are both 200: the reason is in ``code``, the eight
    codes of ``citations``. A raw file that is not there is one of them (``source_not_found``),
    its place, page, title and status left out. A path outside ``raw/``, a field that is missing,
    or lines that are not whole numbers, is 422.
    """
    values = await json_body(
        request, {"path", "start_line", "end_line", "quote"}, {"path", "start_line", "end_line", "quote"}
    )
    path = values["path"]
    if (
        not isinstance(path, str)
        or not path.startswith(f"{RAW}/")
        or not whole(values["start_line"])
        or not whole(values["end_line"])
        or not isinstance(values["quote"], str)
    ):
        raise invalid()
    return await run_in_threadpool(
        verified,
        library,
        path,
        values["start_line"],
        values["end_line"],
        values["quote"],
        library_id=library_id,
        admission=search_admission(request),
    )


def verified(library, path, start, end, quote, *, library_id=None, admission=None):
    """The answer of one check: the eight codes of ``citations``, and where the lines are in the
    file for whoever jumps to them. The ``file_line`` numbers are counted for every source that is
    there, a check that failed included: the route knows the file and where its body begins."""
    answer = {
        "path": path,
        "start_line": start,
        "end_line": end,
        "quote": quote,
        "ok": False,
        "code": "source_not_found",
        "detail": "the raw file does not exist in this library",
        "file_line_start": None,
        "file_line_end": None,
        "page": None,
        "title": None,
        "type": None,
        "status": None,
    }
    try:
        with library.locked():
            source = library.read_source(path)
            if admission is not None:
                record = library.record_from_bytes(path, library.read_bytes(path))
                if not citation_effective(admission, library, library_id, record):
                    return answer
    except LibraryError as error:
        if error.reason == "source-not-found":  # the one answer that says no source: 200 all the same
            return answer
        raise
    # The path is the one that was asked for and the key one this answer carries: no CitationError
    # leaves this function.
    check = check_citation(make_citation(KEY, path, start, end, quote, ""), source)
    answer.update(
        ok=check.ok,
        code=check.code,
        detail=check.detail or None,
        file_line_start=start + source.line_offset,
        file_line_end=end + source.line_offset,
        page=source.page_of_line(start) if source.page_of_line is not None else None,
        title=source.title,
        status=source.status,
        type=path.split("/")[1],  # only once the source is there: it is null on source_not_found
    )
    if check.source_line is not None:
        answer["source_line"] = check.source_line
    return answer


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

    from lore_library.network.service import NetworkError  # noqa: PLC0415 - avoids a cycle

    async def network_problem(request, error):  # the archive guard says 409 on the JSON route too
        from lore_library.problems import PROBLEMS  # noqa: PLC0415 - keeps the import beside its use

        kind = error.reason if error.reason in PROBLEMS else "storage-failure"
        return Problem(kind, detail=str(error)).response()

    app.add_exception_handler(NetworkError, network_problem)
    app.include_router(libraries)
    app.include_router(sources)
    from lore_library.files_ask import ask_router  # the ask hangs here, one line
    from lore_library.files_compile import compile_router, runs, wiki  # they depend on this module
    from lore_library.files_index import indexes, register_index  # the index hangs here, one line
    from lore_library.files_search import search_router  # the search hangs here, one line

    register_index()
    app.include_router(wiki)
    app.include_router(runs)
    app.include_router(compile_router)
    app.include_router(indexes)
    app.include_router(search_router)
    app.include_router(ask_router)
    from lore_library.files_relations import relations_router  # the relations, one line more

    app.include_router(relations_router)
    from lore_library.files_versions import versions_router  # the versions of a source, one line

    app.include_router(versions_router)
    from lore_library.page.routes import register as register_pages  # the pages (LL-L10a-1)

    register_pages(app)
