"""The library root (LL-L2c-2a): the directory that holds the libraries and registers them.

llm-wiki calls it the hub. Layout below the root directory:

    wikis.json                 the registry of the libraries, as llm-wiki writes it
    _index.md                  the index of the root: the libraries in use, the archived ones counted
    log.md                     what was done to the libraries: created, adopted, archived, restored
    topics/<name>/             a library, a Git repository of its own
    topics/.archive/<name>/    an archived library, moved here

The root is not a Git repository itself and is never inside one, and its path has no symbolic
link. The directory has to exist: it is not made here. Opened empty, or holding dot files only,
it is left as it is, lists nothing, and is made whole by the first library that is created. A
directory that holds something else and is not a library root (one of its three files or
``topics/`` is missing) is a mistake of the configuration: ``hub-misconfigured``, and nothing is
written. A library root is opened whoever made it.

Each of the three files of the root is written to a temporary file beside it and renamed over the
old one. Whatever changes them runs under one lock of the root object, in the process, as the
writes of a library run under its own: two writes at once cannot overwrite each other's
``wikis.json``. Writes from several processes are not coordinated.

A library is found by the name it is registered under, at ``topics/<name>`` (below
``topics/.archive/`` once it is archived), whatever ``path`` in the registry says: no path taken
from the file is opened. The title and the description of a library are read from its
``config.md``; the description in the registry is the one it was registered with.

The helpers that read and write below a descriptor are those of ``library_disk``: a level is
opened at a time, a link is never followed.
"""

import json
import os
import stat
import threading
from pathlib import Path

from lore_library import frontmatter, library_index, source_store
from lore_library.clock import today
from lore_library.frontmatter import FrontmatterError
from lore_library.library_disk import (
    CONFIG,
    INDEX,
    LOG,
    LOG_TITLE,
    DiskLibrary,
    _chain,
    _directory,
    _exists,
    _is_directory,
    _load,
    _write,
    log_entry,
    read_log,
    refuse_through_link,
    valid_name,
)
from lore_library.library_git import LibraryError, refuse_inside_repository, utc_now

REGISTRY = "wikis.json"
TOPICS = "topics"
ARCHIVED = ".archive"
HUB = "hub"  # the name the registry keeps for the root itself
DEFAULT = "<HUB>"  # what llm-wiki looks for when no wiki is named
HUB_ENTRY = {"path": DEFAULT, "description": "Global knowledge base"}
FILES = (REGISTRY, INDEX, LOG)
STATUSES = ("active", "archived", "all")


def _is_file(parent, name):
    try:
        return stat.S_ISREG(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode)
    except FileNotFoundError:
        return False


def _kind(root):
    """``"empty"`` when nothing but dot files is below the root, ``"root"`` when it is laid out as
    a library root. Anything else holds something and is neither: a mistake of the configuration."""
    if not [name for name in os.listdir(root) if not name.startswith(".")]:
        return "empty"
    missing = [name for name in FILES if not _is_file(root, name)]
    if not _is_directory(root, TOPICS):
        missing.append(TOPICS)
    if missing:
        detail = f"the directory is not empty and is not a library root: {', '.join(missing)} is missing"
        raise LibraryError("hub-misconfigured", detail)
    return "root"


def _registry_bytes(data):
    """``wikis.json`` as llm-wiki's ``write_registry`` writes it: indented, no key sorted, keys of
    other alphabets escaped, one line feed at the end."""
    return (json.dumps(data, indent=2) + "\n").encode("utf-8")


def _read_registry(root):
    """What ``wikis.json`` below ``root`` says. A root that holds nothing yet has the registry of
    an empty one, and nothing is written for it."""
    if not _exists(root, REGISTRY):
        _kind(root)
        return _blank()
    try:
        data = json.loads(_load(root, REGISTRY).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise LibraryError("hub-misconfigured", f"{REGISTRY} is not JSON in UTF-8") from None
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("wikis"), dict)
        or not all(isinstance(entry, dict) for entry in data["wikis"].values())
    ):
        detail = f"{REGISTRY} is not a registry: an object whose wikis is an object of entries"
        raise LibraryError("hub-misconfigured", detail)
    return data


