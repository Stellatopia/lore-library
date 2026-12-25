"""The search index of the ``files`` storage (LL-L6a-1 #143): one QMD collection per layer of a
library, and whether it is current, known by the service itself.

Every call to QMD goes through ``qmd()``: one process at a time, its directories below
``<runtime directory>/qmd-files/``, nowhere in the library. Whether an index is current is four
numbers of ``wiki/`` (or ``raw/``), recorded in ``state.json`` after a build or an update; when any
of them moved, the next ``ensure_current()`` updates first. The routes of ``/index`` and the
``refresh_search_index`` hook of the compile hang here; [L6a-2] #144 calls ``ensure_current()``
alone.
"""

import hashlib
import json
import os
import re
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Request

from lore_library.problems import Problem

TIMEOUT = 300  # seconds for one QMD process, as ``main`` counts it
STATE = "state.json"
SERIAL = threading.Lock()  # one QMD process of this service at a time
PATH_LINE = re.compile(r"^\s*Path:\s*(.+)$", re.M)  # the line of `collection show`, indented or not


# -- the one call of QMD -----------------------------------------------------------------------


def home_of(runtime_dir):
    """The home of the directories of QMD below the runtime directory: its configuration, its
    caches and its data, and the ``state.json`` of this module. Nothing of it is in a library."""
    return Path(runtime_dir) / "qmd-files"


def qmd_factory(home):
    """The real ``qmd(*args)``, bound to the directories below ``home``: the callable the service
    holds as ``app.state.qmd``. A test injects its own into ``create_app(qmd=…)``."""
    return lambda *args: qmd(home, *args)


def qmd(home, *args):
    """One QMD process: ``(exit code, standard output)``. A QMD that is not configured, does not
    start, or runs past ``TIMEOUT`` is 503 ``runtime-unavailable``, the reason in ``detail``."""
    binary = os.environ.get("LORE_LIBRARY_QMD_BIN")
    if not binary:
        raise Problem("runtime-unavailable", detail="LORE_LIBRARY_QMD_BIN is not set")
    kept_names = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ")
    kept = {name: value for name, value in os.environ.items() if name in kept_names}
    for name in ("config", "cache", "data"):
        (home / name).mkdir(parents=True, exist_ok=True)
    kept.update(
        XDG_CONFIG_HOME=str(home / "config"),
        XDG_CACHE_HOME=str(home / "cache"),
        XDG_DATA_HOME=str(home / "data"),
        QMD_FORCE_CPU="1",
    )
    with SERIAL:
        try:
            process = subprocess.run(
                [binary, *args], env=kept, capture_output=True, text=True, timeout=TIMEOUT, check=False
            )
        except subprocess.TimeoutExpired:
            raise Problem("runtime-unavailable", detail=f"qmd {args[0]} ran past {TIMEOUT} seconds") from None
        except UnicodeDecodeError:
            raise Problem("runtime-unavailable", detail="qmd returned invalid text") from None
        except OSError:
            raise Problem("runtime-unavailable", detail="qmd did not start") from None
    return process.returncode, process.stdout


def ran(call, *args):
    """One QMD process that has to succeed: its output, or 503 ``runtime-unavailable``."""
    code, out = call(*args)
    if code != 0:
        raise Problem("runtime-unavailable", detail=f"qmd {args[0]} failed (exit {code})")
    return out


def qmd_reachable(call) -> bool:
    """Whether QMD answers at all: ``collection list`` exits 0. Not configured, missing or failing
    is False; other problems propagate."""
    try:
        code, _out = call("collection", "list")
    except Problem as error:
        if error.kind == "runtime-unavailable":
            return False
        raise
    return code == 0


# -- the four numbers of one layer -------------------------------------------------------------


def _tree_of(git, directory):
    found = git.command(["rev-parse", f"HEAD:{directory}"], check=False)
    return found.stdout.decode().strip() if found.returncode == 0 else None


