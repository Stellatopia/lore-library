"""A personal library on disk (LL-L2a, LL-L2c-1): one directory laid out the way llm-wiki lays out a
wiki, and one local Git repository.

Layout below the library directory:

    _index.md               the index of the library: statistics, navigation, categories, last writes
    README.md               a few lines for whoever opens the directory
    config.md               title, description, created, wiki_id: the identity of the library
    schema.md               the vocabulary of the library; written once, when the library is created
    log.md                  one entry per write, in the format of llm-wiki
    raw/<type>/<date>-<slug>.md
                            a source: front matter, an empty line, the body
    raw/_index.md, raw/<type>/_index.md
    wiki/<category>/<slug>.md
                            an article: front matter, an empty line, the body
    wiki/_index.md, wiki/<category>/_index.md
    output/_index.md        nothing is written to output/ in the first phase
    inbox/.processed/       nothing is written to inbox/ in the first phase
    lore/                   the files of LoreLibrary itself: originals of PDF and HTML uploads,
                        their position maps
    .obsidian/              three settings files, as the init of llm-wiki makes them
    .gitignore              ignores .lore/ and all but the three settings files
    .lore/                  the state of a write that is under way; never committed

The line number of a raw file or of an article counts from the first line of its body: the front
matter and the empty line after it are not part of it.

Every write that is committed goes through one of two methods. ``apply(changes, operation,
summary)`` writes what the library itself produced: it needs a clean work tree, holds the new
content below ``.lore/staging`` until it is checked, swaps it in and commits the named paths once.
``sync()`` commits what Kover or another agent left uncommitted, and of their files changes only
what no longer holds: the body digest and the line count of a raw file whose body was changed, and
the indexes. A failed ``apply`` leaves the files, the index, the history and the objects as they
were. A failed ``sync`` leaves every file as it found them. When the commit of a write may exist
after all, nothing is undone. The line of ``log.md`` is written before the commit and is part of it.

A write that ends by a crash is undone, or completed, the next time the library is opened: by what
``.lore/manifest.json`` says about it. ``.lore/`` holds something only while a write is under way.

Every path below the library is opened one level at a time without following a symbolic link, as
``lore_library.source_store`` does. Writes of one instance are serialized; writes from several
processes are not coordinated. No level above the library is a symbolic link: every directory from
the root of the file system down to the parent of the library is opened as a directory without
following a link, before a library is created or opened and again before each write, because some
steps of a write and the reading of a file name the library by its path.
"""

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import threading
import unicodedata
from collections.abc import Mapping
from contextlib import contextmanager, suppress
from datetime import UTC
from pathlib import Path
from uuid import uuid4

from lore_library import frontmatter, library_index, source_store
from lore_library.citations import RawSource, split_lines
from lore_library.clock import today
from lore_library.frontmatter import FrontmatterError
from lore_library.library_git import LibraryError, LibraryGit, refuse_inside_repository, utc_now
from lore_library.source_view import PageMap, SourceFileError, make_raw_source
from lore_library.sources import count_lines

INDEX = "_index.md"
LOG = "log.md"
CONFIG = "config.md"
SCHEMA = "schema.md"
README = "README.md"
STATE = ".lore"
MANIFEST = "manifest.json"
OBJECTS = "objects.txt"
INDEX_BACKUP = "index.backup"
STAGING = "staging"
PREVIOUS = "previous"
RAW = "raw"
WIKI = "wiki"
LORE = "lore"
OUTPUT = "output"
AREAS = (RAW, WIKI, LORE, OUTPUT)
ROOT_FILES = (CONFIG, SCHEMA, README)
RAW_TYPES = ("articles", "papers", "repos", "notes", "data")
UPLOAD_FORMATS = {".md": "md", ".pdf": "pdf", ".html": "html", ".csv": "csv", ".jsonl": "jsonl"}
WIKI_DIRECTORIES = ("concepts", "topics", "references", "theses")  # theses/ is left to Kover
ARTICLE_CATEGORIES = WIKI_DIRECTORIES[:3]
GITIGNORE = (
    b"\n".join(
        [
            b".lore/",
            b".DS_Store",
            b".obsidian/*",
            b"!.obsidian/app.json",
            b"!.obsidian/appearance.json",
            b"!.obsidian/graph.json",
        ]
    )
    + b"\n"
)
TRAILER = "LoreLibrary-Write: "
LOG_TITLE = "# Wiki Activity Log"
LOG_ENTRY = re.compile(r"^## \[(\d{4}-\d{2}-\d{2})\] ([a-z-]+) \| (.*)$")
LOG_PREVIOUS = re.compile(r"; previous ([0-9a-f]{40})$")
LIBRARY_NAME = re.compile(r"[a-z][a-z0-9-]{0,39}")
WIKI_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,127}")  # as llm-wiki checks it
OBJECT = re.compile(r"[0-9a-f]{38}")  # a loose object below its directory of two digits
TEMPORARY = re.compile(r"\.[0-9a-f]{16}\.part")  # what ``_write`` writes a file to before it is moved
RAW_NAME = 60  # characters of the whole name of a raw file
SUMMARY = 200  # characters of the summary of a source
UPLOAD_TYPES = {"md": "articles", "pdf": "papers", "html": "articles", "csv": "data", "jsonl": "data"}

# The three settings that the init of llm-wiki makes below .obsidian/ (d60674f,
# claude-plugin/commands/wiki.md, lines 47 to 78), as they are given there. The command of
# llm-wiki writes none of them: the agent that follows the instructions of init does.
OBSIDIAN = {
    "app.json": (
        b"{\n"
        b'  "showFrontmatter": true,\n'
        b'  "alwaysUpdateLinks": true,\n'
        b'  "newLinkFormat": "relative",\n'
        b'  "useMarkdownLinks": false\n'
        b"}\n"
    ),
    "appearance.json": b'{\n  "accentColor": ""\n}\n',
    "graph.json": (
        b"{\n"
        b'  "collapse-filter": false,\n'
        b'  "search": "",\n'
        b'  "showTags": true,\n'
        b'  "showAttachments": false,\n'
        b'  "showOrphans": true,\n'
        b'  "collapse-color-groups": false,\n'
        b'  "collapse-display": false,\n'
        b'  "showArrow": true,\n'
        b'  "textFadeMultiplier": 0,\n'
        b'  "nodeSizeMultiplier": 1,\n'
        b'  "lineSizeMultiplier": 1\n'
        b"}\n"
    ),
}
END_OF_SCHEMA = """## LoreLibrary Relations

LoreLibrary writes the relations of an article into the `lore_relations` field of its front matter.
The types and verbs below are the ones it uses most; add to them here as the library needs.

### Entity types

- `organization`: a company, a department or any other body that acts as one.
- `person`: a human being.
- `product`: something an organization offers or builds.
- `policy`: a rule, a regulation or a practice that says what is to be done.
- `document`: a text of its own, such as a contract or a report.
- `metric`: a quantity that is measured and reported.
- `event`: something that happened at a point in time.
- `place`: a location.

### Relation verbs

- `part-of`: the first entity belongs to the second.
- `applies-to`: a policy governs the second entity.
- `governs`: a rule or a body decides over the second entity.
- `reports`: an organization publishes a document or a metric.
- `located-in`: an entity is at a place.
- `held-in`: an event takes place at a point in time.
- `produces`: an organization makes a product.
- `contradicts`: two statements cannot both hold.
- `supersedes`: the first entity replaces the second.
- `relates-to`: none of the others fits.
"""
README_TEXT = """# {name}

This library is managed by LoreLibrary.

- `lore/` holds the files of LoreLibrary itself, `.lore/` the state of a write that is under way.
  Leave both alone.
- To check the library run `llm-wiki lint --fail-on critical`. The two extra warnings come from
  these two directories.
- Do not edit `_index.md` or fields whose name starts with `lore_`: the library writes them, and
  the next write replaces what was changed.
"""


def _instant(clock):
    """The time of one write, to the second: Git stores the time of a commit to the second."""
    return clock().astimezone(UTC).replace(microsecond=0)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _source_identity(fields, body):
    """The id a raw file is known by: the digest its front matter names, else that of its body."""
    return fields.get("lore_sha256", _digest(body.encode("utf-8")))


# ---- the text of log.md and of a commit ----------------------------------------------------


def log_entry(date, operation, description, previous=None):
    """One entry of ``log.md`` as it is appended: an empty line, then the entry. ``previous`` is the
    commit the write started from; the first write of a library has none."""
    entry = f"## [{date}] {operation} | {description}"
    if previous is not None:
        entry += f"; previous {previous}"
    return f"\n{entry}\n"


def read_log(text):
    """Every entry of ``log.md`` in the order written: ``date``, ``operation``, ``description``
    without the commit it ends with, and that commit as ``previous`` (None when the entry names
    none). Any other line is left out, whoever wrote it and whatever it says."""
    records = []
    for line in text.split("\n"):
        found = LOG_ENTRY.fullmatch(line)
        if found:
            date, operation, description = found.groups()
            previous = LOG_PREVIOUS.search(description)
            records.append(
                {
                    "date": date,
                    "operation": operation,
                    "description": description[: previous.start()] if previous else description,
                    "previous": previous[1] if previous else None,
                }
            )
    return records


def write_message(operation, summary, write_id):
    """The message of the commit of one write; ``write_id`` is the id in the manifest of the write."""
    return f"{operation}: {summary}\n\n{TRAILER}{write_id}"