def _blank():
    """The registry of a library root that holds no library: what the registry of llm-wiki starts
    with."""
    return {"default": DEFAULT, "wikis": {HUB: dict(HUB_ENTRY)}, "local_wikis": []}


def _topics(data):
    """The registered libraries by name, in the order they are listed; the entry of the root
    itself is left out."""
    return {name: entry for name, entry in sorted(data["wikis"].items()) if name != HUB}


def _archived(entry):
    return entry.get("status") == "archived"


def _place(name, archived):
    """Where the library ``name`` is, below the root."""
    return f"{TOPICS}/{ARCHIVED}/{name}" if archived else f"{TOPICS}/{name}"


def _there(root, path):
    """Descriptor of the directory at ``path`` below ``root``, which is consumed; None when a level
    of it is not there."""
    try:
        return _chain(root, *path.split("/"))
    except LibraryError as error:
        if error.reason == "path-missing":
            return None
        raise


def _fields(holder):
    """The front matter of the ``config.md`` of the directory ``holder`` stands for, or None when
    there is none that can be read."""
    data = _load(holder, CONFIG)
    if data is None:
        return None
    try:
        head, _ = frontmatter.split(data.decode("utf-8"))
        return frontmatter.load(head)
    except (UnicodeDecodeError, FrontmatterError):
        return None


def _present(root, data, status):
    """Of the libraries in ``data`` that ``status`` selects: the ones whose directory is there and
    whose ``config.md`` can be read, by name, with ``(entry, archived, title, description)``. And a
    warning for each one selected that is registered and yet is not there to be listed."""
    wanted = {"active": False, "archived": True}.get(status)
    found, warnings = {}, []
    for name, entry in _topics(data).items():
        archived = _archived(entry)
        if wanted is not None and archived != wanted:
            continue
        place = _place(name, archived)
        holder = _there(os.dup(root), place)
        if holder is None:
            warnings.append(f"{place} is registered, but its directory is not there")
            continue
        try:
            fields = _fields(holder)
        finally:
            os.close(holder)
        if fields is None:
            warnings.append(f"{place} is registered, but its {CONFIG} cannot be read")
            continue
        description = fields.get("description", entry.get("description", ""))
        found[name] = (entry, archived, fields.get("title") or name, description)
    return found, warnings


# ---- the library root ----------------------------------------------------------------------