def _scanned(git, directory):
    """The four numbers and, when the work tree is dirty, a digest of the counted files: one
    view of the directory whose HEAD tree did not move while it was read. Retried a few times;
    an unstable scan records a tree that can never match a later one."""
    root = Path(git.directory) / directory
    for _ in range(3):
        tree = _tree_of(git, directory)
        paths = []
        if root.is_dir():
            for path in root.rglob("*.md"):
                if any(part.startswith(".") for part in path.relative_to(root).parts[:-1]):
                    continue
                paths.append(path)
        paths.sort(key=lambda path: path.relative_to(root).as_posix())
        count, newest = len(paths), 0
        digest = hashlib.sha256()
        readable = True
        for path in paths:
            try:
                stat = path.stat()
                data = path.read_bytes()
            except OSError:  # a file vanished while being read: scan again
                readable = False
                break
            newest = max(newest, int(stat.st_mtime))
            relative = path.relative_to(root).as_posix().encode("utf-8")
            digest.update(relative + b"\0" + len(data).to_bytes(8, "big") + data)
        if not readable:
            continue
        status = git.command(["--no-optional-locks", "status", "--porcelain", "--", directory], check=False)
        if _tree_of(git, directory) != tree:
            continue
        dirty = bool(status.stdout.strip())
        marks = {"tree": tree, "count": count, "max_mtime": newest, "dirty": dirty}
        return marks, digest.hexdigest() if dirty and count else None
    return {
        "tree": f"unstable-{time.time_ns()}",
        "count": -1,
        "max_mtime": 0,
        "dirty": True,
    }, None


def fingerprint(git, directory):
    """The four numbers of ``directory`` below the library: the tree it holds committed, how many
    ``.md`` files the work tree holds there (no directory that begins with a dot counts), the newest
    modification time of those in whole seconds, and whether the work tree holds uncommitted
    changes there."""
    return _scanned(git, directory)[0]


def marks_of(git, directory):
    """The numbers recorded for a build: ``fingerprint`` plus, while the work tree is dirty, a
    digest of the counted files so that a dirty file changed without changing its length or
    modification time is still a different state."""
    marks, digest = _scanned(git, directory)
    if digest is not None:
        marks = {**marks, "dirty_digest": digest}
    return marks


def state_path(home):
    return home / STATE