def _generated(path):
    """Whether ``path`` is a file the library writes on its own at every write."""
    return path == LOG or path.rsplit("/", 1)[-1] == INDEX


# ---- a raw file -----------------------------------------------------------------------------

LORE_FIELDS = {"lore_valid_from", "lore_valid_until", "lore_status", "lore_reason"}


def raw_file(filename, data, *, ingested, kind=None, body=None, taken=(), more=None, lore=None):
    """The raw file of one upload: where it goes below ``raw/``, and its bytes.

    ``data`` is the upload as it was. A text upload (md, csv, jsonl) is the body as it is, byte for
    byte; for a PDF the body is the text that was extracted and ``data`` its original bytes.
    ``ingested`` is the day of the upload, ``taken`` the names the directory holds already, ``more``
    fields only a PDF has. ``kind`` is the directory below ``raw/``; by default it follows the
    format of the upload. ``lore`` holds the validity the upload was given (``lore_valid_from``,
    ``lore_valid_until``, ``lore_status``, ``lore_reason``), written into the front matter after the
    ``lore_status`` line; what was not given is not written. A key outside those four is a
    ``ValueError``. Nothing is written here.
    """
    if not isinstance(filename, str) or not isinstance(data, bytes):
        raise ValueError("a file name and bytes are required")
    suffix = "." + filename.rsplit(".", 1)[1].lower() if "." in filename else ""
    if suffix not in UPLOAD_FORMATS:
        raise ValueError(f"a .md, .pdf, .html, .csv or .jsonl file is required: {filename!r}")
    if body is None:
        body = data
    elif not isinstance(body, bytes):
        raise ValueError("the body of the file is bytes")
    if kind is None:
        kind = UPLOAD_TYPES[suffix[1:]]
    elif kind not in RAW_TYPES:
        raise ValueError(f"the type of a source is one of {', '.join(RAW_TYPES)}: {kind!r}")
    title = filename.rsplit(".", 1)[0]
    fields = {
        "title": title,
        "source": f"upload:{filename}",
        "type": kind,
        "ingested": str(ingested),
        "tags": ["upload"],
        "summary": _summary(body, title),
        "lore_filename": filename,
        "lore_format": suffix[1:],
        "lore_sha256": _digest(data),
        "lore_body_sha256": _digest(body),
        "lore_line_count": count_lines(body),
        "lore_status": "current",
    }
    if lore is not None:
        if not LORE_FIELDS >= set(lore):
            raise ValueError(f"the validity of an upload is one of {', '.join(sorted(LORE_FIELDS))}")
        fields.update(lore)
    fields.update(more or {})
    path = f"{RAW}/{kind}/{_raw_name(ingested, title, data, taken)}"
    content = _file(fields, body)
    # Nothing is written here, so the check costs nothing to undo: a front matter that cannot be
    # read back is refused before the upload is staged.
    try:
        frontmatter.load(frontmatter.split(content.decode("utf-8"))[0])
    except (AttributeError, UnicodeDecodeError, FrontmatterError) as error:
        raise LibraryError("invalid-source-file", f"{path}: {error}") from None
    return path, content


def _file(fields, body):
    """A file of the library as it is stored: front matter, an empty line, the body."""
    if isinstance(body, str):
        body = body.encode("utf-8")
    return b"---\n" + frontmatter.dump(fields).encode("utf-8") + b"\n---\n\n" + body