class LibraryHub:
    """One library root directory. Reads see the files as they are; whatever changes the three
    files of the root is one step under the lock of this object."""

    def __init__(self, path, root, clock):
        self.path = Path(path)
        self._root = root  # descriptor of the directory itself: no link replaces it later
        self.clock = clock
        self._lock = threading.RLock()

    def __enter__(self):
        return self

    def __exit__(self, *_exception):
        self.close()

    def close(self):
        if self._root is not None:
            os.close(self._root)
            self._root = None

    @classmethod
    def open(cls, path, *, clock=None):
        """The library root at ``path``: a directory that is there, outside every repository, reached
        through no symbolic link, and empty or laid out as a library root. This is the check the
        service makes before it starts; nothing is written or made here.

        ``hub-unavailable``: there is no such directory. ``library-inside-repository``: the root is
        a repository or is below the top level of one. ``hub-misconfigured``: it holds something
        and is not a library root, or its ``wikis.json`` cannot be read as one.
        """
        path = Path(path).absolute()
        refuse_through_link(path)
        try:
            root = os.open(path, source_store.DIR_FLAGS)
        except OSError as error:
            if os.path.islink(path):
                raise LibraryError("symbolic-link", str(path)) from None
            detail = f"{path} is not a directory that can be opened: {error.strerror}"
            raise LibraryError("hub-unavailable", detail) from None
        try:
            refuse_inside_repository(path)
            _kind(root)  # empty, or laid out as a library root: nothing in between
            _read_registry(root)  # a registry that cannot be read is refused before anything is asked of it
        except BaseException:
            os.close(root)
            raise
        return cls(path, root, clock or utc_now)

    # -- reads -------------------------------------------------------------------------

    def registry(self):
        """What ``wikis.json`` says now, the whole of it. It is read again each time: whoever else
        edits the file is not waited for."""
        with self._lock:
            return _read_registry(self._root)

    def entry(self, library_id):
        """The name and the registry entry of the library in use whose id is ``library_id``.

        ``library-not-found`` when no entry names it, ``library-archived`` when the one that does is
        archived: it is not opened, not to read only; it has to be restored first.
        """
        with self._lock:
            return self._registered(library_id)

    def _registered(self, library_id):
        for name, entry in _topics(_read_registry(self._root)).items():
            if entry.get("id") == library_id:
                if _archived(entry):
                    raise LibraryError(
                        "library-archived", f"{_place(name, True)} is archived; restore it first"
                    )
                return name, entry
        raise LibraryError("library-not-found", str(library_id))

    def libraries(self, status="active"):
        """The registered libraries whose directory is there, by name, and one warning for each one
        selected that is registered and yet is not.

        ``status`` is ``active`` (the default), ``archived`` or ``all``. A library is listed with
        its id, name, title, description, path below the root and status.
        """
        if status not in STATUSES:
            raise ValueError(f"status is one of {', '.join(STATUSES)}: {status!r}")
        with self._lock:
            return self._listed(status)

    def _listed(self, status):
        found, warnings = _present(self._root, _read_registry(self._root), status)
        records = [
            {
                "id": entry.get("id"),
                "name": name,
                "title": title,
                "description": description,
                "path": _place(name, archived),
                "status": "archived" if archived else "active",
            }
            for name, (entry, archived, title, description) in found.items()
        ]
        return records, warnings

    def open_library(self, library_id):
        """The library in use whose id is ``library_id``, open. The caller closes it.

        A write of the library that did not end is completed or undone first, as ``DiskLibrary.open``
        does. The library is refused with ``not-a-library`` when its ``config.md`` names no
        well-formed ``wiki_id``, or names another library than the registry does: the message says
        both.
        """
        with self._lock:
            name, entry = self._registered(library_id)
            library = DiskLibrary.open(self.path / _place(name, False), clock=self.clock)
            try:
                found = library.config()["wiki_id"]
                if found != entry.get("id"):
                    detail = f"{REGISTRY} names library {entry.get('id')}, {CONFIG} names {found}"
                    raise LibraryError("not-a-library", detail)
            except BaseException:
                library.close()
                raise
            return library

    def log(self):
        """Every entry of the ``log.md`` of the root, oldest first, as ``read_log`` gives them."""
        with self._lock:
            data = _load(self._root, LOG)
        return read_log(data.decode("utf-8")) if data is not None else []

    # -- writes ------------------------------------------------------------------------

    def create(self, *, name, title=None, description=None, scope=None):
        """A new library named ``name`` below ``topics/``: made by ``DiskLibrary.create``, then
        registered in ``wikis.json``, in ``log.md`` and in the index of the root. It is returned
        open.

        ``invalid-library``: the name cannot name a library. ``library-exists``: a library is
        registered under the name, or its directory is there already. A root that held nothing is
        made a library root first, without libraries: it is never left holding a ``topics/`` and
        no registry, whether or not the library is made.
        """
        if not valid_name(name):
            raise LibraryError("invalid-library", "a name is lower-case letters, digits and hyphens")
        with self._lock:
            if name in _topics(_read_registry(self._root)):
                raise LibraryError("library-exists", f"a library named {name} is registered already")
            if not _exists(self._root, REGISTRY):
                self._complete()
            topics = _directory(self._root, TOPICS)
            try:
                if _exists(topics, name):
                    raise LibraryError("library-exists", f"{TOPICS}/{name} is there already")
            finally:
                os.close(topics)
            library = DiskLibrary.create(
                self.path / TOPICS / name,
                name=name,
                title=title,
                description=description,
                scope=scope,
                clock=self.clock,
            )
            try:
                self._register(library)
            except BaseException:
                library.close()
                raise
            return library

    def _complete(self):
        """Write what a root that holds nothing yet lacks: ``topics/`` and the three files, as those
        of a library root without libraries."""
        os.close(_directory(self._root, TOPICS, create=True))
        _write(self._root, REGISTRY, _registry_bytes(_blank()))
        _write(self._root, LOG, f"{LOG_TITLE}\n".encode())
        _write(self._root, INDEX, library_index.hub_index([], 0, today()).encode("utf-8"))

    def _register(self, library):
        """Write down a library that was made: in the registry, in ``log.md`` and in the index."""
        config = library.config()
        name = library.path.name
        data = _read_registry(self._root)
        data["default"] = DEFAULT  # as llm-wiki's checker wants both of these
        data["wikis"].setdefault(HUB, dict(HUB_ENTRY))
        data["wikis"][name] = {
            "path": f"{TOPICS}/{name}",
            "id": config["wiki_id"],
            "description": config["description"] or config["title"],
            "status": "active",
        }
        _write(self._root, REGISTRY, _registry_bytes(data))
        self._append_log("init", f"created topic {name}")
        self._write_index()

    def _append_log(self, operation, description):
        data = _load(self._root, LOG)
        text = data.decode("utf-8") if data is not None else f"{LOG_TITLE}\n"
        _write(self._root, LOG, (text + log_entry(today(), operation, description)).encode("utf-8"))

    def _write_index(self):
        """The index of the root, from the registry as it is now."""
        records, _ = self._listed("all")
        in_use = [
            (record["name"], record["title"], record["description"])
            for record in records
            if record["status"] == "active"
        ]
        archived = sum(record["status"] == "archived" for record in records)
        _write(self._root, INDEX, library_index.hub_index(in_use, archived, today()).encode("utf-8"))

    def update(self, library, *, expected_revision, title=None, description=None):
        """Change the title, the description or both of ``library``; return ``(revision, commit)``.

        It is one commit of the library (``config``): ``config.md`` with the two fields replaced and
        nothing else of it touched, and the indexes that follow from them, that of the library and
        that of the root. ``schema.md`` is Kover's and is not touched. The registry does not
        change.

        ``expected_revision`` is the revision the caller saw. It is compared before ``sync``
        commits what others left, and compared, ``sync`` and the write run under the lock of the
        library without a gap: ``stale-revision`` when it is not the revision of the library now.
        """
        wanted = (("title", title), ("description", description))
        given = {key: value for key, value in wanted if value is not None}
        if not given or not all(isinstance(value, str) for value in given.values()):
            raise LibraryError("invalid-library", "a title or a description is text; give at least one")
        with self._lock:  # outside the lock of the library, as every step that takes both does
            self._registered(library.config()["wiki_id"])  # an archived library is not written to
            with library.locked():
                if library.revision() != expected_revision:
                    detail = f"the library is at revision {library.revision()}, not {expected_revision}"
                    raise LibraryError("stale-revision", detail)
                library.sync()
                # What ``sync`` committed is what the work tree holds now, and Git gives it back
                # without a path being opened: as the library itself reads, no link is followed.
                text = library.git.content(library.git.head(), CONFIG).decode("utf-8")
                changed = frontmatter.replace(text, given).encode("utf-8")
                revision, commit = library.apply({CONFIG: changed}, "config", "updated config")
            self._write_index()
        return revision, commit
