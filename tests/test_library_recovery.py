"""A write of a library that does not end (LL-L2c-1): what a crash leaves behind, what a commit
that may exist changes, and what the next opening of the library does about it.

The tests use real Git in temporary directories outside every repository: no database, no service.
A write that is cut short runs in a process of its own (``library_crash.py``) that exits on the
spot.
"""

import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from library_files import DAY, loose, manifest_of, names, stored, tracked
from library_tools import clock, git, sha256, state

from lore_library import library_disk
from lore_library.library_disk import PREVIOUS, DiskLibrary
from lore_library.library_git import LibraryError

HARD_EXIT = 93
FIRST = b"first line\nsecond line\n"
RULES = "raw/articles/2026-12-20-rules.md"
PLAN = "raw/data/2026-12-20-plan.md"
NOTE = "raw/notes/2026-12-20-n.md"
ARTICLE = "wiki/concepts/rules.md"
OLD, NEW = "wiki/topics/old.md", "wiki/topics/new.md"
CHANGES = {  # the write that is cut short: three files written, one deleted
    RULES: b"changed\n",
    ARTICLE: b'---\ntitle: "Rules"\n---\n\nbody\n',
    NOTE: b"note\n",
    PLAN: None,
}
UNDONE = ["record", "manifest", "swap", "added", "object"]  # the library is as it was before
MADE = ["committed", "cleanup"]  # the write counts as made


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(library_disk, "today", lambda: DAY)
    library = DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())
    try:
        yield library
    finally:
        library.close()


@pytest.fixture
def written(library):
    stored(library, "rules.md", FIRST)
    stored(library, "plan.csv", b"a,b\n1,2\n")
    library.apply({ARTICLE: b"old article\n"}, "compile", "the write before")


def crash(tmp_path, path, write, point, changes=None):
    """Run one write of the library at ``path`` in a process that ends hard at ``point``."""
    root = Path(library_disk.__file__).resolve().parent.parent
    command = [sys.executable, str(root / "tests" / "library_crash.py"), str(path), write, point]
    if changes is not None:
        spec = tmp_path / "spec.json"
        spelled = {
            name: None if data is None else base64.b64encode(data).decode() for name, data in changes.items()
        }
        spec.write_text(json.dumps(spelled), encoding="utf-8")
        command.append(str(spec))
    result = subprocess.run(
        command, cwd=path.parent, env={**os.environ, "PYTHONPATH": str(root)}, capture_output=True, text=True
    )
    assert result.returncode == HARD_EXIT, result.stderr


@pytest.mark.parametrize("point", [*UNDONE, *MADE])
def test_a_crashed_apply_is_undone_or_completed_when_the_library_is_opened_again(
    library, written, tmp_path, point
):
    path = library.path
    before = (state(path), loose(library))
    revision = library.revision()
    library.close()
    crash(tmp_path, path, "apply", point, CHANGES)
    reopened = DiskLibrary.open(path, clock=clock())
    try:
        assert names(path / ".lore") == [] and git("status", "--porcelain", cwd=path) == ""
        if point in UNDONE:
            # The files, the index of Git, the history and every object: as before the write.
            assert (state(path), loose(reopened)) == before
            assert reopened.revision() == revision and len(reopened.log()) == 4
            assert reopened.source(sha256(FIRST)) == FIRST and reopened.article(ARTICLE) == "old article\n"
            assert (path / PLAN).exists() and not (path / NOTE).exists()
        else:
            assert reopened.revision() == revision + 1 and len(reopened.log()) == 5
            assert reopened.log()[-1]["operation"] == "compile"
            assert (path / RULES).read_bytes() == b"changed\n" and (path / NOTE).exists()
            assert not (path / PLAN).exists() and reopened.article(ARTICLE) == "body\n"
            assert tracked(reopened) == {name: (path / name).read_bytes() for name in tracked(reopened)}
    finally:
        reopened.close()


@pytest.fixture
def changed_by_hand(library):
    """What Kover left uncommitted: two raw files whose body grew, a file added, a file deleted."""
    raw, plan = stored(library, "rules.md", FIRST), stored(library, "plan.csv", b"a,b\n1,2\n")
    library.apply({OLD: b"old article\n"}, "compile", "the write before")
    for path in (raw, plan):
        (library.path / path).write_bytes((library.path / path).read_bytes() + b"by hand\n")
    (library.path / NEW).write_bytes(b"new article\n")
    os.remove(library.path / OLD)
    return raw, plan