def _raw_name(ingested, title, data, taken):
    """``<date>-<slug>.md``: the slug from the file name, else from the digest of the upload. A name
    that is taken gets ``-2``, ``-3``; the whole name keeps within ``RAW_NAME`` characters."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or f"source-{_digest(data)[:10]}"
    room = RAW_NAME - len(f"{ingested}-.md")  # what is left for the slug
    taken = set(taken)
    if f"{ingested}-{slug[:room]}.md" not in taken:
        return f"{ingested}-{slug[:room]}.md"
    number = 2
    while f"{ingested}-{slug[: room - len(str(number)) - 1]}-{number}.md" in taken:
        number += 1  # the slug gives way to the number, never the date
    return f"{ingested}-{slug[: room - len(str(number)) - 1]}-{number}.md"


def _summary(body, title):
    """The first line of the body that says something, cut at ``SUMMARY`` characters: the front
    matter of the upload and its headings are passed over. ``title`` when nothing is left."""
    lines = body.decode("utf-8", errors="replace").split("\n")
    skipping = lines[:1] == ["---"]  # the front matter of the upload runs to its closing line
    for line in lines[1:] if skipping else lines:
        if skipping:
            skipping = line != "---"
            continue
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            # As ``pdf_extract._clean``: a character YAML cannot read (a control character, a line
            # or paragraph separator) becomes a space, so the front matter reads back.
            clean = "".join(
                " " if unicodedata.category(char) in ("Cc", "Zl", "Zp") else char for char in stripped
            )
            return clean.strip()[:SUMMARY]
    return title


# ---- paths: one level at a time, never through a link --------------------------------


def _exists(parent, name):
    if parent is None:  # a library that was closed: nothing is read, not even by way of cwd
        raise LibraryError("library-closed", name)
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def _is_directory(parent, name):
    """Whether ``name`` below ``parent`` is a directory, a link not followed."""
    try:
        return stat.S_ISDIR(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode)
    except FileNotFoundError:
        return False


def _directory(parent, name, *, create=False):
    """Descriptor of the directory ``name`` below ``parent``, a link or anything else is refused.

    ``parent`` is left as it is, open: whoever holds it closes it. Passing ``os.dup`` of a
    descriptor here leaves that copy open for good.
    """
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
        else:
            os.fsync(parent)  # the entry of the new directory is persisted with the one above it
    try:
        return os.open(name, source_store.DIR_FLAGS, dir_fd=parent)
    except OSError:
        if _exists(parent, name):
            raise LibraryError("not-a-directory", name) from None
        raise LibraryError("path-missing", name) from None


def _chain(parent, *names, create=False):
    """Like ``_directory`` for several levels; ``parent`` is consumed.

    A level that cannot be opened closes the level above it before the error goes on: the callers
    pass ``os.dup`` of a descriptor they keep, and a path whose directory is not there is an
    ordinary outcome (a file that is not there is None), so one left open is leaked many times.
    """
    for name in names:
        if parent is None:  # a library that was closed
            raise LibraryError("library-closed", name)
        try:
            following = _directory(parent, name, create=create)
        except BaseException:
            os.close(parent)
            raise
        os.close(parent)
        parent = following
    return parent


def _read(parent, name):
    """Bytes of the regular file ``name`` below ``parent``."""
    if parent is None:  # a library that was closed
        raise LibraryError("library-closed", name)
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
    if parent is None:  # a library that was closed
        raise LibraryError("library-closed", name)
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


def _documents(parent):
    """The ``.md`` files below ``parent``, by name, without the index of the directory."""
    return [name for name in _entries(parent) if name.endswith(".md") and name != INDEX]


def _holder(root, path, *, create=False):
    """Descriptor of the directory that holds ``path``, a path below ``root``; ``root`` is consumed."""
    return _chain(root, *path.split("/")[:-1], create=create)


def _within(path):
    """The segments of a library-relative path. A path outside ``raw/``, ``wiki/`` or ``lore/``, or
    one that would walk out of the library through ``..``, stands still on ``.`` or carries an
    empty segment, is ``invalid-source-file``: a caller hands a path in, so it is checked here once
    for every read that takes one."""
    parts = path.split("/") if isinstance(path, str) else []
    if len(parts) < 2 or parts[0] not in (RAW, WIKI, LORE) or any(part in ("", ".", "..") for part in parts):
        raise LibraryError("invalid-source-file", str(path))
    return parts


def _load(root, path):
    """Bytes of the file at ``path`` below ``root``, or None when there is none."""
    if root is None:  # a library that was closed: nothing is opened, not even by way of cwd
        raise LibraryError("library-closed", path)
    try:
        holder = _holder(os.dup(root), path)
    except LibraryError as error:
        if error.reason == "path-missing":
            return None
        raise
    name = path.rsplit("/", 1)[-1]
    try:
        return _read(holder, name) if _exists(holder, name) else None
    finally:
        os.close(holder)


def _store(root, path, data):
    """Make the file at ``path`` below ``root`` hold ``data``; the directories on the way are made."""
    if root is None:  # a library that was closed
        raise LibraryError("library-closed", path)
    holder = _holder(os.dup(root), path, create=True)
    try:
        _write(holder, path.rsplit("/", 1)[-1], data)
    finally:
        os.close(holder)


def _remove(root, path):
    """Take the file at ``path`` below ``root`` away; one that is not there is left alone."""
    try:
        holder = _holder(os.dup(root), path)
    except LibraryError as error:
        if error.reason == "path-missing":
            return
        raise
    try:
        os.unlink(path.rsplit("/", 1)[-1], dir_fd=holder)
        os.fsync(holder)
    except FileNotFoundError:
        pass
    finally:
        os.close(holder)


def _loose_objects(git_directory):
    """Names of the loose objects of the repository: the two digits of the directory, then 38."""
    found = set()
    objects = git_directory / "objects"
    for shard in objects.iterdir() if objects.is_dir() else ():
        if re.fullmatch(r"[0-9a-f]{2}", shard.name) and shard.is_dir():
            found.update(shard.name + name for name in os.listdir(shard) if OBJECT.fullmatch(name))
    return found


def refuse_through_link(path):
    """Refuse ``path`` while one of the levels above it is a symbolic link.

    Every directory from the root of the file system down to the parent of ``path`` is opened as a
    directory without following a link. ``path`` itself is not touched. A level that is not there is
    reported as missing, one that is not a directory as such.
    """
    absolute = Path(path).absolute()
    parent = os.open(absolute.anchor, source_store.DIR_FLAGS)
    try:
        for name in absolute.parts[1:-1]:
            try:
                following = os.open(name, source_store.DIR_FLAGS, dir_fd=parent)
            except OSError:
                if _exists(parent, name) and stat.S_ISLNK(
                    os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode
                ):
                    raise LibraryError("symbolic-link", name) from None
                if _exists(parent, name):
                    raise LibraryError("not-a-directory", name) from None
                raise LibraryError("path-missing", name) from None
            os.close(parent)
            parent = following
    finally:
        os.close(parent)


def _acceptable(path):
    """Whether ``apply`` takes ``path``: a file below one of the four areas or one of the three files
    of the root, and never one the library writes itself or one below ``.lore/``."""
    if not isinstance(path, str) or "\\" in path:
        return False
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    if _generated(path) or parts[0] == STATE:
        return False
    return (len(parts) > 1 and parts[0] in AREAS) or path in ROOT_FILES


def valid_name(name):
    """Whether ``name`` can name a library: lower-case letters, digits and hyphens, a letter first,
    40 characters at most, and never ``hub``, which the library root keeps for itself."""
    return isinstance(name, str) and LIBRARY_NAME.fullmatch(name) is not None and name != "hub"


def _named(data):
    """The front matter of a ``config.md`` holding ``data``. One that cannot be read, or that names no
    well-formed ``wiki_id``, raises ``not-a-library`` and says which of the two it is: a library
    whose ``config.md`` says less cannot be opened, not even to undo a write that was cut short."""
    try:
        head, _ = frontmatter.split(data.decode("utf-8"))
        fields = frontmatter.load(head)
    except (AttributeError, UnicodeDecodeError, FrontmatterError):
        raise LibraryError("not-a-library", f"{CONFIG} cannot be read") from None
    if not WIKI_ID.fullmatch(fields.get("wiki_id", "")):
        raise LibraryError("not-a-library", f"{CONFIG}: wiki_id is missing or malformed")
    return fields


def _checked(changes):
    """``changes`` as ``apply`` takes them: a mapping from a path below the library to bytes, or to
    None to delete the file. Anything else is a mistake of the caller, not of the library. Whether a
    ``config.md`` among them still names this library is asked of ``_identity_kept``, once the
    library is locked."""
    if not isinstance(changes, Mapping):
        raise ValueError("changes maps a path below the library to bytes, or to None")
    for path, data in changes.items():
        if not _acceptable(path):
            raise ValueError(f"apply does not take {path!r}")
        if data is not None and not isinstance(data, bytes):
            raise ValueError(f"{path}: the content is bytes, or None to delete the file")
    return dict(changes)


def _indexes(paths):
    """The indexes a write of ``paths`` makes outdated: the index of every directory on the way to
    one of the files (llm-wiki wants one below ``raw/`` at every depth), the index above them, and
    the index of the library."""
    found = {INDEX}
    for path in paths:
        parts = path.split("/")
        if parts[0] in (RAW, WIKI):
            found.add(f"{parts[0]}/{INDEX}")
            found.update("/".join([*parts[:level], INDEX]) for level in range(2, len(parts)))
    return sorted(found)


# ---- the library ------------------------------------------------------------------


class DiskLibrary:
    """One library directory. Reads see the files as they are; each write is one commit."""

    def __init__(self, path, root, git, clock):
        self.path = Path(path)
        self._root = root  # descriptor of the directory itself: no link replaces it later
        self.git = git
        self.clock = clock
        self._lock = threading.RLock()
        self._wiki_id = None  # the identity the library was opened for; no write may change it
        self._counted = None  # the HEAD whose commits were counted last, and their number
        self._revision = 0
        self._versions_head = None  # the HEAD the versions of the raw files were read at
        self._versions = {}  # the path of a raw file, the revision of the commit that added it
        self._paths_head = None  # the HEAD the paths of the raw files by source id were read at
        self._paths = {}  # the path of a raw file, by the source id it is known by
        self._unreadable = []  # the paths of raw files whose front matter cannot be read

    def __enter__(self):
        return self

    def __exit__(self, *_exception):
        self.close()

    def close(self):
        if self._root is not None:
            os.close(self._root)
            self._root = None

    def _usable(self):
        """That this object still holds its library: after ``close`` every method is refused, and
        no file is opened, not one by way of the working directory of the process."""
        if self._root is None:
            raise LibraryError("library-closed", str(self.path))

    def _root_fd(self):
        """A copy of the descriptor of the library, for a helper that consumes it."""
        self._usable()
        return os.dup(self._root)

    @contextmanager
    def locked(self):
        """The lock of this library, held while the block runs.

        For what is done in several steps that each take the lock on their own, and has to stay
        one: the library root compares the revision, lets ``sync`` commit and then writes. Reads
        and writes of this object queue up behind the block, as they do behind one another.
        """
        with self._lock:
            yield

    @classmethod
    def create(cls, path, *, name, title=None, description=None, scope=None, clock=None):
        """A new library at ``path``: its directory, its repository, every file of the layout and one
        commit. ``name`` is also the name of the directory, in lower-case letters, digits and
        hyphens; the title shown to people is ``title``, by default the same."""
        if not valid_name(name):
            raise LibraryError("invalid-library", "a name is lower-case letters, digits and hyphens")
        for label, value in (("title", title), ("description", description), ("scope", scope)):
            if value is not None and not isinstance(value, str):
                raise LibraryError("invalid-library", f"the {label} is text or absent")
        path = Path(path)
        refuse_through_link(path)
        refuse_inside_repository(path.absolute().parent)
        try:
            path.mkdir(mode=0o700)  # nothing is replaced: the directory must not exist
        except OSError as exc:
            raise LibraryError("library-not-created", f"{path}: {exc.strerror}") from None
        git = LibraryGit(path, clock)
        try:
            git.init()
            for setting, value in (("maintenance.auto", "false"), ("gc.auto", "0")):
                git.run("config", setting, value)
            root = os.open(path, source_store.DIR_FLAGS)
            try:
                for relative, data in _starting_files(name, title or name, description, scope).items():
                    _store(root, relative, data)
                for directory in ("inbox/.processed", LORE, STATE):
                    os.close(_chain(os.dup(root), *directory.split("/"), create=True))
                os.fsync(root)  # the entries of the library itself: topics/ and the rest stand
            finally:
                os.close(root)
            # The commit names the library; the line of log.md says that the wiki was initialized.
            message = write_message("init", name, str(uuid4()))
            if git.commit_all(message, _instant(git.clock)) is None:
                raise LibraryError("library-not-created", "nothing was committed")
        except BaseException:
            shutil.rmtree(path, ignore_errors=True)  # created by this call, and nothing else
            raise
        return cls.open(path, clock=clock)

    @classmethod
    def open(cls, path, *, clock=None):
        """The library at ``path``: a repository of its own, outside every other repository and link.

        A write that did not end is completed or undone before anything is read or written.
        """
        path = Path(path)
        refuse_through_link(path)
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
            # The identity of the library must be readable before anything else; it is kept before
            # the write that did not end is undone.
            library._wiki_id = library.config()["wiki_id"]
        except OSError as exc:
            os.close(root)
            raise LibraryError("not-a-library-repository", f".git: {exc.strerror}") from None
        except BaseException:
            os.close(root)
            raise
        try:
            # Recovers a write that did not end. This may undo files and take the state away only
            # because no other object of this library is held by anyone: ``open`` is never called
            # for a library the service already holds (an archive passes that object instead).
            library._recover(commit_sent=True)  # nobody knows how the last write ended
        except BaseException:
            library.close()
            raise
        return library

    # -- reads -------------------------------------------------------------------------

    @property
    def wiki_id(self):
        """The identity of the library the object was opened for: the ``wiki_id`` of
        ``config.md`` at the open; no write changes it."""
        return self._wiki_id

    def config(self):
        """The front matter of ``config.md``: title, description, created, wiki_id, whatever was added."""
        self._usable()
        with self._lock:
            return self._config()

    def _config(self):
        return _named(_load(self._root, CONFIG))

    def _identity_kept(self, changes=()):
        """What a write needs before anything is touched: ``config.md``, as it will be once the write
        is done, still names the library this object was opened for. A ``config.md`` that cannot be
        read, that names no library or that names another one stops the write with
        ``not-a-library``, whatever else the write was asked for."""
        if CONFIG in changes:
            if changes[CONFIG] is None:
                raise LibraryError("not-a-library", f"{CONFIG} cannot be deleted: the library would not open")
            fields = _named(changes[CONFIG])
        else:
            fields = self._config()
        if fields["wiki_id"] != self._wiki_id:
            raise LibraryError(
                "not-a-library",
                f"{CONFIG} names library {fields['wiki_id']}, not this one: {self._wiki_id}",
            )

    def revision(self):
        """The number of commits of the library, the first one counted as 1.

        Counted once per HEAD: Kover's own commits move HEAD and are counted the same way.
        """
        self._usable()
        head = self.git.head()
        if head != self._counted:
            self._revision = int(self.git.run("rev-list", "--count", "HEAD"))
            self._counted = head
        return self._revision

    def sources(self, *, unreadable=None, mistyped=None):
        """Every raw file below ``raw/`` that can be read, by the day it was stored and then by name.

        A raw file whose front matter cannot be read is left out: the others are listed all the same.
        Its path is appended to ``unreadable``, a list the caller passes for them. Read on its own,
        that file raises ``invalid-source-file``.

        A file whose ``lore_status`` is none of ``current``, ``expired``, ``superseded`` is listed
        all the same, and its path is appended to ``mistyped`` for the caller to say it: nothing
        keeps it on the backlog, and it is never listed there.

        A file without ``lore_`` fields, as llm-wiki stores one, is read the same way: its id and its
        digest are the digest of its body, and it counts as current.
        """
        self._usable()
        with self._lock:
            raw = _chain(self._root_fd(), RAW)
            try:
                records = []
                for kind in RAW_TYPES:
                    directory = _directory(raw, kind)
                    try:
                        names = _documents(directory)
                    finally:
                        os.close(directory)
                    for name in names:
                        path = f"{RAW}/{kind}/{name}"
                        try:
                            record = self._raw_record(path)
                        except LibraryError as error:
                            if error.reason != "invalid-source-file":
                                raise
                            if unreadable is not None:
                                unreadable.append(path)
                            continue
                        if record["status"] not in ("current", "expired", "superseded"):
                            if mistyped is not None:
                                mistyped.append(path)
                        records.append(record)
            finally:
                os.close(raw)
        return sorted(records, key=lambda record: (record["ingested"], record["path"]))

    def raw_names(self, kind):
        """Every name below ``raw/<kind>/`` that ends in ``.md``, the index left out: readable or
        not. ``sources`` leaves the unreadable out; a new upload must not take the name of one.
        ``kind`` None takes every type below ``raw/``, a superset that serves as well."""
        if kind is not None and kind not in RAW_TYPES:
            raise ValueError(f"the type of a source is one of {', '.join(RAW_TYPES)}: {kind!r}")
        self._usable()
        with self._lock:
            raw = _chain(self._root_fd(), RAW)
            try:
                found = []
                for one in RAW_TYPES if kind is None else (kind,):
                    directory = _directory(raw, one)
                    try:
                        found.extend(_documents(directory))
                    finally:
                        os.close(directory)
                return sorted(found)
            finally:
                os.close(raw)

    def source_versions(self):
        """The revision of the commit that added each raw file, by its path below the library.

        Counted once per HEAD: one ``git rev-list HEAD``, oldest first, its nth commit being the
        revision n; and one ``git log`` of the files added below ``raw/``. A path that was removed
        and added again counts the commit that added it most recently. A file whose adding
        commit cannot be told, as one that was there before the history began, has none here: the
        caller answers the revision the library is at now for it.
        """
        self._usable()
        with self._lock:
            head = self.git.head()
            if head != self._versions_head:
                numbers = {
                    commit: number
                    for number, commit in enumerate(reversed(self.git.run("rev-list", "HEAD").split()), 1)
                }
                versions, commit = {}, None
                listing = self.git.run(
                    "log", "--diff-filter=A", "--name-only", "--format=%H", "--", f"{RAW}/"
                )
                for line in listing.split("\n"):
                    if re.fullmatch(r"[0-9a-f]{40}", line):
                        commit = line
                    elif line:
                        versions.setdefault(line, numbers.get(commit))
                self._versions, self._versions_head = versions, head
            return dict(self._versions)

    def _read_raw(self, path):
        """The front matter, the body and the size on disk of the raw file at ``path``, and by how
        many lines the file is ahead of its body."""
        _within(path)  # every read that takes a path checks it here, as its docstring says
        data = _load(self._root, path)
        if data is None:
            raise LibraryError("source-not-found", path)
        return self._parse_raw(path, data)

    def _parse_raw(self, path, data):
        try:
            text = data.decode("utf-8")
            head, body = frontmatter.split(text)
            fields = frontmatter.load(head)
            if "lore_sha256" in fields and not isinstance(fields["lore_sha256"], str):
                raise FrontmatterError("lore_sha256: the source id is not text")
            return (
                fields,
                body,
                text.count("\n", 0, len(text) - len(body)),
                len(data),
            )
        except (UnicodeDecodeError, FrontmatterError):
            raise LibraryError("invalid-source-file", path) from None

    def _record_of(self, path, fields, body, line_offset, byte_size):
        digest = _digest(body.encode("utf-8"))
        return {
            "path": path,
            "source_id": _source_identity(fields, body),
            "title": fields.get("title", path.rsplit("/", 1)[-1].removesuffix(".md")),
            "type": path.split("/")[1],
            "filename": fields.get("lore_filename"),
            "format": fields.get("lore_format"),
            "ingested": fields.get("ingested", ""),
            "status": fields.get("lore_status", "current"),
            "line_count": count_lines(body.encode("utf-8")),
            "byte_size": byte_size,  # the raw file as it is on disk, front matter included
            "content_sha256": digest,  # the body as it is on disk
            "stored_sha256": fields.get("lore_body_sha256"),  # the body as it was stored; None if unknown
            "line_offset": line_offset,  # the line in an editor is the line of the body plus this
            "frontmatter": fields,
        }

    def _raw_record(self, path):
        fields, body, line_offset, byte_size = self._read_raw(path)
        return self._record_of(path, fields, body, line_offset, byte_size)

    def _read_index(self, *, rebuild=False):
        """The path of each raw file by the source id it is known by, read from a full listing of
        ``raw/`` and kept for one HEAD of the library. Built again when HEAD changes or when
        ``rebuild`` asks for it; the records that listing read are returned then, and None when the
        cached index was used. The records are not kept: a later lookup reads the file again, so a
        change that is not committed yet is seen."""
        self._usable()
        head = self.git.head()
        if not rebuild and head == self._paths_head:
            return None
        unreadable, listed = [], {}
        for record in self.sources(unreadable=unreadable):
            listed.setdefault(record["source_id"], record)
        self._paths = {source_id: record["path"] for source_id, record in listed.items()}
        self._unreadable, self._paths_head = unreadable, head
        return listed

    def _locate(self, source_id, *, rebuild=False):
        """``(path, record)`` of the raw file known by ``source_id``. ``record`` is what the index
        listed the file as when this call built the index, else None.

        A source id the index does not hold is looked up in a fresh listing before saying it is
        not there, so a file that appeared in the working tree since the index was built is found
        too. A file whose front matter cannot be read is ``invalid-source-file`` when its ids name
        ``source_id``; no file known by it is ``source-not-found``."""
        with self._lock:
            listed = self._read_index(rebuild=rebuild)
            path = self._paths.get(source_id)
            if path is None and listed is None:
                listed = self._read_index(rebuild=True)
                path = self._paths.get(source_id)
            if path is not None:
                return path, (listed or {}).get(source_id)
            for candidate in self._unreadable:
                if source_id in self._ids_of(candidate):
                    raise LibraryError("invalid-source-file", candidate)
            raise LibraryError("source-not-found", str(source_id))

    def _source_entry(self, source_id):
        """``(record, read)`` for the raw file known by ``source_id``. ``record`` is the record the
        index read when this call built the index, else None. ``read`` reads the file once and
        answers ``(path, data, fields, body, line_offset, byte_size)``; a path the index holds that
        is no longer that source is looked up again in a fresh listing, so a changed, moved,
        missing or broken file is answered as a full listing answers it."""
        with self._lock:
            path, listed = self._locate(source_id)

            def read():
                candidate = path
                for attempt in (0, 1):
                    if attempt:
                        candidate, _ = self._locate(source_id, rebuild=True)
                    try:
                        _within(candidate)
                        data = _load(self._root, candidate)
                        if data is None:
                            raise LibraryError("source-not-found", candidate)
                        fields, body, line_offset, byte_size = self._parse_raw(candidate, data)
                    except LibraryError as error:
                        if not attempt and error.reason in ("source-not-found", "invalid-source-file"):
                            continue
                        raise
                    if _source_identity(fields, body) == source_id:
                        return candidate, data, fields, body, line_offset, byte_size
                    if attempt:
                        raise LibraryError("source-not-found", str(source_id)) from None
                raise AssertionError("a path is either read or raised above")

            return listed, read

    def source(self, source_id):
        """The body of the raw file whose id is ``source_id``, as bytes."""
        with self._lock:
            _, read = self._source_entry(source_id)
            return read()[3].encode("utf-8")

    def lines(self, source_id, first, last):
        """Lines ``first`` to ``last`` of the body of a raw file, counted from its first line."""
        with self._lock:
            _, read = self._source_entry(source_id)
            _, _, _, body, _, _ = read()
            if not 1 <= first <= last:
                raise ValueError("lines are counted from 1, the first not after the last")
            return list(split_lines(body)[first - 1 : last])

    def record(self, source_id):
        """The record of the raw file whose id is ``source_id``, as ``sources()`` lists one.

        The file is found by the index of the library at its HEAD, read again for the one lookup;
        a path that is no longer that source is looked up in a fresh listing. ``source-not-found``
        when no file is known by the id, ``invalid-source-file`` when the one that is cannot be
        read.
        """
        with self._lock:
            listed, read = self._source_entry(source_id)
            if listed is not None:
                return listed
            path, _, fields, body, line_offset, byte_size = read()
            return self._record_of(path, fields, body, line_offset, byte_size)

    def record_and_bytes(self, source_id):
        """``(record, data, fields)`` of the raw file whose id is ``source_id``, from one read:
        the record as ``sources()`` lists one, its bytes and its front matter."""
        with self._lock:
            _, read = self._source_entry(source_id)
            path, data, fields, body, line_offset, byte_size = read()
            return self._record_of(path, fields, body, line_offset, byte_size), data, fields

    def record_from_bytes(self, path, data):
        """The record of the raw file at ``path`` whose bytes are ``data``, without reading it."""
        fields, body, line_offset, byte_size = self._parse_raw(path, data)
        return self._record_of(path, fields, body, line_offset, byte_size)

    def raw_source(self, path):
        """A raw file as ``citations`` checks it. A file that recorded no digest of its body is
        checked without rule 5."""
        with self._lock:
            _within(path)
            fields, body, line_offset, _ = self._read_raw(path)
        recorded = fields.get("lore_body_sha256")
        return RawSource(
            path,
            body,
            recorded if isinstance(recorded, str) else None,
            fields.get("lore_status", "current"),
            fields.get("title", ""),
            line_offset,
        )

    def read_bytes(self, path):
        """The bytes of any one file of the library below ``raw/``, ``wiki/`` or ``lore/``. A path
        outside them, or one there is no file at, is ``invalid-source-file``."""
        with self._lock:
            _within(path)
            data = _load(self._root, path)
            if data is None:
                raise LibraryError("invalid-source-file", path)
            return data

    def read_source(self, path):
        """A raw file as ``source_view`` reads it: the bytes of the file and, for a PDF, the page
        of every line of its body and for an HTML source the line of the original page of every
        line, from the position map beside it. A path outside ``raw/``, ``wiki/`` or ``lore/``, or
        one that walks out through ``..``, stands still on ``.`` or carries an empty segment, is
        ``invalid-source-file``. A file that is not there is ``source-not-found``; one that is not
        a regular file is ``not-a-regular-file``, and a directory on the way that is not one is
        ``not-a-directory``. A file whose bytes are not UTF-8, whose front matter cannot be read,
        or whose recorded line count is not the count of its body is ``invalid-source-file``.

        For a PDF or HTML source the original is checked against the digest it is named by first:
        one that is not there or no longer matches is ``source-integrity-failure``. A position
        map that cannot be read or is stale is ``invalid-source-file``; a source without a map is
        read without pages or source lines.

        The map is read from the file named after the raw file, which carries the name of it: a
        raw file named ``…-2.md`` keeps its map under ``lore/sources/<type>/``, named ``…-2.json``.
        """
        with self._lock:
            _within(path)
            data = _load(self._root, path)
            if data is None:
                raise LibraryError("source-not-found", path)
            fields, _, _, _ = self._parse_raw(path, data)
            return self.source_view(path, data, fields)

    def source_view(self, path, data, fields):
        """The ``RawSource`` of the raw file at ``path`` whose bytes and front matter are ``data``
        and ``fields``; a PDF reads its page map and an HTML source its line map beside them."""
        with self._lock:
            _within(path)
            pages = source_lines = None
            kind = fields.get("lore_format")
            if kind == "pdf":
                pages = self._pages(path, fields)
            elif kind == "html":
                source_lines = self._html_lines(path, fields)
            try:
                return make_raw_source(path, data, pages, pages.starts if pages else None, source_lines)
            except SourceFileError as error:
                raise LibraryError("invalid-source-file", str(error)) from None

    def _position_map(self, path, fields, suffix):
        """The position map of one extracted source, or None when it has none. The original is
        checked against the digest its name carries first."""
        digest = fields.get("lore_sha256")
        outside = f"{LORE}/originals/{digest}.{suffix}" if isinstance(digest, str) else None
        data = _load(self._root, outside) if outside else None
        if data is None or _digest(data) != digest:
            raise LibraryError("source-integrity-failure", outside or f"{LORE}/originals/")
        name = path.rsplit("/", 1)[-1].removesuffix(".md")
        kind = path.split("/")[1]
        where = f"{LORE}/sources/{kind}/{name}.json"
        held = _load(self._root, where)
        if held is None:
            return where, None
        try:
            mapping = json.loads(held.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, TypeError):
            raise LibraryError("invalid-source-file", f"{where}: the position map cannot be read") from None
        if not isinstance(mapping, dict):
            raise LibraryError("invalid-source-file", f"{where}: the position map cannot be read")
        # The map carries the digest of the body it was written for: one that is another is stale.
        if mapping.get("body_sha256") != fields.get("lore_body_sha256"):
            raise LibraryError(
                "invalid-source-file", f"{where}: the position map is stale: the body of {path} changed"
            )
        return where, mapping

    def current_before_expiry(self, path):
        """Last current record of this path, before expiry metadata moved its editor line offset."""
        for commit in self.git.run("log", "--format=%H", "--", path).splitlines():
            try:
                record = self.record_from_bytes(path, self.git.content(commit, path))
            except LibraryError:
                return None
            if record["status"] == "current":
                return record
        return None

    def original_matches_ingest(self, record):
        """Verify the bytes and evidence positions of a source being reinstated into a network."""
        kind = record["format"]
        if kind not in ("pdf", "html"):
            return record["source_id"] == record["content_sha256"]
        path = record["path"]
        with self._lock:
            where, positions = self._position_map(path, record["frontmatter"], kind)
            added = self.git.run("log", "-1", "--format=%H", "--diff-filter=A", "--", path).strip()
            if not added or positions is None:
                return False
            initial = self.record_from_bytes(path, self.git.content(added, path))
            return (
                initial["source_id"] == record["source_id"]
                and initial["content_sha256"] == record["content_sha256"]
                and self.git.command(["diff", "--quiet", added, "HEAD", "--", where], check=False).returncode
                == 0
            )

    def _pages(self, path, fields):
        """The position map of the PDF whose raw file is at ``path``, or None when it has none. The
        original of the PDF is checked against the digest it is named by first."""
        where, mapping = self._position_map(path, fields, "pdf")
        if mapping is None:
            return None
        try:
            starts = mapping["page_starts"]
        except KeyError:
            raise LibraryError("invalid-source-file", f"{where}: the position map cannot be read") from None
        count = fields.get("lore_line_count")
        try:
            return PageMap(starts, int(count))
        except (TypeError, ValueError):
            raise LibraryError("invalid-source-file", f"{path}: lore_line_count") from None

    def _html_lines(self, path, fields):
        """The position map of the HTML source whose raw file is at ``path``: the line of the
        original source of every body line, or None when it has no map."""
        where, mapping = self._position_map(path, fields, "html")
        if mapping is None:
            return None
        try:
            source_lines = mapping["source_lines"]
            count = int(fields.get("lore_line_count"))
            if not isinstance(source_lines, list) or len(source_lines) != count:
                raise ValueError
            checked = []
            for entry in source_lines:
                if entry is None:
                    checked.append(None)
                elif isinstance(entry, int) and not isinstance(entry, bool) and entry >= 1:
                    checked.append(entry)
                else:
                    raise ValueError
            return tuple(checked)
        except (KeyError, TypeError, ValueError):
            raise LibraryError("invalid-source-file", f"{where}: the position map cannot be read") from None

    def _path_of(self, source_id):
        return self._locate(source_id)[0]

    def _ids_of(self, path):
        """The ids the raw file at ``path`` may be known by although its front matter cannot be read:
        the digest its front matter names in the line of ``lore_sha256``, every string when that
        field is written as a list, and the digest of its body, which is the id of a file that names
        none. A file that is not text names none."""
        data = _load(self._root, path)
        try:
            head, body = frontmatter.split(data.decode("utf-8"))
        except (AttributeError, UnicodeDecodeError, FrontmatterError):
            return set()
        ids = {_digest(body.encode("utf-8"))}
        try:
            named = frontmatter.load(head).get("lore_sha256")
        except FrontmatterError:
            named = None
        if isinstance(named, str):
            ids.add(named)
        elif isinstance(named, list):
            ids.update(item for item in named if isinstance(item, str))
        else:
            written = re.search(r"^lore_sha256: (.*)$", head, re.MULTILINE)
            if written:
                ids.add(written[1].strip().strip("\"'"))
        return ids

    def articles(self, *, unreadable=None):
        """Every article below ``wiki/concepts``, ``topics`` and ``references``, by path.

        An article whose front matter cannot be read is left out: the others are listed all the
        same. Its path is appended to ``unreadable``, a list the caller passes for them, as
        ``sources`` does. Read on its own, that article raises ``invalid-article-file``.
        """
        with self._lock:
            wiki = _chain(self._root_fd(), WIKI)
            try:
                articles = []
                for category in ARTICLE_CATEGORIES:
                    directory = _directory(wiki, category)
                    try:
                        names = _documents(directory)
                    finally:
                        os.close(directory)
                    for name in names:
                        path = f"{WIKI}/{category}/{name}"
                        try:
                            articles.append(self._article_record(path))
                        except LibraryError as error:
                            if error.reason != "invalid-article-file":
                                raise
                            if unreadable is not None:
                                unreadable.append(path)
            finally:
                os.close(wiki)
        return sorted(articles, key=lambda article: article["path"])

    def _article(self, path):
        """The front matter, the body and the line of the first line of the body of an article."""
        if not _acceptable(path) or path.split("/")[0] != WIKI:
            raise LibraryError("article-not-found", str(path))
        data = _load(self._root, path)
        if data is None:
            raise LibraryError("article-not-found", str(path))
        try:
            text = data.decode("utf-8")
            head, body = frontmatter.split(text)
            return frontmatter.load(head), body, text.count("\n", 0, len(text) - len(body)) + 1
        except (UnicodeDecodeError, FrontmatterError):
            raise LibraryError("invalid-article-file", path) from None

    def _article_record(self, path):
        fields, body, body_start_line = self._article(path)
        category, name = path.split("/")[1:3]
        return {
            "path": path,
            "slug": name.removesuffix(".md"),
            "category": category,
            "title": fields.get("title", name.removesuffix(".md")),
            "frontmatter": fields,
            "body_sha256": _digest(body.encode("utf-8")),
            "body_start_line": body_start_line,
        }

    def article(self, path):
        """The body of one article, by its path below the library, as ``wiki/topics/<slug>.md``."""
        with self._lock:
            return self._article(path)[1]

    def history(self):
        """Every commit, newest first: its id, time, operation and summary."""
        with self._lock:
            return [
                {"commit": commit, "time": time, "operation": operation, "summary": summary}
                for commit, time, subject in self.git.log()
                for operation, _, summary in [subject.partition(": ")]
            ]

    def log(self):
        """Every entry of ``log.md``, oldest first, as ``read_log`` gives them."""
        with self._lock:
            data = _load(self._root, LOG)
        return read_log(data.decode("utf-8")) if data is not None else []

    # -- what a write needs --------------------------------------------------------------

    def _prerequisites(self):
        """What a write needs before anything is touched: the path is still made of directories, and
        the repository has this directory as its top level."""
        refuse_through_link(self.path)  # several steps of a write name the library by its path
        self.git.assert_toplevel()

    def _status(self):
        """The paths with uncommitted changes, as Git lists them: staged or not, an untracked
        directory file by file, a rename as a file gone and a file added, a nested repository as one
        entry that ends with a slash."""
        listing = self.git.run("status", "--porcelain", "-z", "--no-renames", "-uall")
        return [entry[3:] for entry in listing.split("\0") if entry]

    def _commit_of(self, write_id):
        """The commit that carries ``write_id``, or None when there is none. A failure is Git's, not
        an answer, and is passed on."""
        found = self.git.run("log", "--fixed-strings", f"--grep={TRAILER}{write_id}", "--format=%H").split()
        return found[0] if found else None

    def _drop_locks(self):
        """Take away the lock files a Git process killed on the spot leaves behind; no Git process
        of the library is running while a write is recovered."""
        branch = self.git.run("branch", "--show-current").strip()
        locks = [self.path / ".git" / "index.lock", self.path / ".git" / "HEAD.lock"]
        if branch:
            locks.append(self.path / ".git" / "refs" / "heads" / f"{branch}.lock")
        for lock in locks:
            lock.unlink(missing_ok=True)

    # -- apply ----------------------------------------------------------------------------

    def apply(self, changes, operation, summary):
        """Write ``changes`` in one commit and return ``(revision, commit)``.

        ``changes`` maps a path below the library to the bytes of the file, or to None to delete
        it. ``operation`` and ``summary`` name the write in ``log.md`` and in the commit. The work
        tree has to be clean: ``sync`` first. A path this method does not take raises ``ValueError``
        before anything is touched. So does nothing of ``config.md``: one that is deleted, that
        cannot be read, that names no library or that names another one raises ``not-a-library``.
        """
        self._usable()
        changes = _checked(changes)
        if not isinstance(operation, str) or not re.fullmatch(r"[a-z-]+", operation):
            raise ValueError("an operation is lower-case letters and hyphens")
        if not isinstance(summary, str) or not summary.strip() or "\n" in summary:
            raise ValueError("a summary is one sentence on one line")
        with self._lock:
            return self._apply(changes, operation, summary)

    def _apply(self, changes, operation, summary):
        self._prerequisites()
        self._identity_kept(changes)  # as in sync: nothing is changed before this holds
        if self._status():
            raise LibraryError("dirty-tree", "the work tree has uncommitted changes: sync first")
        missing = [path for path, data in changes.items() if data is None and _load(self._root, path) is None]
        if missing:
            raise ValueError(f"nothing to delete at {', '.join(missing)}")
        write_id, head = str(uuid4()), self.git.head()
        entry = log_entry(today(), operation, summary, head)
        message = write_message(operation, summary, write_id)
        try:
            manifest = self._record(write_id, operation, head, changes)
            self._stage(changes)
            self._swap(changes)
            self._generate(changes, entry)
        except OSError as error:
            failure = LibraryError("io-failure", error.strerror or str(error))
            self._recover(commit_sent=False, error=failure)
            raise failure from None
        except BaseException as error:
            self._recover(commit_sent=False, error=error)
            raise
        try:
            self.git.run("add", "--all", "--", *manifest["new"])
        except LibraryError as error:  # no commit was asked for: an ordinary failure
            self._recover(commit_sent=False, error=error)
            raise
        try:
            self.git.command(
                ["commit", "--quiet", "--message", message, "--", *manifest["new"]], _instant(self.clock)
            )
            commit = self.git.head()
        except LibraryError as error:
            # The commit was asked for; whether it was made is what the history says, not the error.
            commit = self._recover(commit_sent=True, error=error)
            if commit is None:
                raise error from None
        self._clear()
        return self.revision(), commit

    def _record(self, write_id, operation, head, changes):
        """Write down what the library looks like before the write, then the manifest: the manifest
        is the last file written, so while it is not there nothing of the library was touched."""
        state = _directory(self._root, STATE, create=True)
        try:
            before = _loose_objects(self.path / ".git")
            _write(state, OBJECTS, "".join(f"{name}\n" for name in sorted(before)).encode())
            index = _load(self._root, ".git/index")
            if index is not None:
                _write(state, INDEX_BACKUP, index)
            new = sorted({*changes, LOG, *_indexes([*changes, LOG])})
            backup = []
            for path in new:
                existing = _load(self._root, path)
                if existing is not None:
                    _store(state, f"{PREVIOUS}/{path}", existing)
                    backup.append(path)
            manifest = {
                "id": write_id,
                "operation": operation,
                "head": head,
                "new": new,
                "backup": backup,
                "staged": {path: _digest(data) for path, data in changes.items() if data is not None},
            }
            self._write_manifest(manifest)
            return manifest
        finally:
            os.close(state)

    def _write_manifest(self, manifest):
        state = _directory(self._root, STATE, create=True)
        try:
            _write(state, MANIFEST, (json.dumps(manifest) + "\n").encode("utf-8"))
        finally:
            os.close(state)

    def _stage(self, changes):
        """Hold the new content below ``.lore/staging`` and read it back: only what reads the same
        is swapped in."""
        state = _directory(self._root, STATE)
        try:
            for path, data in changes.items():
                if data is not None:
                    _store(state, f"{STAGING}/{path}", data)
                    if _load(state, f"{STAGING}/{path}") != data:
                        raise LibraryError("io-failure", f"{path} does not read back as it was written")
        finally:
            os.close(state)

    def _swap(self, changes):
        """Move the staged files into the library, one rename each; delete what is to go."""
        state = _directory(self._root, STATE)
        try:
            for path, data in changes.items():
                if data is None:
                    _remove(self._root, path)
                else:
                    self._move(f"{STAGING}/{path}", path, state)
        finally:
            os.close(state)

    def _move(self, staged, path, state):
        """Rename ``.lore/staging/<path>`` to ``<path>`` in the library."""
        name = path.rsplit("/", 1)[-1]
        source = _holder(os.dup(state), staged)
        try:
            target = _holder(self._root_fd(), path, create=True)
            try:
                os.rename(name, name, src_dir_fd=source, dst_dir_fd=target)
                os.fsync(target)
            finally:
                os.close(target)
        finally:
            os.close(source)

    def _generate(self, changed, entry):
        """Add the line of the write to ``log.md`` and write the indexes the write makes outdated."""
        self._append_log(entry)
        self._write_indexes(changed)

    def _write_indexes(self, changed):
        """Write the indexes a write of ``changed`` makes outdated, a directory below the others
        first: the index of a directory below ``raw/`` links the indexes of the directories in it."""
        for path in reversed(_indexes([*changed, LOG])):
            _store(self._root, path, self._index_bytes(path))

    def _append_log(self, entry):
        data = _load(self._root, LOG)
        text = data.decode("utf-8") if data is not None else f"{LOG_TITLE}\n"
        _store(self._root, LOG, (text + entry).encode("utf-8"))

    # -- sync ------------------------------------------------------------------------------

    def sync(self):
        """Commit what was changed in the library by anyone else; return the new revision.

        Nothing of theirs is taken back, whatever fails: a file is left as it is, or replaced whole.
        A raw file whose body was changed gets the digest and the line count of its body. The
        identity of the library is read first: a ``config.md`` that names no library, or another
        one, stops ``sync`` before anything is touched, as it does with ``apply``. Nothing of
        ``config.md`` is written here, so the file as it is now is the file the write would leave.
        """
        self._usable()
        with self._lock:
            return self._sync()

    def _sync(self):
        self._prerequisites()
        self._identity_kept()  # nothing below .lore/ is written and no file is changed before this holds
        changed = self._status()
        if not changed:
            return self.revision()
        nested = [path for path in changed if path.endswith("/")]
        if nested:
            detail = (
                f"{', '.join(nested)}: a Git repository is nested in this library. "
                "Move it out, or remove the .git inside it"
            )
            raise LibraryError("nested-repository", detail)
        write_id = str(uuid4())
        theirs = [path for path in changed if not _generated(path)]
        summary = f"{len(theirs)} files changed outside LoreLibrary"
        entry = log_entry(today(), "sync", summary, self.git.head())
        data = _load(self._root, LOG)
        manifest = {
            "id": write_id,
            "operation": "sync",
            "log_bytes": len(data) if data is not None else 0,
            "log_line": entry,
        }
        try:
            self._write_manifest(manifest)
            self._refresh(changed)
            self._append_log(entry)
            if theirs and not [path for path in self._status() if not _generated(path)]:
                # Kover took every change back after the library saw them: there is nothing to commit.
                # A change of log.md or of an index alone is not one: it is committed like any other.
                self._drop_entry(manifest)
                self._clear()
                return self.revision()
        except OSError as error:
            self._recover(commit_sent=False, error=error)
            raise LibraryError("io-failure", error.strerror or str(error)) from None
        except BaseException as error:
            self._recover(commit_sent=False, error=error)  # Git was asked for nothing yet
            raise
        commit = self._commit_all(write_message("sync", summary, write_id))
        if commit is None:  # nothing was left to commit: the line of log.md goes again
            self._drop_entry(manifest)
        self._clear()
        return self.revision()

    def _commit_all(self, message):
        """Commit everything through ``commit_all`` of Git, ending the write as its outcome demands;
        return the commit, or None when there was nothing to commit.

        The add comes first and is no commit: when it fails, the failure is an ordinary one, the
        line of ``log.md`` goes again and the library goes on. The add stays where it is, right
        before the commit: staged, a change of Kover's could no longer be taken back with ``git
        checkout``. Whether the commit was asked for is seen on its way to Git, not assumed from
        where a failure was caught. Of a commit that was asked for and failed, ``_recover``
        decides; one it finds in the history counts as made.

        This is the one place where the attribute ``command`` of another object is replaced for a
        while: ``watching`` stands in for ``LibraryGit.command`` and is called the way Git calls it,
        so its signature has to stay the same as that of ``LibraryGit.command`` and change with it.
        Tests let a write fail through the same place.
        """
        sent, replaced = [], "command" in vars(self.git)
        command = self.git.command

        def watching(arguments, instant=None, check=True):
            if arguments[0] == "commit":
                sent.append(True)
            return command(arguments, instant, check)

        try:
            self.git.command = watching
            commit = self.git.commit_all(message, _instant(self.clock))
        except OSError:
            raise
        except BaseException as error:
            commit = self._recover(commit_sent=bool(sent), error=error)
            if commit is None:
                raise
        finally:
            if replaced:
                self.git.command = command
            else:
                del self.git.command
        return commit

    def _refresh(self, changed):
        """Bring up to date what the changed files make outdated: the body digest and the line count
        of a raw file whose body was changed, and the indexes. Each file is replaced whole or not."""
        for path in changed:
            if path.startswith(f"{RAW}/") and path.endswith(".md") and not _generated(path):
                self._renew_raw(path)
        self._write_indexes(changed)

    def _renew_raw(self, path):
        """Write the digest and the line count of the body as it is now, and nothing else. A file
        that recorded no digest is left alone."""
        data = _load(self._root, path)
        try:
            text = data.decode("utf-8")
            head, body = frontmatter.split(text)
            fields = frontmatter.load(head)
        except (AttributeError, UnicodeDecodeError, FrontmatterError):
            return
        digest, count = _digest(body.encode("utf-8")), str(count_lines(body.encode("utf-8")))
        if isinstance(fields.get("lore_body_sha256"), str) and (
            fields["lore_body_sha256"] != digest or fields.get("lore_line_count") != count
        ):
            renewed = frontmatter.replace(text, {"lore_body_sha256": digest, "lore_line_count": int(count)})
            _store(self._root, path, renewed.encode("utf-8"))

    # -- the bytes of an index -------------------------------------------------------------

    def _index_bytes(self, path):
        """What the index at ``path`` says about the library as it is now."""
        day = today()
        if path == INDEX:
            return self._library_index(day).encode("utf-8")
        if path == f"{RAW}/{INDEX}":
            total = sum(self._sources(f"{RAW}/{name}") for name in RAW_TYPES)
            return library_index.pointer_index("Raw Sources Index", RAW_TYPES, day, total).encode("utf-8")
        if path == f"{WIKI}/{INDEX}":
            return library_index.pointer_index("Wiki Articles", WIKI_DIRECTORIES, day).encode("utf-8")
        directory = path.rsplit("/", 1)[0]
        files = self._rows(directory)
        if path.startswith(f"{RAW}/"):
            files += self._indexes_below(directory)  # as llm-wiki writes the index of a raw directory
        name = directory.rsplit("/", 1)[-1]
        return library_index.directory_index(name, files, day).encode()

    def _sources(self, directory):
        """How many raw documents are below ``directory``, at any depth, the indexes left out: the
        number llm-wiki counts for the index of ``raw/``."""
        holder = _chain(self._root_fd(), *directory.split("/"))
        try:
            names = _entries(holder)
            total = sum(name.endswith(".md") and name != INDEX for name in names)
            for name in names:
                if _is_directory(holder, name):
                    total += self._sources(f"{directory}/{name}")
            return total
        finally:
            os.close(holder)

    def _indexes_below(self, directory):
        """One row for each directory in ``directory`` that has an index of its own."""
        holder = _chain(self._root_fd(), *directory.split("/"))
        try:
            return [
                (f"{name}/{INDEX}", None)
                for name in _entries(holder)
                if _is_directory(holder, name) and _exists(holder, f"{name}/{INDEX}")
            ]
        finally:
            os.close(holder)

    def _library_index(self, day):
        """The index of the library: its title and description, how much each category holds, and
        the last writes from ``log.md``."""
        config, entries = self._config(), self.log()
        counts = [
            (area, name, len(self._rows(f"{area}/{name}")))
            for area, names in ((RAW, RAW_TYPES), (WIKI, WIKI_DIRECTORIES))
            for name in names
        ]
        compiled = [entry["date"] for entry in entries if entry["operation"] == "compile"]
        return library_index.library_index(
            config.get("title", ""),
            config.get("description", ""),
            [count for count in counts if count[2]],
            sum(count for area, _, count in counts if area == RAW),
            sum(count for area, _, count in counts if area == WIKI),
            compiled[-1] if compiled else None,
            [(entry["date"], entry["operation"], entry["description"]) for entry in reversed(entries)],
            day,
        )

    def _rows(self, directory):
        """What the index of ``directory`` lists: every ``.md`` file but the index itself, by name,
        with its front matter or with None when that cannot be read."""
        try:
            holder = _chain(self._root_fd(), *directory.split("/"))
        except LibraryError as error:
            if error.reason == "path-missing":
                return []  # a category directory of a clone that holds nothing yet
            raise
        try:
            names = [name for name in _entries(holder) if name.endswith(".md") and name != INDEX]
        finally:
            os.close(holder)
        return [(name, self._fields(f"{directory}/{name}")) for name in names]

    def _fields(self, path):
        """The front matter of a file, or None when it cannot be read."""
        data = _load(self._root, path)
        try:
            head, _ = frontmatter.split(data.decode("utf-8"))
            return frontmatter.load(head)
        except (AttributeError, UnicodeDecodeError, FrontmatterError):
            return None

    # -- what is left below .lore/ ----------------------------------------------------------

    def _state(self):
        """Descriptor of ``.lore/``, made when the library does not have it."""
        return _directory(self._root, STATE, create=True)

    def _clear(self):
        """Take everything below ``.lore/`` away, the manifest first: once it is gone no write is
        under way, whatever else is still there. A second call finds nothing and does nothing."""
        state = self._state()
        try:
            if _exists(state, MANIFEST):
                os.unlink(MANIFEST, dir_fd=state)
            _empty(state)
        finally:
            os.close(state)

    # -- recovery ---------------------------------------------------------------------------

    def _recover(self, *, commit_sent, error=None):
        """End the write that did not finish, the one ``.lore/manifest.json`` describes, and return
        its commit when it was made after all, else None.

        Nothing is undone before the history is asked whether the commit exists. When Git cannot
        answer and a commit may have been asked for, ``commit-outcome-unknown`` is raised and
        ``.lore/`` stays as it is until the library is opened again. ``error`` is the failure that
        led here, if any; a recovery that cannot be completed is reported from it.
        """
        self._drop_locks()
        state = self._state()
        try:
            manifest = json.loads(_read(state, MANIFEST)) if _exists(state, MANIFEST) else None
            if manifest is None:
                _empty(state)  # the manifest is written last: the library was not touched
                return None
            self._drop_temporaries()
            try:
                made = self._commit_of(manifest["id"])
            except LibraryError:
                if not commit_sent:  # this write was watched: no commit was asked for
                    made = None
                else:
                    raise LibraryError("commit-outcome-unknown", manifest["id"]) from error
            if made is None:
                if manifest["operation"] == "sync":
                    self._drop_entry(manifest)  # nothing of anyone else is taken back
                else:
                    self._roll_back(state, manifest, error)
            self._clear()
            return made
        finally:
            os.close(state)

    def _roll_back(self, state, manifest, error):
        """Put the library back as it was before ``apply``: the files, the index of Git and the
        objects the write added. A file of the write that someone changed after it stopped is not
        overwritten: the recovery fails and ``.lore/`` stays as it is."""
        changed = [
            path
            for path in manifest["new"]
            if not _generated(path) and not self._as_left(path, state, manifest)
        ]
        if changed:
            detail = f"changed after the write stopped: {', '.join(changed)}"
            raise LibraryError("recovery-failed", detail) from error
        gone = [path for path in manifest["backup"] if _load(state, f"{PREVIOUS}/{path}") is None]
        if gone:  # .lore/ was touched after the write stopped: nothing is put back on a guess
            detail = f"the copies of {', '.join(gone)} are gone from {STATE}/{PREVIOUS}/"
            raise LibraryError("recovery-failed", detail) from error
        for path in manifest["backup"]:
            _store(self._root, path, _load(state, f"{PREVIOUS}/{path}"))
        for path in manifest["new"]:
            if path not in manifest["backup"]:
                _remove(self._root, path)
        index = _load(state, INDEX_BACKUP)
        git = self.path / ".git"
        if index is None:
            (git / "index").unlink(missing_ok=True)
        else:
            (git / "index").write_bytes(index)
        before = set(_load(state, OBJECTS).decode("utf-8").split())
        objects = git / "objects"
        for name in _loose_objects(git) - before:
            (objects / name[:2] / name[2:]).unlink(missing_ok=True)
        if self.git.head() != manifest["head"] or not _loose_objects(git) <= before:
            detail = "HEAD or the objects of the repository are not those the write started from"
            raise LibraryError("recovery-failed", detail) from error

    def _as_left(self, path, state, manifest):
        """Whether the file at ``path`` is as the unfinished write left it: gone, as it was before
        the write, or as the write meant it to be."""
        current = _load(self._root, path)
        if current is None:
            return True
        intended = manifest["staged"].get(path)
        return current == _load(state, f"{PREVIOUS}/{path}") or _digest(current) == intended

    def _drop_entry(self, manifest):
        """Take the line a failed ``sync`` added to ``log.md`` away again; lines anyone added after
        it stay."""
        data = _load(self._root, LOG)
        entry, start = manifest["log_line"].encode("utf-8"), manifest["log_bytes"]
        if data is None or entry not in data[start:]:
            return  # the line was never added, or is gone already
        _store(self._root, LOG, data[:start] + data[start:].replace(entry, b"", 1))

    def _drop_temporaries(self):
        """Take away what a write that stopped while replacing a file left in the library: the
        temporary file a replacement is written to first. Left there, the next sync would commit it
        as a file of Kover's."""
        for current, directories, files in os.walk(self.path):
            directories[:] = [name for name in directories if not name.startswith(".")]
            for name in files:
                if TEMPORARY.fullmatch(name):
                    os.unlink(os.path.join(current, name))


