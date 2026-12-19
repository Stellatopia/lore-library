"""A personal library on disk: one directory that is one local Git repository (LL-L2a).

Layout below the library directory:

    library.json            id, name, description, status, revision
    raw/<source id>/
        original            the bytes as uploaded; never changed
        source.json         filename, format, version, byte_size, line_count, sha256, created_at
    wiki/<NN>-<slug>.md     article bodies
    wiki/_articles.json     per article: filename, title, citations, unverified, created_at, sha256
    log.md                  one line per successful write: time, operation, commit
    .gitignore              ignores .lore/
    .lore/                  state of a write that is under way; never committed

A successful write is one commit: ``create``, ``ingest`` or ``publish``. A write that fails leaves
the files, the index and the history as they were; the objects Git stored for it stay unreferenced
in ``.git/objects`` until Git prunes them. When the commit of a failed write may exist after all,
nothing is undone. The line of ``log.md`` is appended once its commit exists, so the newest line is
part of the next commit. Originals and articles carry no front matter: a line number is the line
number of the file itself.

Every path below the library is opened one level at a time without following a symbolic link, as
``lore_library.source_store`` does. Listings skip ``.git`` and the dot directories of this module.
Writes of one instance are serialized; writes from several processes are not coordinated. A write
ended by a crash leaves its directories behind, and later writes are refused until they are removed.
"""

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import threading
from contextlib import contextmanager, suppress
from datetime import UTC
from pathlib import Path
from uuid import uuid4

from lore_library import source_store
from lore_library.knowledge.wiki import FILENAME, UUID
from lore_library.library_git import LibraryError, LibraryGit, refuse_inside_repository, utc_now
from lore_library.sources import FORMATS, count_lines

INFO = "library.json"
SOURCE = "source.json"
ORIGINAL = "original"
ARTICLES = "_articles.json"
LOG = "log.md"
GITIGNORE = b".lore/\n"
RAW = "raw"
WIKI = "wiki"
STATE = ".lore"
STAGING = ".staging"  # the next Wiki, complete before it replaces the current one
PREVIOUS = ".previous"  # the withdrawn articles, kept until the commit exists
INFO_FIELDS = {"id", "name", "description", "status", "revision"}
SOURCE_FIELDS = {"filename", "format", "version", "byte_size", "line_count", "sha256", "created_at"}
ARTICLE_FIELDS = {"filename", "title", "citations", "unverified", "created_at", "sha256"}
ARTICLE_INPUT = ("filename", "title", "content", "citations", "unverified")
STATUSES = ("active", "archived")
COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _encoded(value):
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _instant(clock):
    """The time of one write, to the second: Git stores the time of a commit to the second."""
    return clock().astimezone(UTC).replace(microsecond=0)


def _time(instant):
    """The time as the files name it: UTC in ISO 8601 with ``Z``, the text Git reports for the commit."""
    return instant.isoformat().replace("+00:00", "Z")


def _count(value):
    return type(value) is int and value >= 0


def _uncertain(error):
    """Whether the commit of a write may exist although the write failed: then nothing is undone."""
    return isinstance(error, LibraryError) and error.reason == "commit-outcome-unknown"


# ---- paths: one level at a time, never through a link --------------------------------


def _exists(parent, name):
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def _directory(parent, name, *, create=False):
    """Descriptor of the directory ``name`` below ``parent``; a link or anything else is refused."""
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
    try:
        return os.open(name, source_store.DIR_FLAGS, dir_fd=parent)
    except OSError:
        if _exists(parent, name):
            raise LibraryError("not-a-directory", name) from None
        raise LibraryError("path-missing", name) from None


def _chain(parent, *names, create=False):
    """Like ``_directory`` for several levels; ``parent`` is consumed."""
    for name in names:
        following = _directory(parent, name, create=create)
        os.close(parent)
        parent = following
    return parent


