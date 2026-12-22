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
from the file is opened. A name that cannot name a library is not looked at at all, whatever it
says: with ``..`` in it, it would name a directory outside the root. It is not listed, a warning
says so, and the library is not found by its id.

The title of a library is read from its ``config.md``; its description is the one of its entry in
the registry, and changes with the description of the library. The index of the root is the text
llm-wiki writes for the same registry: every library registered and not archived has a row, whether
or not its directory is there.

The helpers that read and write below a descriptor are those of ``library_disk``: a level is
opened at a time, a link is never followed.

Archiving a library and restoring it (LL-L2c-2b) moves its directory below ``topics/.archive/`` and
back, in the order of llm-wiki, with the registry changed last. What stopped in between is told by
the registry and the directory disagreeing, and ``LibraryHub.open`` ends it.
"""

import json
import os
import stat
import threading
from contextlib import contextmanager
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
    """As llm-wiki reads an entry: archived by its status, or by a path below the archive."""
    return entry.get("status") == "archived" or str(entry.get("path") or "").startswith(
        f"{TOPICS}/{ARCHIVED}/"
    )


def _place(name, archived):
    """Where the library ``name`` is, below the root."""
    return f"{TOPICS}/{ARCHIVED}/{name}" if archived else f"{TOPICS}/{name}"


def _spelled(name):
    """The name of a library as a title, as llm-wiki spells it when ``config.md`` names none."""
    return name.replace("-", " ").title()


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


def _at(root, place):
    """``(fields, gone)`` for the library at ``place`` below ``root``: the front matter of its
    ``config.md``, or None when there is none that can be read, and whether its directory is not
    there. Nothing outside the root is opened: ``place`` is made here from a name that can name a
    library."""
    holder = _there(os.dup(root), place)
    if holder is None:
        return None, True
    try:
        return _fields(holder), False
    finally:
        os.close(holder)


def _directory_there(root, place):
    """Whether a directory is at ``place`` below ``root``, a link not followed."""
    holder = _there(os.dup(root), place)
    if holder is None:
        return False
    os.close(holder)
    return True


def _directories(root, name):
    """``(in_use, set_aside)``: whether the directory of the library ``name`` is below ``topics/`` and
    below ``topics/.archive/``. Nothing else is taken for its directory being there."""
    return tuple(_directory_there(root, _place(name, archived)) for archived in (False, True))


def _occupied(root, place):
    """Whether anything at all is at ``place`` below ``root``, a link not followed."""
    holder = _there(os.dup(root), place.rsplit("/", 1)[0])
    if holder is None:
        return False
    try:
        return _exists(holder, place.rsplit("/", 1)[-1])
    finally:
        os.close(holder)


def _shift(root, name, *, archived):
    """Move the directory of the library ``name`` below the archive, or back from there.
    ``topics/.archive/`` is made when it is not there yet."""
    in_use, below = (name,), (ARCHIVED, name)  # below ``topics/``
    leaving, arriving = (in_use, below) if archived else (below, in_use)
    topics = _directory(root, TOPICS)
    try:
        target = _chain(os.dup(topics), *arriving[:-1], create=True)
        try:
            source = _chain(os.dup(topics), *leaving[:-1])
            try:
                os.rename(name, name, src_dir_fd=source, dst_dir_fd=target)
                os.fsync(source)
                os.fsync(target)
            finally:
                os.close(source)
        finally:
            os.close(target)
    finally:
        os.close(topics)


def _last_turn(records, name):
    """The description of the newest of the entries of ``records`` that archive or restore
    ``name``, or None when there is none. It is as ``read_log`` gives it: without the commit the
    write started from."""
    turns = {f"{verb} topic {name}" for verb in ("archived", "restored")}
    found = [
        record["description"]
        for record in records
        if record["operation"] == "archive" and record["description"] in turns
    ]
    return found[-1] if found else None


def _present(root, data, status):
    """Of the libraries in ``data`` that ``status`` selects: the ones whose directory is there and
    whose ``config.md`` can be read, by name, with ``(entry, archived, title, description)``. And a
    warning for each one selected that is registered and yet is not there to be listed: a name
    that cannot name a library, a directory that is not there, a ``config.md`` that cannot be read."""
    wanted = {"active": False, "archived": True}.get(status)
    found, warnings = {}, []
    for name, entry in _topics(data).items():
        archived = _archived(entry)
        if wanted is not None and archived != wanted:
            continue
        place = _place(name, archived)
        if not valid_name(name):  # ``..`` in it would name a directory outside the root
            warnings.append(f"{name!r} is registered, but it is not a name a library can have")
            continue
        fields, gone = _at(root, place)
        if fields is None:
            missing = "its directory is not there" if gone else f"its {CONFIG} cannot be read"
            warnings.append(f"{place} is registered, but {missing}")
            continue
        found[name] = (entry, archived, _titled(fields, name), str(entry.get("description") or ""))
    return found, warnings


def _titled(fields, name):
    """The title of a library whose ``config.md`` holds ``fields``, or the name spelled as a title
    when it names none: as llm-wiki's ``topic_title`` does."""
    return str(fields.get("title") or "").strip() or _spelled(name)