@pytest.mark.parametrize("point", ["refresh", "added", "committed"])
def test_a_crashed_sync_loses_nothing_of_what_was_changed_by_hand(library, changed_by_hand, tmp_path, point):
    raw, plan = changed_by_hand
    path = library.path
    revision, entries = library.revision(), len(library.log())
    library.close()
    crash(tmp_path, path, "sync", point)
    reopened = DiskLibrary.open(path, clock=clock())
    try:
        for path_ in (raw, plan):  # whole, as it was written by hand: never half of it
            assert (path / path_).read_bytes().endswith(b"by hand\n")
        assert (path / NEW).read_bytes() == b"new article\n" and not (path / OLD).exists()
        assert names(path / ".lore") == []
        assert len(reopened.log()) == entries + (
            point == "committed"
        )  # no line of a commit that is not there
        assert reopened.sync() == revision + 1  # and a second sync goes through
        assert git("status", "--porcelain", cwd=path) == ""
        assert tracked(reopened) == {name: (path / name).read_bytes() for name in tracked(reopened)}
    finally:
        reopened.close()


# ---- what a recovery cannot do ----------------------------------------------------------


KEPT = "wiki/topics/kept.md"  # a file the write does not touch


@pytest.fixture
def cut_short(library, written, tmp_path):
    """The write stops after ``git add``; the library is closed, its state left as the crash did."""
    library.apply({KEPT: b"kept article\n"}, "ingest", "the file that stays")
    before = state(library.path)
    library.close()
    crash(tmp_path, library.path, "apply", "added", CHANGES)
    assert manifest_of(library) is not None
    return before


@pytest.mark.parametrize("edited, of_the_write", [(RULES, True), (KEPT, False)])
def test_a_file_of_the_write_that_someone_changed_after_it_stopped_is_not_overwritten(
    library, cut_short, tmp_path, edited, of_the_write
):
    path = library.path
    (path / edited).write_bytes(b"edited after the crash\n")
    if of_the_write:
        with pytest.raises(LibraryError) as refused:
            DiskLibrary.open(path, clock=clock())
        assert refused.value.reason == "recovery-failed" and RULES in str(refused.value)
        assert (path / RULES).read_bytes() == b"edited after the crash\n"  # not one byte
        assert manifest_of(library) is not None and names(path / ".lore") != []  # .lore/ as it was left
        assert git("rev-parse", "HEAD", cwd=path).strip() == manifest_of(library)["head"]
        # What to do: move the file out, open the library again (the write is undone), move it back.
        aside = tmp_path / "aside"
        (path / RULES).rename(aside)
        reopened = DiskLibrary.open(path, clock=clock())
        try:
            assert names(path / ".lore") == [] and (path / PLAN).exists() and not (path / NOTE).exists()
        finally:
            reopened.close()
        aside.rename(path / RULES)
        assert (path / RULES).read_bytes() == b"edited after the crash\n"
    else:
        reopened = DiskLibrary.open(path, clock=clock())  # another file: the undoing goes on
        try:
            assert names(path / ".lore") == [] and (path / KEPT).read_bytes() == b"edited after the crash\n"
            assert reopened.source(sha256(FIRST)) == FIRST and not (path / NOTE).exists()
            assert git("status", "--porcelain", cwd=path).splitlines() == [" M " + KEPT]
        finally:
            reopened.close()


def test_a_head_that_is_not_the_one_of_the_manifest_is_reported_and_lore_stays(library, cut_short):
    """The files are put back, as the undoing does; then HEAD is not the one the manifest names."""
    path = library.path
    manifest = manifest_of(library)
    (path / ".lore" / "manifest.json").write_text(
        json.dumps({**manifest, "head": "0" * 40}), encoding="utf-8"
    )
    left = sorted(str(entry.relative_to(path)) for entry in (path / ".lore").rglob("*"))
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.open(path, clock=clock())
    assert refused.value.reason == "recovery-failed"
    assert (path / RULES).read_bytes().endswith(FIRST) and not (path / NOTE).exists()
    assert sorted(str(entry.relative_to(path)) for entry in (path / ".lore").rglob("*")) == left