def _read(parent, name):
    """Bytes of the regular file ``name`` below ``parent``."""
    try:
        descriptor = os.open(name, source_store.FILE_FLAGS, dir_fd=parent)
    except OSError:
        if _exists(parent, name):
            raise LibraryError("not-a-regular-file", name) from None
        raise LibraryError("path-missing", name) from None
    with open(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise LibraryError("not-a-regular-file", name)
        return handle.read()


def _write(parent, name, data):
    """Make the regular file ``name`` below ``parent`` hold exactly ``data``; readers see old or new."""
    temporary = f".{secrets.token_hex(8)}.part"
    descriptor = os.open(temporary, source_store.TEMP_FLAGS, 0o600, dir_fd=parent)
    try:
        with open(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
        os.fsync(parent)
    except BaseException:
        with suppress(OSError):
            os.unlink(temporary, dir_fd=parent)
        raise


def _entries(parent):
    """Names below ``parent`` without ``.git`` and the dot entries of this module; a link is refused."""
    names = []
    for name in sorted(os.listdir(parent)):
        if name.startswith("."):
            continue
        if stat.S_ISLNK(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode):
            raise LibraryError("symbolic-link", name)
        names.append(name)
    return names


def _component(name):
    """One fixed name below a directory of the library: one component, never ``.`` or ``..``."""
    return isinstance(name, str) and COMPONENT.fullmatch(name) is not None


# ---- the library ------------------------------------------------------------------


class DiskLibrary:
    """One library directory. Reads see the files as they are; each write is one commit."""

    def __init__(self, path, root, git, clock):
        self.path = Path(path)
        self._root = root  # descriptor of the directory itself: no link replaces it later
        self.git = git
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
    def create(cls, path, *, name, description=None, clock=None):
        """A new library at ``path``: its directory, its repository, ``library.json`` and one commit."""
        path = Path(path)
        if not isinstance(name, str) or not name.strip():
            raise LibraryError("invalid-library", "a name is required")
        if description is not None and not isinstance(description, str):
            raise LibraryError("invalid-library", "the description is text or absent")
        refuse_inside_repository(path.absolute().parent)
        try:
            path.mkdir(mode=0o700)  # nothing is replaced: the directory must not exist
        except OSError as exc:
            raise LibraryError("library-not-created", f"{path}: {exc.strerror}") from None
        git = LibraryGit(path, clock)
        instant = _instant(git.clock)
        info = {
            "id": str(uuid4()),
            "name": name,
            "description": description,
            "status": "active",
            "revision": 1,
        }
        try:
            git.init()
            root = os.open(path, source_store.DIR_FLAGS)
            try:
                _write(root, INFO, _encoded(info))
                _write(root, ".gitignore", GITIGNORE)
                _write(root, LOG, b"")
                for directory in (RAW, WIKI, STATE):
                    os.close(_directory(root, directory, create=True))
            finally:
                os.close(root)
            commit = git.commit(f"create: {name}", [INFO, ".gitignore", LOG], instant)
        except BaseException:
            shutil.rmtree(path, ignore_errors=True)  # created by this call, and nothing else
            raise
        library = cls.open(path, clock=clock)
        library._append(instant, "create", commit)
        return library

    @classmethod
    def open(cls, path, *, clock=None):
        """The library at ``path``: a repository of its own, outside every other repository."""
        path = Path(path)
        refuse_inside_repository(path.absolute().parent)
        try:
            root = os.open(path, source_store.DIR_FLAGS)
        except OSError:
            message = f"{path} is not a directory that can be opened without following a link"
            raise LibraryError("library-unavailable", message) from None
        try:
            if not stat.S_ISDIR(os.stat(".git", dir_fd=root, follow_symlinks=False).st_mode):
                raise LibraryError("not-a-library-repository", ".git is not a directory")
            git = LibraryGit(path, clock)
            git.assert_toplevel()
            library = cls(path, root, git, clock or utc_now)
            library._info()
        except OSError as exc:
            os.close(root)
            raise LibraryError("not-a-library-repository", f".git: {exc.strerror}") from None
        except BaseException:
            os.close(root)
            raise
        return library

    # -- reads -------------------------------------------------------------------------

    def _info(self):
        info = json.loads(_read(self._root, INFO))
        valid = (
            isinstance(info, dict)
            and set(info) == INFO_FIELDS
            and isinstance(info["id"], str)
            and re.fullmatch(UUID, info["id"])
            and isinstance(info["name"], str)
            and bool(info["name"].strip())
            and (info["description"] is None or isinstance(info["description"], str))
            and info["status"] in STATUSES
            and type(info["revision"]) is int
            and info["revision"] >= 1
        )
        if not valid:
            raise LibraryError("not-a-library", INFO)
        return info

    def info(self):
        """``library.json``: id, name, description, status and revision."""
        with self._lock:
            return self._info()

    def _record(self, raw, source_id):
        directory = _directory(raw, source_id)
        try:
            record = json.loads(_read(directory, SOURCE))
        finally:
            os.close(directory)
        if not isinstance(record, dict) or set(record) != SOURCE_FIELDS:
            raise LibraryError("not-a-source", f"{RAW}/{source_id}/{SOURCE}")
        return record

    def sources(self):
        """The record of every original, oldest first."""
        with self._lock:
            raw = _chain(os.dup(self._root), RAW)
            try:
                records = [(source_id, self._record(raw, source_id)) for source_id in _entries(raw)]
            finally:
                os.close(raw)
        return [record for _, record in sorted(records, key=lambda item: (item[1]["created_at"], item[0]))]

    def source(self, source_id):
        """The exact bytes of one original; refused when they no longer match size and digest."""
        with self._lock:
            raw = _chain(os.dup(self._root), RAW)
            try:
                known = _component(source_id) and _exists(raw, source_id)
                record = self._record(raw, source_id) if known else None
            finally:
                os.close(raw)
            if record is None:
                raise LibraryError("source-not-found", str(source_id))
            try:
                data = source_store.SourceStore(self.path / RAW).read(source_id, ORIGINAL)
            except source_store.Problem:
                raise LibraryError("source-unavailable", source_id) from None
            if len(data) != record["byte_size"] or hashlib.sha256(data).hexdigest() != record["sha256"]:
                raise LibraryError("source-integrity-failure", source_id)  # no changed bytes leave
            return data

    def articles(self):
        """``_articles.json``: the metadata of every article of the current Wiki, by filename."""
        with self._lock:
            wiki = _chain(os.dup(self._root), WIKI)
            try:
                stored = json.loads(_read(wiki, ARTICLES)) if _exists(wiki, ARTICLES) else []
            finally:
                os.close(wiki)
        valid = isinstance(stored, list) and all(
            isinstance(article, dict)
            and set(article) == ARTICLE_FIELDS
            and isinstance(article["filename"], str)
            and FILENAME.fullmatch(article["filename"])
            and all(_count(article[key]) for key in ("citations", "unverified"))
            for article in stored
        )
        if not valid:
            raise LibraryError("not-a-wiki", f"{WIKI}/{ARTICLES}")
        return stored

    def article(self, filename):
        """The body of one article of the current Wiki."""
        with self._lock:
            wiki = _chain(os.dup(self._root), WIKI)
            try:
                if not _component(filename) or not _exists(wiki, filename):
                    raise LibraryError("article-not-found", str(filename))
                return _read(wiki, filename).decode("utf-8")
            finally:
                os.close(wiki)

    def history(self):
        """Every commit, newest first: its id, time, operation and summary."""
        with self._lock:
            return [
                {"commit": commit, "time": time, "operation": operation, "summary": summary}
                for commit, time, subject in self.git.log()
                for operation, _, summary in [subject.partition(": ")]
            ]

    def wiki_at(self, revision):
        """The Wiki as stored in ``revision``: article bodies by filename and the metadata of that time."""
        with self._lock:
            stored = self.git.files(revision, WIKI)
            names = [path.removeprefix(f"{WIKI}/") for path in stored]
            bodies = {
                name: self.git.content(revision, path).decode("utf-8")
                for path, name in zip(stored, names, strict=True)
                if FILENAME.fullmatch(name)
            }
            metadata = b"[]"
            if ARTICLES in names:
                metadata = self.git.content(revision, f"{WIKI}/{ARTICLES}")
        return {"articles": bodies, "metadata": json.loads(metadata)}

    def log(self):
        """``log.md``, one record per line: time, operation and commit of every successful write."""
        with self._lock:
            lines = _read(self._root, LOG).decode("utf-8").splitlines()
        records = []
        for line in lines:
            _, time, operation, commit, *rest = line.split(" ")
            if line[:2] != "- " or rest or not re.fullmatch(r"[0-9a-f]{40}", commit):
                raise LibraryError("not-a-log", LOG)
            records.append({"time": time, "operation": operation, "commit": commit})
        return records

    # -- writes ------------------------------------------------------------------------

    @contextmanager
    def _writing(self):
        """What a write needs: the lock of the instance, the proofs of the repository, a restore point."""
        with self._lock:
            self.git.assert_toplevel()
            self._refuse_unfinished()
            index, restore = self.path / ".git" / "index", self.path / STATE / f"index.{secrets.token_hex(8)}"
            if index.exists():
                shutil.copyfile(index, restore)
            try:
                yield
            except OSError as error:
                self._restore_index(index, restore)
                raise LibraryError("io-failure", error.strerror or str(error)) from None
            except BaseException as error:
                if not _uncertain(error):  # the index belongs to the commit that may exist
                    self._restore_index(index, restore)
                raise
            finally:
                restore.unlink(missing_ok=True)

    @staticmethod
    def _restore_index(index, restore):
        """The index is a file of this repository alone: its earlier bytes restore it exactly."""
        if restore.exists():
            shutil.copyfile(restore, index)
        else:
            index.unlink(missing_ok=True)

    def _refuse_unfinished(self):
        """A write ended by a crash leaves its directories behind; no later write continues on top."""
        wiki = _chain(os.dup(self._root), WIKI)
        try:
            unfinished = [f"{WIKI}/{name}" for name in (STAGING, PREVIOUS) if _exists(wiki, name)]
        finally:
            os.close(wiki)
        state = _chain(os.dup(self._root), STATE)
        try:
            unfinished += [f"{STATE}/{name}" for name in os.listdir(state) if name.startswith("index.")]
        finally:
            os.close(state)
        if unfinished:
            raise LibraryError("unfinished-write", f"{', '.join(unfinished)} exist(s) from an earlier write")

    def _append(self, instant, operation, commit):
        """Add the line of one successful write to ``log.md``."""
        line = f"- {_time(instant)} {operation} {commit}\n".encode()
        descriptor = os.open(
            LOG,
            os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=self._root,
        )
        try:
            os.write(descriptor, line)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _commit(self, before, instant, paths, message):
        """Count the write in ``library.json`` and commit it together with ``paths``."""
        _write(self._root, INFO, _encoded({**before, "revision": before["revision"] + 1}))
        return self.git.commit(message, [INFO, *paths], instant)

    def ingest(self, filename, data, *, source_id=None):
        """Store one original and its record in one commit; return the record (``source.json``)."""
        source_id = str(uuid4()) if source_id is None else str(source_id)
        suffix = "."
        if isinstance(filename, str) and "." in filename:
            suffix = "." + filename.rsplit(".", 1)[1].lower()
        if not _component(source_id):
            raise LibraryError("invalid-source-id", source_id)
        if not isinstance(data, bytes) or suffix not in FORMATS:
            raise LibraryError("invalid-source", f"a .md, .csv or .jsonl file is required: {filename!r}")
        instant = _instant(self.clock)
        record = {
            "filename": filename,
            "format": FORMATS[suffix],
            "version": 1,
            "byte_size": len(data),
            "line_count": count_lines(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "created_at": _time(instant),
        }
        with self._writing():
            raw = _chain(os.dup(self._root), RAW)
            try:
                if _exists(raw, source_id):
                    raise LibraryError("source-exists", source_id)  # an original is never replaced
            finally:
                os.close(raw)
            before, replaced = self._info(), False
            try:
                try:
                    source_store.SourceStore(self.path / RAW).publish(source_id, ORIGINAL, data)
                except source_store.Problem:
                    raise LibraryError("source-not-stored", source_id) from None
                directory = _chain(os.dup(self._root), RAW, source_id)
                try:
                    _write(directory, SOURCE, _encoded(record))
                finally:
                    os.close(directory)
                replaced = True
                commit = self._commit(before, instant, [f"{RAW}/{source_id}"], f"ingest: {filename}")
            except BaseException as error:
                if not _uncertain(error):  # the commit may exist after all: its files stay
                    shutil.rmtree(self.path / RAW / source_id, ignore_errors=True)  # made by this write
                    if replaced:
                        _write(self._root, INFO, _encoded(before))
                raise
        self._append(instant, "ingest", commit)
        return record

    def publish(self, articles, verify=None):
        """Replace the whole Wiki with ``articles`` in one commit; return the new ``_articles.json``.

        ``articles`` holds one mapping per article: ``filename``, ``title``, ``content``, ``citations``
        and ``unverified``. The bodies are written to ``wiki/.staging`` first. ``verify`` then receives
        that directory and rejects the publication by raising. Only afterwards are the staged files
        moved into place, ``_articles.json`` written and the commit made.
        """
        entries = _articles(articles)
        instant = _instant(self.clock)
        with self._writing():
            wiki = _chain(os.dup(self._root), WIKI)
            try:
                metadata = self._replace_wiki(wiki, entries, instant, verify)
            finally:
                os.close(wiki)
        self._append(instant, "publish", metadata.pop("commit"))
        return metadata["articles"]

    def _replace_wiki(self, wiki, entries, instant, verify):
        before = self._info()
        earlier = _read(wiki, ARTICLES) if _exists(wiki, ARTICLES) else None
        staged, withdrawn, replaced = [], [], False
        staging = previous = None
        commit, uncertain = None, False
        try:
            staging = _directory(wiki, STAGING, create=True)
            for entry in entries:
                _write(staging, entry["filename"], entry["content"].encode("utf-8"))
            if verify is not None:
                verify(self.path / WIKI / STAGING)
            articles = [
                {
                    "filename": entry["filename"],
                    "title": entry["title"],
                    "citations": entry["citations"],
                    "unverified": entry["unverified"],
                    "created_at": _time(instant),
                    "sha256": hashlib.sha256(entry["content"].encode("utf-8")).hexdigest(),
                }
                for entry in entries
            ]
            previous = _directory(wiki, PREVIOUS, create=True)
            for name in _entries(wiki):  # the current articles leave; anything else stays
                if FILENAME.fullmatch(name):
                    if not stat.S_ISREG(os.stat(name, dir_fd=wiki, follow_symlinks=False).st_mode):
                        raise LibraryError("not-a-regular-file", f"{WIKI}/{name}")
                    os.rename(name, name, src_dir_fd=wiki, dst_dir_fd=previous)
                    withdrawn.append(name)
            for entry in entries:
                os.rename(entry["filename"], entry["filename"], src_dir_fd=staging, dst_dir_fd=wiki)
                staged.append(entry["filename"])
            os.fsync(wiki)
            _write(wiki, ARTICLES, _encoded(articles))
            replaced = True
            paths = sorted({f"{WIKI}/{name}" for name in (*withdrawn, *staged, ARTICLES)})
            commit = self._commit(before, instant, paths, f"publish: {len(entries)} article(s)")
        except BaseException as error:
            uncertain = _uncertain(error)  # the commit may exist after all: nothing of it is undone
            if not uncertain:
                for name in staged:  # the library returns to what it was, step by step
                    with suppress(OSError):
                        os.unlink(name, dir_fd=wiki)
                for name in withdrawn:
                    with suppress(OSError):
                        os.rename(name, name, src_dir_fd=previous, dst_dir_fd=wiki)
                if replaced:
                    if earlier is None:
                        with suppress(OSError):
                            os.unlink(ARTICLES, dir_fd=wiki)
                    else:
                        _write(wiki, ARTICLES, earlier)
                    _write(self._root, INFO, _encoded(before))
            raise
        finally:
            if previous is not None:
                os.close(previous)
                # Once the commit exists the withdrawn articles are gone. After a failure the
                # directory is empty, and what could not be moved back stays there for recovery.
                if commit is not None or uncertain:
                    shutil.rmtree(self.path / WIKI / PREVIOUS, ignore_errors=True)
                else:
                    with suppress(OSError):
                        os.rmdir(PREVIOUS, dir_fd=wiki)
            if staging is not None:
                os.close(staging)
                shutil.rmtree(self.path / WIKI / STAGING, ignore_errors=True)  # empty after the moves
        return {"articles": articles, "commit": commit}


def _articles(articles):
    """The articles of one publication, complete and in file order."""
    entries, seen = [], set()
    for article in articles:
        valid = (
            isinstance(article, dict)
            and set(ARTICLE_INPUT) <= set(article)
            and isinstance(article["filename"], str)
            and FILENAME.fullmatch(article["filename"])
            and article["filename"] not in seen
            and isinstance(article["title"], str)
            and bool(article["title"].strip())
            and isinstance(article["content"], str)
            and _count(article["citations"])
            and _count(article["unverified"])
        )
        if not valid:
            found = article.get("filename") if isinstance(article, dict) else article
            raise LibraryError("invalid-article", repr(found))
        seen.add(article["filename"])
        entries.append({key: article[key] for key in ARTICLE_INPUT})
    return sorted(entries, key=lambda entry: entry["filename"])