def read_state(home):
    """What was recorded, one collection by name; none when nothing was, when the file is
    truncated or unreadable, or when what it holds is not one mapping by name."""
    path = state_path(home)
    try:
        if not path.is_file():
            return {}
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def timestamp():
    """The current UTC time, in the form recorded as the last successful update."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def record_marks(home, name, directory, marks):
    """The four numbers of one collection, with the path it was built from and the time of that
    successful build or update, written whole: first beside, then renamed over."""
    state = read_state(home)
    state[name] = {
        "path": str(Path(directory).resolve()),
        "updated_at": timestamp(),
        **marks,
    }
    path = state_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


def drop_marks(home, name):
    """The record of one collection, so that an update that fails leaves nothing that could be
    mistaken for a current one."""
    state = read_state(home)
    if state.pop(name, None) is not None:
        path = state_path(home)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(temporary, path)


def marks_recorded(marks, entry, directory=None):
    """Whether the numbers now are those recorded after the last build or update, of a layer
    that holds at least one file. With a ``directory``, the recorded path must be the one the
    library is at now: a library that moved is stale even when its numbers did not change
    (LL-188-4). A dirty work tree also has to have the same digest of its files."""
    keys = ("tree", "count", "max_mtime", "dirty")
    if not isinstance(entry, dict) or marks.get("count", 0) <= 0:
        return False
    if not all(marks[key] == entry.get(key) for key in keys):
        return False
    if marks.get("dirty_digest") != entry.get("dirty_digest"):
        return False
    if directory is not None and entry.get("path") != str(Path(directory).resolve()):
        return False
    return True


# -- the collections ---------------------------------------------------------------------------


def collection_names(library_id):
    wiki_id = str(library_id)
    return f"lib-{wiki_id}", f"raw-{wiki_id}"


MARKS = ("tree", "count", "max_mtime", "dirty")


def built_of(home, library) -> bool:
    """Whether the index of this library was built: the wiki collection has recorded marks for
    the directory the library is at now. Stale marks still count as built; a missing record, an
    empty layer or an old path does not."""
    wiki_name, _raw_name = collection_names(library.config().get("wiki_id"))
    entry = read_state(home).get(wiki_name)
    if not isinstance(entry, dict) or not all(key in entry for key in MARKS):
        return False
    if entry.get("count", 0) <= 0:
        return False
    return entry.get("path") == str(Path(library.path / "wiki").resolve())


def last_updated_at(home, library) -> str | None:
    """The newest recorded time of a successful build or update of this library's collections, or
    None when none was recorded with a time."""
    wiki_name, raw_name = collection_names(library.config().get("wiki_id"))
    state = read_state(home)
    times = []
    for name in (wiki_name, raw_name):
        entry = state.get(name)
        value = entry.get("updated_at") if isinstance(entry, dict) else None
        if isinstance(value, str) and value:
            times.append(value)
    return max(times) if times else None


def registered_path(call, name):
    """The absolute path the collection ``name`` is registered with, or None when it is not
    registered."""
    code, out = call("collection", "show", name)
    if code != 0:
        return None
    found = PATH_LINE.search(out)
    if not found:
        raise Problem("runtime-unavailable", detail="invalid qmd collection output")
    return found.group(1).strip()


def ensure_collection(call, name, directory):
    """The collection ``name`` pointing at ``directory``, one way or another; False when there is
    no ``directory`` (a library without ``raw/`` has no layer of it). QMD records absolute paths
    without a way to change one, so a path that moved is removed and added again."""
    directory = Path(directory)
    if not directory.is_dir():
        return False
    resolved = str(directory.resolve())
    if registered_path(call, name) is None:
        ran(call, "collection", "add", resolved, "--name", name)
    elif registered_path(call, name) != resolved:  # the library moved: no command changes the path
        ran(call, "collection", "remove", name)
        ran(call, "collection", "add", resolved, "--name", name)
    return True


def ensure_current(call, home, library, layer):
    """The collection of one layer of the library, current: registered, updated when the numbers
    say it is stale, and the fresh numbers recorded. False when the layer is not there or when
    what it holds cannot be proven to be what the update indexed: an empty layer, a registered
    path that is not the directory, or content that changed while the update ran leave it stale.
    The caller treats it as a layer without hits."""
    wiki_name, raw_name = collection_names(library.config().get("wiki_id"))
    name = wiki_name if layer == "wiki" else raw_name
    directory = library.path / layer
    if not ensure_collection(call, name, directory):
        return False
    before = marks_of(library.git, layer)
    if marks_recorded(before, read_state(home).get(name), directory):
        return True
    drop_marks(home, name)
    ran(call, "update")  # QMD updates every collection it knows; the paths above were made right first
    after = marks_of(library.git, layer)
    registered = registered_path(call, name)
    if before != after or after.get("count", 0) <= 0 or registered != str(Path(directory).resolve()):
        return False
    record_marks(home, name, directory, after)
    return True


# -- what the routes and the compile ask -------------------------------------------------------


def status_of(call, home, library, update):
    """``IndexStatus`` of the library. ``update`` is what ``POST`` asks: every layer is brought
    current first; ``GET`` only compares the four numbers with what was recorded and probes QMD
    without failing: a stopped or missing QMD is ``qmd_available`` false and ``health``
    ``unavailable``, while an available QMD without a built index is ``missing``."""
    wiki_name, raw_name = collection_names(library.config().get("wiki_id"))
    raw_directory = library.path / "raw"
    available = qmd_reachable(call)
    if update:
        if not available:
            raise Problem("runtime-unavailable", detail="qmd is not available")
        wiki_now = ensure_current(call, home, library, "wiki")
        raw_now = ensure_current(call, home, library, "raw") if raw_directory.is_dir() else True
    elif available:
        try:
            wiki_directory = library.path / "wiki"
            wiki_now = registered_path(call, wiki_name) == str(wiki_directory.resolve()) and marks_recorded(
                marks_of(library.git, "wiki"), read_state(home).get(wiki_name), wiki_directory
            )
            raw_now = True
            if raw_directory.is_dir():
                raw_now = registered_path(call, raw_name) == str(raw_directory.resolve()) and marks_recorded(
                    marks_of(library.git, "raw"), read_state(home).get(raw_name), raw_directory
                )
        except Problem as error:
            if error.kind != "runtime-unavailable":
                raise
            available, wiki_now, raw_now = False, False, False
    else:
        wiki_now = raw_now = False
    wiki_marks = fingerprint(library.git, "wiki")
    built = built_of(home, library)
    health = "unavailable" if not available else ("missing" if not built else "available")
    return {
        "engine": "qmd",
        "mode": "bm25",
        "collections": {"wiki": wiki_name, "raw": raw_name if raw_directory.is_dir() else None},
        "wiki_files": wiki_marks["count"],
        "raw_files": fingerprint(library.git, "raw")["count"] if raw_directory.is_dir() else None,
        "dirty": wiki_marks["dirty"],
        "current": bool(wiki_now and raw_now),
        "qmd_available": available,
        "built": built,
        "last_updated_at": last_updated_at(home, library),
        "health": health,
    }


class RefreshHooks:
    """The hooks of the compile with the index refresh of this Issue added: everything else goes to
    the hooks wrapped, so that [L4d] #142's ``relations_bytes`` stays."""

    def __init__(self, wrapped, call, home):
        self.wrapped = wrapped
        self.call = call
        self.home = home

    def relations_bytes(self, library, changes, **keywords):  # LL-187 #187: skipped goes through
        return self.wrapped.relations_bytes(library, changes, **keywords)

    def refresh_search_index(self, library):
        """One update after the release, for every layer of the library that is there: each
        collection is registered at the path the library is at now, the update runs once, and the
        fresh marks of every layer are recorded. A collection that was never registered is added
        here; one registered under a path the library is no longer at is removed and added again
        first, so the update does not run against the old path (LL-188-4).

        Answers ``"updated"`` when the update ran and every present layer's marks were recorded,
        or ``"not-run"`` when no layer is there to update. A QMD that does not answer, or a layer
        that changes while the update runs, raises 503 ``runtime-unavailable`` and leaves nothing
        recorded."""
        if not qmd_reachable(self.call):
            raise Problem("runtime-unavailable", detail="qmd is not available")
        wiki_name, raw_name = collection_names(library.config().get("wiki_id"))
        candidates = [("wiki", wiki_name, library.path / "wiki")]
        raw_directory = library.path / "raw"
        if raw_directory.is_dir():
            candidates.append(("raw", raw_name, raw_directory))
        layers = []
        for layer, name, directory in candidates:
            if ensure_collection(self.call, name, directory):
                layers.append((layer, name, directory))
        if not layers:
            return "not-run"
        before = {name: marks_of(library.git, layer) for layer, name, _directory in layers}
        for _layer, name, _directory in layers:
            drop_marks(self.home, name)
        ran(self.call, "update")  # QMD updates every collection it knows; the paths were made right first
        after = {}
        for layer, name, directory in layers:
            marks = marks_of(library.git, layer)
            registered = registered_path(self.call, name)
            if (
                before[name] != marks
                or marks.get("count", 0) <= 0
                or registered != str(Path(directory).resolve())
            ):
                for _layer, other, _directory in layers:
                    drop_marks(self.home, other)
                raise Problem(
                    "runtime-unavailable", detail=f"the {layer} changed while the index was updated"
                )
            after[name] = marks
        for _layer, name, directory in layers:
            record_marks(self.home, name, directory, after[name])
        return "updated"


# -- the routes --------------------------------------------------------------------------------


INDEX = "/v1/libraries/{library_id}/index"
indexes = APIRouter()


def register_index():
    """The two routes of the index, hung on the router ``indexes``. They are defined here rather
    than in the module body because they take the library the way every other route of ``files``
    does, through the dependency of ``files_api``."""
    from lore_library.files_api import opened_library

    @indexes.get(INDEX, operation_id="getLibraryIndex")
    def get_library_index(request: Request, library=Depends(opened_library)):  # noqa: B008
        return status_of(request.app.state.qmd, request.app.state.qmd_home, library, update=False)

    @indexes.post(INDEX, operation_id="refreshLibraryIndex")
    def refresh_library_index(request: Request, library=Depends(opened_library)):  # noqa: B008
        began = time.monotonic()
        body = status_of(request.app.state.qmd, request.app.state.qmd_home, library, update=True)
        body["duration_s"] = round(time.monotonic() - began, 3)
        return body