def test_a_copy_that_is_gone_from_previous_stops_the_undoing_before_anything_is_put_back(library, cut_short):
    """``.lore/`` was touched after the write stopped: nothing is put back on a guess."""
    path = library.path
    (path / ".lore" / PREVIOUS / RULES).unlink()
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.open(path, clock=clock())
    assert refused.value.reason == "recovery-failed" and RULES in str(refused.value)
    assert manifest_of(library) is not None  # .lore/ stays as it is
    # Still as the crash left it: the file the copy of which is gone, and those of the other changes.
    assert (
        (path / RULES).read_bytes() == b"changed\n" and (path / NOTE).exists() and not (path / PLAN).exists()
    )


def test_what_a_stopped_write_left_on_the_way_to_a_file_is_taken_away(library, cut_short):
    """A file is replaced through a temporary file in its own directory. One the stopping left
    behind would be committed by the next sync as a file of Kover's."""
    path = library.path
    left = path / "raw/articles/.fedcba9876543210.part"
    kept = [  # near the name, but not one of the library's temporary files
        path / "raw/articles/notes.part",
        path / "raw/articles/.0123456789abcdef.md",
        path / "lore/by-kover.part",
    ]
    for file in (left, *kept):
        file.write_bytes(b"half\n")
    reopened = DiskLibrary.open(path, clock=clock())
    try:
        assert names(path / ".lore") == []
    finally:
        reopened.close()
    assert not left.exists()  # taken away; the files of Kover's near it are as they were
    assert [file.read_bytes() for file in kept] == [b"half\n"] * 3 and all(file.exists() for file in kept)


# ---- a commit that may exist ------------------------------------------------------------


def git_that_cannot_say(library, monkeypatch, made):
    """Let ``git commit`` fail after the command was sent, and ``git log`` fail as well."""
    original = library.git.command

    def failing(arguments, instant=None, check=True):
        if arguments[0] == "commit":
            if made:
                original(arguments, instant, check)
            raise LibraryError("git-unavailable", "injected failure")
        if arguments[0] == "log":
            raise LibraryError("git-unavailable", "injected failure")
        return original(arguments, instant, check)

    monkeypatch.setattr(library.git, "command", failing)


@pytest.mark.parametrize("made", [False, True])
def test_a_commit_that_may_exist_is_left_to_the_next_opening_of_the_library(
    library, written, monkeypatch, made
):
    before, objects_before, revision = state(library.path), loose(library), library.revision()
    git_that_cannot_say(library, monkeypatch, made)
    with pytest.raises(LibraryError) as refused:
        library.apply(CHANGES, "compile", "the write in doubt")
    assert refused.value.reason == "commit-outcome-unknown"
    assert manifest_of(library) is not None  # .lore/ stays as it is
    monkeypatch.undo()
    library.close()
    reopened = DiskLibrary.open(library.path, clock=clock())
    try:
        assert names(library.path / ".lore") == []
        assert git("status", "--porcelain", cwd=library.path) == ""
        if made:  # the history has the commit: nothing is undone
            assert (
                reopened.revision() == revision + 1
                and reopened.log()[-1]["description"] == "the write in doubt"
            )
        else:  # the history has no commit: the write is undone
            assert state(library.path) == before and loose(reopened) == objects_before
            assert reopened.revision() == revision
    finally:
        reopened.close()


@pytest.mark.parametrize("made", [False, True])
def test_a_sync_commit_that_may_exist_is_left_to_the_next_opening_of_the_library(
    library, changed_by_hand, monkeypatch, made
):
    raw, plan = changed_by_hand
    log, revision = (library.path / "log.md").read_bytes(), library.revision()
    git_that_cannot_say(library, monkeypatch, made)
    with pytest.raises(LibraryError) as refused:
        library.sync()
    assert refused.value.reason == "commit-outcome-unknown" and manifest_of(library) is not None
    monkeypatch.undo()
    library.close()
    reopened = DiskLibrary.open(library.path, clock=clock())
    try:
        assert names(library.path / ".lore") == []
        for path in (raw, plan):  # whatever became of the commit, the files are as Kover wrote them
            assert (library.path / path).read_bytes().endswith(b"by hand\n")
        if made:
            assert reopened.revision() == revision + 1 and reopened.log()[-1]["operation"] == "sync"
        else:
            assert (library.path / "log.md").read_bytes() == log and reopened.revision() == revision
            assert reopened.sync() == revision + 1
    finally:
        reopened.close()