# ---- the files of a new library --------------------------------------------------------------


def _starting_schema(title, day):
    """The starting ``schema.md`` of llm-wiki: the lines of ``default_schema_text`` of its script at
    d60674f, in their order and byte for byte, for a topic made on ``day`` whose title is ``title``.

    llm-wiki takes that title as its ``topic_title`` does: the ``title`` of ``config.md`` when the file
    is there, else the name of the directory. The library always writes ``config.md`` first, so the
    title is the one Kover gave, as it is spelled there. A line longer than the page is written as
    two literals.
    """
    quoted = '"' + title.replace("\\", "\\\\").replace('"', '\\"') + ' Topic Guide"'
    return "\n".join(
        [
            "---",
            f"title: {quoted}",
            "schema_state: advisory",
            f"created: {day}",
            f"updated: {day}",
            "summary: "
            '"Human-owned topic guide for local vocabulary, relationships, source boundaries, '
            'and conventions."',
            "---",
            "",
            f"# {title} Topic Guide",
            "",
            "> This is not a database schema and it does not make existing wiki content invalid.",
            "> It is a human-owned guide for local vocabulary, relationships, source boundaries, "
            "and conventions.",
            "> The librarian may propose improvements, but agents should not rewrite this file "
            "without explicit approval.",
            "",
            "## State",
            "",
            "- `schema_state`: `advisory`",
            "- `advisory` means suggestions only.",
            "- Keep this advisory until the librarian's topic-guide suggestions are consistently low-noise.",
            "- `strict` is an advanced, explicit opt-in; it still never permits automatic content rewrites.",
            "",
            "## Entity Types",
            "",
            "| Type | Meaning |",
            "|------|---------|",
            "| `concept` | Bounded idea or mechanism compiled under `wiki/concepts/`. |",
            "| `topic` | Broad theme or playbook compiled under `wiki/topics/`. |",
            "| `reference` | Curated list, map, standard, or lookup page under `wiki/references/`. |",
            "| `source` | Raw evidence under `raw/`; factual claims should trace back here. |",
            "| `artifact` | Generated output, project file, inventory record, or dataset manifest. |",
            "",
            "## Relationship Verbs",
            "",
            "- `cites`: article or output cites a raw source.",
            "- `supports`: source or article supports a claim, plan, or decision.",
            "- `contradicts`: source or article conflicts with another claim.",
            "- `supersedes`: newer article/output replaces an older one.",
            "- `depends-on`: artifact or workflow relies on another artifact.",
            "- `implements`: code, output, or project implements a plan.",
            "- `relates-to`: weak relationship used when a stronger verb is not yet justified.",
            "",
            "## Source Conventions",
            "",
            "- Keep raw sources immutable under `raw/`.",
            "- Compile durable synthesis under `wiki/` with explicit `sources:` frontmatter.",
            "- Keep generated deliverables under `output/`.",
            "- Use inventory for durable tracking state, not factual evidence.",
            "- Use dataset manifests for large, mutable, binary, remote, or query-oriented data.",
            "",
            "## Compile Guidance",
            "",
            "<!-- Record only topic-specific rules that improve article planning. -->",
            "<!-- Examples: one article per mechanism; keep X separate from Y; refer Z claims to "
            "another topic. -->",
            "- Shape article cardinality, boundaries, and scope here when this topic needs rules "
            "beyond the global defaults.",
            "- This guidance does not redefine global categories or frontmatter and does not exempt "
            "raw sources from C6 coverage.",
            "- In advisory mode, compilation explains deliberate deviations; in strict mode, it "
            "requests confirmation before writing them.",
            "",
            "## Adoption Notes",
            "",
            "- Existing articles do not need immediate rewrites to adopt this guide.",
            "- Librarian topic-guide scans should propose changes in `output/schema-proposal-*.md`.",
            "- Promote only the small conventions that fit this topic; delete unused starter rows.",
            "- Prefer staying advisory unless the human explicitly wants stricter convention warnings.",
            "",
        ]
    )