def _rows(root, data):
    """What the index of the root lists, as llm-wiki's ``write_hub_index`` reads the registry
    ``data``: ``(name, path, title, description)`` for every library in use, by name, and how many
    are archived. Both are counted from the registry alone. ``path`` is the one of the entry."""
    rows, archived = [], 0
    for name, entry in _topics(data).items():
        if not valid_name(name):  # never looked at below the root
            continue
        if _archived(entry):
            archived += 1
            continue
        fields, _ = _at(root, _place(name, False))
        rows.append(
            (
                name,
                str(entry.get("path") or f"{TOPICS}/{name}"),
                _titled(fields, name) if fields is not None else _spelled(name),
                str(entry.get("description") or ""),
            )
        )
    return rows, archived


# ---- the library root ----------------------------------------------------------------------


def _expected(library, expected_revision):
    """Refuse with ``stale-revision`` unless the library is at the revision the caller saw."""
    if library.revision() != expected_revision:
        detail = f"the library is at revision {library.revision()}, not {expected_revision}"
        raise LibraryError("stale-revision", detail)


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
        service makes before it starts.

        A library whose archiving or restoring did not end is ended here, before the root is
        handed over: ``sync`` of the library, then the steps that are still to do. Nothing else is
        written or made. Whatever that fails with ends the opening: the root is not handed over.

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
        hub = cls(path, root, clock or utc_now)
        try:
            hub._settle()
        except BaseException:
            hub.close()
            raise
        return hub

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

    def _named_by(self, library_id):
        """``(name, entry)`` of the library whose id is ``library_id``, in use or archived. A name
        that cannot name a library is passed over: with ``..`` in it, it would be opened outside
        the root."""
        for name, entry in _topics(_read_registry(self._root)).items():
            if valid_name(name) and entry.get("id") == library_id:
                return name, entry
        raise LibraryError("library-not-found", str(library_id))

    def _registered(self, library_id):
        """``(name, entry)`` of the library in use whose id is ``library_id``."""
        name, entry = self._named_by(library_id)
        if _archived(entry):
            raise LibraryError("library-archived", f"{_place(name, True)} is archived; restore it first")
        return name, entry

    def libraries(self, status="active"):
        """The registered libraries whose directory is there, by name, and one warning for each one
        selected that is registered and yet is not.

        ``status`` is ``active`` (the default), ``archived`` or ``all``. A library is listed with
        its id, name, title, description, path below the root and status. The title is the one of
        its ``config.md``; the description is the one of its entry in the registry.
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
        """The index of the root, from the registry as it is now: what llm-wiki writes for it."""
        rows, archived = _rows(self._root, _read_registry(self._root))
        _write(self._root, INDEX, library_index.hub_index(rows, archived, today()).encode("utf-8"))

    def _describe(self, name, description):
        """Write the description of the entry of ``name`` in the registry: the index of the root reads
        it there. Nothing else of the registry is touched."""
        data = _read_registry(self._root)
        if name not in data["wikis"]:  # taken out of the registry by hand while the library was written
            raise LibraryError("library-not-found", f"{name} is not registered any more")
        data["wikis"][name]["description"] = description
        _write(self._root, REGISTRY, _registry_bytes(data))

    def update(self, library, *, expected_revision, title=None, description=None):
        """Change the title, the description or both of ``library``; return ``(revision, commit)``.

        It is one commit of the library (``config``): ``config.md`` with the two fields replaced and
        nothing else of it touched, and the indexes that follow from them, that of the library and
        that of the root. ``schema.md`` is Kover's and is not touched. The description of the entry
        of the library in the registry changes with the description of the library, after the
        commit; its title does not: the title is read from ``config.md``.

        ``expected_revision`` is the revision the caller saw. It is compared before ``sync``
        commits what others left, and compared, ``sync`` and the write run under the lock of the
        library without a gap: ``stale-revision`` when it is not the revision of the library now.
        """
        wanted = (("title", title), ("description", description))
        given = {key: value for key, value in wanted if value is not None}
        if not given or not all(isinstance(value, str) for value in given.values()):
            raise LibraryError("invalid-library", "a title or a description is text; give at least one")
        with self._lock:  # outside the lock of the library, as every step that takes both does
            name, _ = self._registered(library.config()["wiki_id"])  # an archived library is not written to
            with library.locked():
                _expected(library, expected_revision)
                library.sync()
                # What ``sync`` committed is what the work tree holds now, and Git gives it back
                # without a path being opened: as the library itself reads, no link is followed.
                text = library.git.content(library.git.head(), CONFIG).decode("utf-8")
                changed = frontmatter.replace(text, given).encode("utf-8")
                revision, commit = library.apply({CONFIG: changed}, "config", "updated config")
            if "description" in given:
                self._describe(name, given["description"])
            self._write_index()
        return revision, commit

    # -- archive and restore --------------------------------------------------------------

    @contextmanager
    def _library_at(self, place):
        """The library at ``place`` below the root, open; closed on leaving. Archived or not: this is
        not the door of ``open_library``, which an archived library does not pass."""
        library = DiskLibrary.open(self.path / place, clock=self.clock)
        try:
            yield library
        finally:
            library.close()

    def archive(self, library_id, *, expected_revision, reason=None):
        """Move the library in use whose id is ``library_id`` below ``topics/.archive/``; return
        ``(revision, commit)``, those of the commit the step makes in the library.

        In order: what others left uncommitted in the library is committed by ``sync``; the
        directory is moved; the library commits one line of its ``log.md`` (``archive``); the root
        writes the same line in its ``log.md``, its index, and the entry of the library in the
        registry, last: ``path``, ``status: archived``, ``archived``, and ``archive_reason`` when a
        reason is given. From the first step to the last the lock of the root is held.

        ``expected_revision`` is compared before ``sync``, under the lock of the library: see
        ``update``. ``library-archived``: the library is archived already. ``library-exists``:
        ``topics/.archive/<name>`` is there already. ``library-unavailable``: the directory of the
        library is not there. A ``sync`` that fails stops before the directory is moved, and leaves
        the directory and the registry as they were.
        """
        return self._set_aside(library_id, expected_revision, archived=True, reason=reason)

    def restore(self, library_id, *, expected_revision):
        """Move the archived library whose id is ``library_id`` back below ``topics/``; return
        ``(revision, commit)``, those of the commit the step makes in the library. The steps are
        those of ``archive``, read from the archive; the entry of the library in the registry ends
        with ``path``, ``status: active`` and ``restored``, without ``archived`` and
        ``archive_reason``.

        ``library-exists``: ``topics/<name>`` is there already. ``library-unavailable``: the
        directory of the library is not there below the archive.
        """
        return self._set_aside(library_id, expected_revision, archived=False)

    def _set_aside(self, library_id, expected_revision, *, archived, reason=None):
        """Steps 1 to 6 of archiving (``archived``) or of restoring the library whose id is
        ``library_id``, under the lock of the root from the first to the last."""
        with self._lock:  # outside the lock of the library, as every step that takes both does
            # Restoring reads the entry itself: ``_registered`` refuses an archived library, the only
            # one there is to restore.
            found = self._registered if archived else self._named_by
            name, _ = found(library_id)
            arriving = _place(name, archived)
            if _occupied(self._root, arriving):
                raise LibraryError("library-exists", f"{arriving} is there already")
            with self._library_at(_place(name, not archived)) as library:
                with library.locked():
                    _expected(library, expected_revision)
                    library.sync()
            # The library is closed before its directory is moved, and opened again where it is now:
            # the path of a library is fixed when it is opened.
            _shift(self._root, name, archived=archived)
            return self._conclude(name, archived=archived, reason=reason)

    def _conclude(self, name, *, archived, reason=None):
        """Steps 3 to 6 of archiving (``archived``) or of restoring ``name``, whose directory was
        moved already. The line of the library, the line of the root and the registry are written
        unless the state says they were already: never because a line is there, since a library
        archived, restored and archived again holds the lines of the first time. The index is written
        again whatever the state, and once more when the registry changed after it: the index of the
        root is what the registry makes, as after ``create`` and ``update``.

        Returns what the commit of the library gave, or None when that commit had been made already.
        """
        line = f"{'archived' if archived else 'restored'} topic {name}"
        made = None
        with self._library_at(_place(name, archived)) as library:
            with library.locked():
                if _last_turn(library.log(), name) != line:
                    made = library.apply({}, "archive", line)
        if _last_turn(self.log(), name) != line:
            self._append_log("archive", line)
        self._write_index()  # step 5
        if self._enter(name, archived, reason):  # step 6, after it
            self._write_index()
        return made

    def _enter(self, name, archived, reason):
        """Step 6: make the entry of ``name`` in the registry that of a library archived (``archived``)
        or restored today, unless it says so already; return whether it was changed. Other keys of
        the entry are kept."""
        data = _read_registry(self._root)
        if name not in data["wikis"]:  # taken out of the registry by hand while the library was moved
            raise LibraryError("library-not-found", f"{name} is not registered any more")
        entry = data["wikis"][name]
        if _archived(entry) == archived:
            return False
        entry["path"], entry["status"] = _place(name, archived), "archived" if archived else "active"
        if archived:
            entry["archived"] = str(today())
            if reason:
                entry["archive_reason"] = reason
        else:
            for key in ("archived", "archive_reason"):
                entry.pop(key, None)
            entry["restored"] = str(today())
        _write(self._root, REGISTRY, _registry_bytes(data))
        return True

    def _settle(self):
        """What the root checks when it is opened: a library that the registry says is in use and whose
        directory is below the archive was not done being archived, one that it says is archived and
        whose directory is below ``topics/`` was not done being restored. Both are ended here: what
        Kover may have changed in the moved directory is committed by ``sync`` first, then the steps
        that are still to do. A library whose directory is not there, or that is below both, is left
        alone: nothing can be told from it."""
        with self._lock:
            for name, entry in _topics(self.registry()).items():
                if not valid_name(name):  # never looked at below the root
                    continue
                in_use, set_aside = _directories(self._root, name)
                said = _archived(entry)  # that it is below the archive, or that it is not
                if in_use == set_aside or set_aside == said:
                    continue  # below both or neither; or just where the registry says it is
                # It was being moved to where its directory is now; the registry was not changed yet.
                with self._library_at(_place(name, set_aside)) as library:
                    with library.locked():
                        library.sync()
                self._conclude(name, archived=set_aside)