def test_a_commit_whose_id_cannot_be_read_counts_as_made(library, written, monkeypatch):
    """Git made the commit and did not say its id: the write is over all the same."""
    before, committed, lost = library.revision(), [], []
    original = library.git.command

    def losing(arguments, instant=None, check=True):  # Git made the commit and did not say its id
        if arguments[0] == "commit":
            committed.append(True)
        elif list(arguments[:2]) == ["rev-parse", "HEAD"] and committed and not lost:
            lost.append(True)
            raise LibraryError("git-unavailable", "injected failure")
        return original(arguments, instant, check)

    monkeypatch.setattr(library.git, "command", losing)
    revision, commit = library.apply(CHANGES, "compile", "the write whose id was lost")
    assert lost and revision == before + 1
    assert commit == git("rev-parse", "HEAD", cwd=library.path).strip()
    assert git("log", "-1", "--format=%B", cwd=library.path).startswith(
        "compile: the write whose id was lost\n\nLoreLibrary-Write: "
    )
    assert library.log()[-1]["description"] == "the write whose id was lost"
    assert names(library.path / ".lore") == [] and git("status", "--porcelain", cwd=library.path) == ""


# ---- lock files a killed Git process leaves behind ----------------------------------------

LOCKS = [".git/index.lock", ".git/HEAD.lock", ".git/refs/heads/main.lock"]
TRIES = 20  # a Git process killed while it holds a lock, started again if it left none behind
OWN = [  # the committer of a Git command the test starts itself
    "-c",
    "user.name=Library Test",
    "-c",
    "user.email=t@example.invalid",
    "-c",
    "commit.gpgsign=false",
]
STAGED = "wiki/topics/staged.md"
HOOKS = {  # a hook of the test's own: at the moment it runs, Git holds the lock; say so, then wait
    "pre-commit": """\
#!/bin/sh
# pre-commit: a commit of named paths holds the index while this hook runs.
: > "{marker}"
exec sleep {seconds}
""",
    "reference-transaction": """\
#!/bin/sh
# reference-transaction: once the references are locked, say so and hold them until the process
# is killed on the spot.
[ "$1" = prepared ] || exit 0
: > "{marker}"
exec sleep {seconds}
""",
}
HOLDING = {  # the Git command that holds the lock file while the hook waits
    ".git/index.lock": (
        ["commit", "--quiet", "--message", "cut short", "--", STAGED],
        "pre-commit",
    ),
    ".git/HEAD.lock": (["symbolic-ref", "HEAD", "refs/heads/cut-short"], "reference-transaction"),
    ".git/refs/heads/main.lock": (
        ["commit", "--quiet", "--message", "cut short"],
        "reference-transaction",
    ),
}


def killed_holding(library, lock):
    """Start a Git command of the test's own that holds ``lock`` and kill it on the spot while
    it does; return the lock files left behind, or [] if none was.

    The hook of ``HOLDING[lock]`` writes a marker once Git holds the lock, and waits. The process
    is killed as soon as the marker is there, before anything is written: ``HEAD`` does not move.
    ``git commit -- <path>`` holds the index while its ``pre-commit`` hook runs. ``git commit``
    holds the lock of the branch, and ``git symbolic-ref HEAD`` the lock of ``HEAD``, when the
    ``reference-transaction`` hook runs at ``prepared``.
    """
    path = library.path
    base = git("rev-parse", "HEAD", cwd=path).strip()
    arguments, name = HOLDING[lock]
    hooks = path.parent / "hooks" / name
    hooks.mkdir(parents=True, exist_ok=True)
    marker = hooks / "locked"
    hook = hooks / name
    hook.write_text(HOOKS[name].format(marker=marker, seconds=3), encoding="utf-8")
    hook.chmod(0o755)
    command = ["git", "-C", str(path), "-c", f"core.hooksPath={hooks}", *OWN, *arguments]
    for _ in range(TRIES):
        marker.unlink(missing_ok=True)
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 60
        while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        left = [name for name in LOCKS if (path / name).exists()]
        process.kill()
        process.wait()
        if lock in left:
            return left
        if git("rev-parse", "HEAD", cwd=path).strip() != base:  # the command ended after all
            git("reset", "--soft", "--quiet", base, cwd=path)
    return []


