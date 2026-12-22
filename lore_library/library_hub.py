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

Archiving a library and restoring it (LL-L2c-2b) moves its directory below ``topics/.archive/``
and back, in the order of llm-wiki: what others left uncommitted is committed first, the directory
is moved, the two logs have their line, the registry is changed, and the index of the root is
written last, from the registry as it ends up. What stopped in between is told by the registry and
the directory disagreeing, and ``LibraryHub.open`` ends it. An index that is not what the registry
makes is written again when the root is opened.
"""

import json
import os
import re
import stat
import threading
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from lore_library import frontmatter, library_index, source_store
from lore_library.clock import today
from lore_library.frontmatter import FrontmatterError
from lore_library.library_disk import (
    CONFIG,
    GITIGNORE,
    INDEX,
    LOG,
    LOG_TITLE,
    LORE,
    OUTPUT,
    RAW,
    RAW_TYPES,
    README,
    README_TEXT,
    STATE,
    WIKI,
    WIKI_DIRECTORIES,
    WIKI_ID,
    DiskLibrary,
    _chain,
    _directory,
    _exists,
    _instant,
    _is_directory,
    _load,
    _write,
    log_entry,
    read_log,
    refuse_through_link,
    valid_name,
    write_message,
)
from lore_library.library_git import LibraryError, LibraryGit, refuse_inside_repository, utc_now

REGISTRY = "wikis.json"
TOPICS = "topics"
ARCHIVED = ".archive"
HUB = "hub"  # the name the registry keeps for the root itself
DEFAULT = "<HUB>"  # what llm-wiki looks for when no wiki is named
HUB_ENTRY = {"path": DEFAULT, "description": "Global knowledge base"}
FILES = (REGISTRY, INDEX, LOG)
STATUSES = ("active", "archived", "all")
UPDATED = re.compile(r"^Last updated: .*$", re.MULTILINE)  # the line of the index that is a date


def _is_file(parent, name):
    try:
        return stat.S_ISREG(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False


def _there_or_below(parent, path, check):
    """``check`` of a path of several levels: a level of it being a file counts as the path not
    being there, as ``os.stat`` refuses to look behind one with ``NotADirectoryError``."""
    try:
        return check(parent, path)
    except NotADirectoryError:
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


def _registry_maybe(root):
    """What ``wikis.json`` below ``root`` says while a root that holds no library is being made
    whole: blank when there is none yet. A root that holds ``topics/`` alone is one of those; one
    that holds anything else is a mistake of the configuration, as ``_kind`` says."""
    if _exists(root, REGISTRY):
        return _read_registry(root)
    others = [name for name in os.listdir(root) if not name.startswith(".") and name != TOPICS]
    if others or not _is_directory(root, TOPICS):
        _kind(root)
    return _blank()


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


def _nested(path):
    """Whether ``path`` stands in a repository of another, which the first phase does not adopt:
    refused as ``invalid-library``, before anything of the library is changed."""
    try:
        refuse_inside_repository(path)
    except LibraryError as error:
        raise LibraryError("invalid-library", f"{path} belongs to another repository ({error})") from None


def _unprepared(holder):
    """What a directory that is to be adopted lacks of the layout llm-wiki checks: the three files
    of a library, ``raw/`` and its five type directories, ``wiki/`` and its four category
    directories, ``output/``, and the index of each of them."""
    files = [
        CONFIG,
        INDEX,
        LOG,
        f"{RAW}/{INDEX}",
        f"{WIKI}/{INDEX}",
        f"{OUTPUT}/{INDEX}",
        *(f"{RAW}/{kind}/{INDEX}" for kind in RAW_TYPES),
        *(f"{WIKI}/{kind}/{INDEX}" for kind in WIKI_DIRECTORIES),
    ]
    directories = [
        RAW,
        WIKI,
        OUTPUT,
        *(f"{RAW}/{kind}" for kind in RAW_TYPES),
        *(f"{WIKI}/{kind}" for kind in WIKI_DIRECTORIES),
    ]
    return sorted(
        [path for path in files if not _there_or_below(holder, path, _is_file)]
        + [path for path in directories if not _there_or_below(holder, path, _is_directory)]
    )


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


def _titles_in(text):
    """Of an index of the root: the title cell of each row, by the start of the row, which names the
    library and the link of its entry. A pipe in a cell is escaped there, so ``" | "`` is a cell's
    end and none of its content."""
    titles = {}
    for line in text.split("\n"):
        if line.startswith("| ["):
            head, _, cells = line[2:].partition(" | ")  # from ``[``, the name of the library
            titles[head] = cells.split(" | ")[0]
    return titles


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
        handed over: ``sync`` of the library, then the steps that are still to do. An index of the
        root that is not what the registry makes is written again. Nothing else is written or made.
        Whatever the first of these fails with ends the opening: the root is not handed over, with
        the reason of the failure and which library it is about.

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
        # ``_registry_maybe``: a root whose first library was refused before it was made whole
        # holds ``topics/`` and no registry yet, and lists nothing rather than being misconfigured.
        found, warnings = _present(self._root, _registry_maybe(self._root), status)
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

    def archived_revision(self, name):
        """The revision of the archived library ``name``: the number of commits of its repository,
        the same count ``DiskLibrary.revision()`` gives, read by one Git process alone (LL-204).

        The library is not opened: one library is held by one object in the service, and opening
        would also end a write that did not. ``None`` when Git cannot count (no repository, no
        commit), as a listing of it said before.
        """
        git = LibraryGit(self.path / _place(name, archived=True))
        try:
            return int(git.run("rev-list", "--count", "HEAD").strip())
        except (LibraryError, ValueError):
            return None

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

    def adopt(self, *, name):
        """The library of llm-wiki at ``topics/<name>``, adopted (LL-L2e): it keeps every file it
        holds, byte for byte, and is a library of LoreLibrary afterwards. It is returned open.

        Its directory becomes the repository of a library: one it did not have, or one without a
        commit, is begun here and its content is committed once (``init: <name>``, the line
        ``adopt | adopted by LoreLibrary`` included); a repository with commits is kept as it is,
        its local configuration gaining ``maintenance.auto=false`` and ``gc.auto=0``, and whatever
        Kover left uncommitted stays uncommitted — a change of Kover's to a file the adoption
        itself commits (``config.md``, ``log.md``, ``.gitignore``) is refused, such a commit
        taking it in otherwise, and the adoption is asked for again once it is committed.
        ``.gitignore`` of such a repository gains
        ``.lore/`` in one commit of that file alone when it does not ignore it. A ``.git`` that is
        not a directory, a library of another repository, is refused: the first phase adopts
        libraries that stand alone. The identity of the library is the ``wiki_id`` of its
        ``config.md``, or the ``id`` its entry in the registry names, or a fresh UUID: where one of
        the two is missing it is filled with the other, ``config.md`` being changed in one commit
        (``identity``); two that differ are refused. The entry in ``wikis.json``, the line in the
        log of the root and the index of the root are written last.

        ``invalid-library``: the name cannot name a library, the directory is not there, it is not
        laid out as llm-wiki lays a wiki out (the detail says what is missing, and to run
        ``llm-wiki lint --fix`` first), its ``config.md`` cannot be read, it belongs to another
        repository, or its two ids differ or one of them is malformed. Every one of these is told
        before anything of the library or of the root is changed, as are the two checks the
        opening of the library would make besides: a repository above it, and the form of the
        ``wiki_id`` of its ``config.md``. ``library-exists``: a library is registered under the
        name already. The entry in ``wikis.json``, the line in the log of the root and the index
        of the root are written last, once the library stands open: an adoption that stops leaves
        the registry as it was.
        """
        if not valid_name(name):
            raise LibraryError("invalid-library", "a name is lower-case letters, digits and hyphens")
        with self._lock:
            data = _registry_maybe(self._root)
            place = _place(name, False)
            holder = _there(os.dup(self._root), place)
            if holder is None:
                raise LibraryError("invalid-library", f"{place} is not there to adopt")
            try:
                missing = _unprepared(holder)
                fields = _fields(holder)
                linked = _exists(holder, ".git") and not _is_directory(holder, ".git")
            finally:
                os.close(holder)
            if missing:
                raise LibraryError(
                    "invalid-library",
                    f"{place} is not laid out as llm-wiki lays a wiki out: "
                    f"{', '.join(sorted(missing))} is missing; run llm-wiki lint --fix first",
                )
            if fields is None:
                raise LibraryError("invalid-library", f"{place}: {CONFIG} cannot be read")
            if linked:
                raise LibraryError(
                    "invalid-library",
                    f"{place}: its .git is not a directory, so the library belongs to another "
                    "repository, which the first phase does not adopt",
                )
            # The checks that the opening of the library would make at the end are made here, so
            # that a refusal leaves the directory and the registry as they are.
            _nested((self.path / place).absolute().parent)
            entry = data["wikis"].get(name)
            declared = str(entry.get("id")) if entry and entry.get("id") else None
            found = fields.get("wiki_id")
            if found and not WIKI_ID.fullmatch(str(found)):
                raise LibraryError("invalid-library", f"{CONFIG} names {found}, no id a library can have")
            if declared is not None and not WIKI_ID.fullmatch(declared):
                detail = f"{REGISTRY} names {declared}, no id a library can have"
                raise LibraryError("invalid-library", detail)
            if declared is not None and found == declared:
                # both names say the same library: it was adopted already
                raise LibraryError("library-exists", f"a library named {name} is registered already")
            if declared is not None and found:
                detail = f"{CONFIG} names library {found}, {REGISTRY} names {declared}"
                raise LibraryError("invalid-library", detail)
            path = self.path / place
            if not _exists(self._root, REGISTRY):
                self._complete()  # a root that held nothing yet, as ``create`` makes it whole
            self._readied(path, name)
            identity = self._identified(path, entry, fields)
            library = DiskLibrary.open(path, clock=self.clock)
            try:
                self._enroll(name, fields, identity)
            except BaseException:
                library.close()
                raise
            return library

    def _identified(self, path, entry, fields):
        """The id the adopted library is known by, with ``config.md`` holding it: the one it names
        when it does, else the one the registry entry names when there is one and it is well
        formed, else a fresh UUID; the entry of the registry is answered for by ``_enroll``. Where
        ``config.md`` named none it is changed, and the line ``identity`` is added to ``log.md``:
        one commit of the two files, which starts from the commit the work tree is at, and which a
        work tree that is not clean does not stand in the way of, Kover's changes being left for
        ``sync`` — unless they are on these two files themselves, which the commit would take in:
        the adoption is refused, and Kover commits them first."""
        declared = str(entry.get("id")) if entry and entry.get("id") else None
        found = fields.get("wiki_id")
        if found and declared and found != declared:
            detail = f"{CONFIG} names library {found}, {REGISTRY} names {declared}"
            raise LibraryError("invalid-library", detail)
        if found:
            return str(found)
        if declared is not None and not WIKI_ID.fullmatch(declared):
            raise LibraryError("invalid-library", f"{REGISTRY} names {declared}, no id a library can have")
        identity = declared or str(uuid4())
        summary = f"assigned stable wiki identity {identity}"
        git = LibraryGit(path, self.clock)
        previous = self._untouched(git, (CONFIG, LOG))
        try:
            text = (path / CONFIG).read_bytes().decode("utf-8")
            if "\r\n" in text:
                # ``frontmatter.replace`` reads lines apart at the line feed alone: a front matter
                # written with the line feeds of Windows would not be known for one, and another
                # would be written before it. Nothing is changed instead.
                detail = (
                    f"{CONFIG} of {path.name} is written with the line feeds of Windows; "
                    "the identity cannot be written into it as it is"
                )
                raise LibraryError("invalid-library", detail)
            changed = frontmatter.replace(text, {"wiki_id": identity})
            (path / CONFIG).write_bytes(changed.encode("utf-8"))
            log = path / LOG
            log.write_bytes(
                log.read_bytes() + log_entry(today(), "identity", summary, previous).encode("utf-8")
            )
        except (UnicodeDecodeError, FrontmatterError, OSError):
            detail = f"{CONFIG} or {LOG} of {path.name} cannot be read"
            raise LibraryError("invalid-library", detail) from None
        git.commit(write_message("identity", summary, str(uuid4())), [CONFIG, LOG], _instant(self.clock))
        return identity

    def _untouched(self, git, paths):
        """The commit the next commit of the adoption starts from, ``paths`` being unmodified in
        the work tree: whatever Kover left uncommitted stays out of the commits of the adoption.
        A change to one of ``paths`` is refused, for a commit that names the path would take the
        change in; Kover commits it, and the adoption is asked for again."""
        listing = git.run("status", "--porcelain", "--", *[str(path) for path in paths])
        if listing.strip():
            detail = (
                f"{', '.join(str(path) for path in paths)} carries changes that are not committed; "
                "a commit of the adoption would take them in. Commit them first, then ask again"
            )
            raise LibraryError("invalid-library", detail)
        return git.head()

    def _readied(self, path, name):
        """Make the directory the repository of a library: its own configuration carries
        ``maintenance.auto=false`` and ``gc.auto=0``. A repository with commits keeps its history
        and its uncommitted changes; a repository without a commit, and a directory that was no
        repository, gets its content committed once, the line ``adopt`` included, as ``init:``."""
        git = LibraryGit(path, self.clock)
        begun = (path / ".git").is_dir()
        if begun:
            git.run("config", "maintenance.auto", "false")
            git.run("config", "gc.auto", "0")
            if git.command(["rev-parse", "--verify", "--quiet", "HEAD"], check=False).returncode == 0:
                self._ignore_state(path, git)
                return
        else:
            git.init()
            git.run("config", "maintenance.auto", "false")
            git.run("config", "gc.auto", "0")
        for directory in (LORE, STATE):
            (path / directory).mkdir(exist_ok=True)
        self._starters(path)
        entry = log_entry(today(), "adopt", "adopted by LoreLibrary")
        log = path / LOG
        log.write_bytes(log.read_bytes() + entry.encode("utf-8"))
        if git.commit_all(f"init: {name}", _instant(self.clock)) is None:
            raise LibraryError("invalid-library", f"nothing was committed for {name}")

    def _starters(self, path):
        """``.gitignore`` and ``README.md`` of a library that is begun: written when there is none,
        kept as it is when Kover wrote one, and gained ``.lore/`` when ``.gitignore`` ignores it
        not. The bytes of one that Kover wrote are kept as they are: only ``.lore/`` is appended."""
        ignore = path / ".gitignore"
        if not ignore.exists():
            ignore.write_bytes(GITIGNORE)
        else:
            data = ignore.read_bytes()
            if not any(
                line.strip().rstrip("/") == ".lore" for line in data.decode("utf-8", "replace").splitlines()
            ):
                ignore.write_bytes(data + (b"" if data.endswith(b"\n") else b"\n") + b".lore/\n")
        readme = path / README
        if not readme.exists():
            readme.write_bytes(README_TEXT.format(name=path.name).encode("utf-8"))

    def _ignore_state(self, path, git):
        """``.gitignore`` of a repository with commits: it gains ``.lore/``, in one commit of that
        file alone, when it does not ignore it already. The bytes are kept as they are; a change
        of Kover's to the file is not committed, the adoption being refused instead."""
        ignore = path / ".gitignore"
        data = ignore.read_bytes() if ignore.exists() else None
        if data is not None and any(
            line.strip().rstrip("/") == ".lore" for line in data.decode("utf-8", "replace").splitlines()
        ):
            return
        self._untouched(git, (".gitignore",))
        added = GITIGNORE if data is None else data + (b"" if data.endswith(b"\n") else b"\n") + b".lore/\n"
        ignore.write_bytes(added)
        message = write_message("adopt", "ignore .lore/", str(uuid4()))
        git.commit(message, [".gitignore"], _instant(self.clock))

    def _enroll(self, name, fields, identity):
        """Write down the adopted library: its entry in ``wikis.json`` (kept when there was one, an
        ``id`` it lacked being added), the line in the log of the root and the index of the root,
        in that order."""
        data = _read_registry(self._root)
        data["default"] = DEFAULT  # as llm-wiki's checker wants both of these
        data["wikis"].setdefault(HUB, dict(HUB_ENTRY))
        entry = data["wikis"].setdefault(name, {})
        entry.setdefault("path", _place(name, False))
        entry.setdefault("id", identity)
        entry.setdefault("description", str(fields.get("description") or fields.get("title") or ""))
        entry.setdefault("status", "active")
        _write(self._root, REGISTRY, _registry_bytes(data))
        self._append_log("adopt", f"adopted topic {name}")
        self._write_index()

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
        _write(self._root, INDEX, self._index())

    def _index(self, written=None):
        """The index of the root as the registry makes it now. A library in use whose directory is not
        there has for its title its name spelled as a title, its ``config.md`` being nowhere to be
        read: with ``written`` (the index as it is), it is titled as that titles it instead, so that
        its being gone alone does not make the index differ from what is there."""
        rows, archived = _rows(self._root, _read_registry(self._root))
        if written is not None:
            titles = _titles_in(written)
            kept = []
            for name, path, title, description in rows:
                if not _directory_there(self._root, _place(name, False)):
                    head = f"[{library_index._cell(name)}]({library_index._destination(path)})"
                    title = titles.get(head, title)
                kept.append((name, path, title, description))
            rows = kept
        return library_index.hub_index(rows, archived, today()).encode("utf-8")

    def _renew_index(self):
        """Write the index of the root when what is there is not what the registry makes. The date
        of the index is left out of the comparison: it is the day of the last write, not of this
        opening. A registry written and an index not, as when a process stopped between the last
        two steps of an archiving, is set right here. A root that holds nothing yet has no index,
        and none is written: the first library made writes it."""
        written = _load(self._root, INDEX)
        if written is None:
            return
        text = written.decode("utf-8", "replace")
        wanted = self._index(text).decode("utf-8")
        if UPDATED.sub("", text) != UPDATED.sub("", wanted):
            _write(self._root, INDEX, wanted.encode("utf-8"))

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
        commit; its title does not: the title is read from ``config.md``. One exception: when only
        the title is changed and the library has no description, the entry had the title standing
        in for one, as when the library was made; it is given the new title.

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
                had_description = bool(frontmatter.load(frontmatter.split(text)[0]).get("description"))
                changed = frontmatter.replace(text, given).encode("utf-8")
                revision, commit = library.apply({CONFIG: changed}, "config", "updated config")
            if "description" in given:
                self._describe(name, given["description"])
            elif "title" in given and not had_description:
                self._describe(name, given["title"])  # the title stood in for a description: it follows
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

    def archive(self, library_id, *, expected_revision, reason=None, library=None):
        """Move the library in use whose id is ``library_id`` below ``topics/.archive/``; return
        ``(revision, commit)``, those of the commit the step makes in the library.

        In order: what others left uncommitted in the library is committed by ``sync``; the reason,
        when one is given, is written in the entry of the registry (``archive_reason`` alone); the
        directory is moved; the library commits one line of its ``log.md`` (``archive``); the root
        writes the same line in its ``log.md``, changes the entry of the library in the registry
        (``path``, ``status: archived``, ``archived``, with ``archive_reason``) and writes its index
        last. From the first step to the last the lock of the root is held.

        ``expected_revision`` is compared before ``sync``, under the lock of the library: see
        ``update``. ``library`` is the object the service holds for the library in use: given, the
        first step runs on it, under its lock, and it is closed before the directory is moved, so
        that a write going on in the service ends before the library is touched. Without it a
        library is opened where it stands. ``library-archived``: the library is archived already.
        ``library-exists``: ``topics/.archive/<name>`` is there already. ``library-unavailable``:
        the directory of the library is not there. A ``sync`` that fails stops before the directory
        is moved, and leaves the directory and the registry as they were.
        """
        return self._set_aside(library_id, expected_revision, archived=True, reason=reason, library=library)

    def restore(self, library_id, *, expected_revision, library=None):
        """Move the archived library whose id is ``library_id`` back below ``topics/``; return
        ``(revision, commit)``, those of the commit the step makes in the library. The steps are
        those of ``archive``, read from the archive; the entry of the library in the registry ends
        with ``path``, ``status: active`` and ``restored``, without ``archived`` and
        ``archive_reason``. The index of the root is written last.

        ``library`` is what it is for ``archive``. For a restore the service holds no object: a
        library in use is refused before, an archived one was taken out when it was archived.
        ``library-not-found``: no entry names the id. ``library-exists``: ``topics/<name>`` is
        there already, as it is for a library in use that is asked to be restored: it is not
        archived, and there is nothing to take back. ``library-unavailable``: the directory of the
        library is not there below the archive.
        """
        return self._set_aside(library_id, expected_revision, archived=False, library=library)

    def _set_aside(self, library_id, expected_revision, *, archived, reason=None, library=None):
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
            if library is None:
                with self._library_at(_place(name, not archived)) as library:
                    with library.locked():
                        _expected(library, expected_revision)
                        library.sync()
            else:
                # The object the service holds: a write going on there ends before this goes on.
                # TODO(主路径外): the path of the object is not checked against the registry.
                with library.locked():
                    _expected(library, expected_revision)
                    library.sync()
                # The library is closed before its directory is moved, and opened again where it is
                # now: the path of a library is fixed when it is opened.
                library.close()
            # The reason is written down before the directory is moved: when the root is opened to
            # end an archiving that stopped, the step that changes the entry reads it there.
            if archived:
                self._note(name, "archive_reason", reason)
            # The library is closed before its directory is moved, and opened again where it is now:
            # the path of a library is fixed when it is opened.
            _shift(self._root, name, archived=archived)
            return self._conclude(name, archived=archived)

    def _conclude(self, name, *, archived):
        """Steps 3 to 6 of archiving (``archived``) or of restoring ``name``, whose directory was
        moved already. The line of the library, the line of the root and the registry are written
        unless the state says they were already: never because a line is there, since a library
        archived, restored and archived again holds the lines of the first time. The index of the
        root is written last, once, from the registry as it ends up.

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
        self._enter(name, archived)  # step 6, before the index
        self._write_index()  # step 5, the last that is written
        return made

    def _entry_of(self, name):
        """The entry of ``name`` in the registry as read now, and the registry that holds it."""
        data = _read_registry(self._root)
        if name not in data["wikis"]:  # taken out of the registry by hand while the library was moved
            raise LibraryError("library-not-found", f"{name} is not registered any more")
        return data, data["wikis"][name]

    def _note(self, name, key, value):
        """Write ``value`` under ``key`` in the entry of ``name``, or take the key out when there is
        none or it is empty, as llm-wiki writes no empty reason; nothing else of the entry and of the
        registry is touched, and nothing is written when the entry says so already."""
        value = value or None
        data, entry = self._entry_of(name)
        if entry.get(key) == value:
            return
        if value is None:
            entry.pop(key, None)
        else:
            entry[key] = value
        _write(self._root, REGISTRY, _registry_bytes(data))

    def _enter(self, name, archived):
        """Step 6: make the entry of ``name`` in the registry that of a library archived (``archived``)
        or restored today, unless it says so already; return whether it was changed. An archiving
        keeps the reason written in the entry before the directory was moved, after the date, where
        llm-wiki writes it. Other keys of the entry are kept."""
        data, entry = self._entry_of(name)
        if _archived(entry) == archived:
            return False
        entry["path"], entry["status"] = _place(name, archived), "archived" if archived else "active"
        if archived:
            reason = entry.pop("archive_reason", None)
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
        alone: nothing can be told from it. Then the index of the root is compared with what the
        registry makes, and written again when it differs.

        That an archiving or a restoring cannot be ended is not passed over: the root is not handed
        over, and the error says which library it is about and where to look."""
        with self._lock:
            for name, entry in _topics(self.registry()).items():
                if not valid_name(name):  # never looked at below the root
                    continue
                in_use, set_aside = _directories(self._root, name)
                said = _archived(entry)  # that it is below the archive, or that it is not
                if in_use == set_aside or set_aside == said:
                    continue  # below both or neither; or just where the registry says it is
                # It was being moved to where its directory is now; the registry was not changed yet.
                try:
                    with self._library_at(_place(name, set_aside)) as library:
                        with library.locked():
                            library.sync()
                    self._conclude(name, archived=set_aside)
                except LibraryError as error:
                    move = "archiving" if set_aside else "restoring"
                    detail = (
                        f"the {move} of the library {name} did not end and cannot be ended now; "
                        f"look at {_place(name, set_aside)} below the root ({error})"
                    )
                    raise LibraryError(error.reason, detail) from error
            self._renew_index()