def _starting_files(name, title, description, scope):
    """Every file a new library holds, by path below its directory: the indexes are those of a
    library that holds nothing yet. The title of ``config.md`` is the one the library is known by:
    ``schema.md`` names the topic after it, as llm-wiki does."""
    day = today()
    sources = [("raw", kind) for kind in RAW_TYPES] + [("wiki", category) for category in WIKI_DIRECTORIES]
    files = {
        ".gitignore": GITIGNORE,
        CONFIG: _file(
            {
                "title": title,
                "description": description or "",
                "created": str(day),
                "wiki_id": str(uuid4()),
            },
            f"# Wiki Configuration\n\n## Scope\n\n{scope or '待 Kover 补充。'}\n\n## Conventions\n\n"
            "- `lore/` 目录和文件头里以 `lore_` 开头的字段由 LoreLibrary 维护，不要手改。\n"
            "- `_index.md` 由 LoreLibrary 生成，改了会被下一次写入覆盖。\n",
        ),
        SCHEMA: f"{_starting_schema(title, day)}\n{END_OF_SCHEMA}".encode(),
        README: README_TEXT.format(name=name).encode("utf-8"),
        LOG: f"{LOG_TITLE}\n{log_entry(day, 'init', 'Wiki initialized')}".encode(),
        INDEX: library_index.library_index(
            title, description or "", [], 0, 0, None, [(str(day), "init", "Wiki initialized")], day
        ).encode("utf-8"),
    }
    for area, heading, total in ((RAW, "Raw Sources Index", 0), (WIKI, "Wiki Articles", None)):
        files[f"{area}/{INDEX}"] = library_index.pointer_index(
            heading, [kind for held, kind in sources if held == area], day, total
        ).encode("utf-8")
    files[f"{OUTPUT}/{INDEX}"] = library_index.output_index().encode("utf-8")
    for area, kind in sources:
        files[f"{area}/{kind}/{INDEX}"] = library_index.directory_index(kind, [], day).encode("utf-8")
    files.update({f".obsidian/{setting}": data for setting, data in OBSIDIAN.items()})
    return files


def _empty(state, keep=None):
    """Take everything below the directory ``state`` away but ``keep``."""
    for name in os.listdir(state):
        if name == keep:
            continue
        if stat.S_ISDIR(os.stat(name, dir_fd=state, follow_symlinks=False).st_mode):
            shutil.rmtree(name, dir_fd=state)
        else:
            os.unlink(name, dir_fd=state)
    os.fsync(state)