@pytest.mark.parametrize("lock", LOCKS)
def test_the_lock_of_a_killed_git_process_is_taken_away_when_the_library_is_opened(library, lock):
    (library.path / STAGED).write_bytes(b"staged\n")
    git("add", "--all", cwd=library.path)
    assert lock in killed_holding(library, lock)  # left behind by a Git process killed on the spot
    library.close()
    reopened = DiskLibrary.open(library.path, clock=clock())
    try:
        assert not (library.path / lock).exists()
        assert git("branch", "--show-current", cwd=library.path).strip() == "main"
        assert reopened.sync() == 2  # the staged change: the write goes through
        assert reopened.apply({"raw/notes/x.md": b"x\n"}, "ingest", "x")[0] == 3
        assert git("status", "--porcelain", cwd=library.path) == ""
    finally:
        reopened.close()


# ---- an archive or restore beside a write that is going on (LL-186-1) --------------------


def test_an_archive_half_way_through_a_write_waits_and_leaves_the_write_whole(tmp_path, monkeypatch):
    """An archive that passes the object the service holds runs its first step under the lock of
    that object: a write half way through the swap ends whole, and the archive commits after it,
    with no ``sync`` commit of its own in between."""
    import threading

    from test_library_hub import TITLE

    from lore_library.library_hub import ARCHIVED, LibraryHub

    root = tmp_path / "root"
    root.mkdir()
    for module in (library_disk,):
        monkeypatch.setattr(module, "today", lambda: DAY)
    hub = LibraryHub.open(root, clock=clock())
    try:
        library = hub.create(name="notes", title=TITLE)
        identity = library.config()["wiki_id"]
        stored(library, "rules.md", FIRST)
        stored(library, "plan.csv", b"a,b\n1,2\n")
        library.apply({ARTICLE: b"old article\n"}, "compile", "the write before")
        moved, release = threading.Event(), threading.Event()
        original_move = library_disk.DiskLibrary._move

        def slow_move(self, staged, path, state):
            original_move(self, staged, path, state)
            if not moved.is_set():  # the first file of the write: hold the rest of it back
                moved.set()
                assert release.wait(30)

        monkeypatch.setattr(library_disk.DiskLibrary, "_move", slow_move)
        changes = {
            RULES: b"changed\n",
            ARTICLE: b'---\ntitle: "Rules"\n---\n\nbody\n',
            NOTE: b"note\n",
            PLAN: None,
        }
        writing, archiving = {}, {}

        def write():
            try:
                writing["result"] = library.apply(changes, "compile", "half way")
            except BaseException as error:
                writing["error"] = error

        def archive():
            try:
                # This waits for the lock of the library, as the first step of the archive does
                # inside; the revision is read once the write has ended.
                with library.locked():
                    archiving["result"] = hub.archive(
                        identity, expected_revision=library.revision(), library=library
                    )
            except BaseException as error:
                archiving["error"] = error

        writer = threading.Thread(target=write)
        writer.start()
        assert moved.wait(30)
        archiver = threading.Thread(target=archive)
        archiver.start()
        release.set()
        writer.join(30)
        archiver.join(30)
        assert "error" not in writing and "result" in writing  # the write went through
        assert "result" in archiving  # the archive was not refused either
        moved_to = root / "topics" / ARCHIVED / "notes"  # the archive moved the library
        for path, data in changes.items():
            if data is None:
                assert not (moved_to / path).exists()  # nothing of the write was taken back
            else:
                assert (moved_to / path).read_bytes() == data
        assert names(moved_to / ".lore") == []  # no undoing left behind
        subjects = [
            line.split(" ", 1)[1] for line in git("log", "--format=%s", cwd=moved_to).strip().split("\n")[:2]
        ]
        # The commit of the write first, then the one of the archive: no ``sync`` in between.
        assert subjects == ["archived topic notes", "half way"]
        assert library._root is None  # the archive closed the object of the service
    finally:
        hub.close()
