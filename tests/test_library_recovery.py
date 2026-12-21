"""A write of a library that does not end (LL-L2c-1): what a crash leaves behind, what a commit
that may exist changes, and what the next opening of the library does about it.

The tests use real Git in temporary directories outside every repository: no database, no service.
A write that is cut short runs in a process of its own (``library_crash.py``) that exits on the
spot.
"""

import base64
import json
import os
import random
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

import pytest
from library_files import DAY, loose, manifest_of, names, stored, tracked
from library_tools import clock, git, sha256, state

from lore_library import library_disk
from lore_library.library_disk import DiskLibrary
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
TRIES = 120  # a commit killed on the spot, started again and again


def killed(library):
    """Start ``git commit`` of the test's own and kill it on the spot, again and again, until it
    leaves a lock file behind; return the lock files left behind, or [] if none was.

    A commit is killed anywhere in its first moments. One that was made after all is taken back, so
    that the next try has the same work to do.
    """
    base = git("rev-parse", "HEAD", cwd=library.path).strip()
    for _ in range(TRIES):
        process = subprocess.Popen(
            [
                "git",
                "-C",
                str(library.path),
                "-c",
                "user.name=Library Test",
                "-c",
                "user.email=t@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "--quiet",
                "--message",
                "cut short",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(random.uniform(0, 0.03))
        process.kill()
        process.wait()
        left = [lock for lock in LOCKS if (library.path / lock).exists()]
        if left:
            if git("rev-parse", "HEAD", cwd=library.path).strip() != base:
                with suppress(AssertionError):  # a lock on HEAD itself is still there
                    git("reset", "--soft", "--quiet", base, cwd=library.path)
            return left
        if git("rev-parse", "HEAD", cwd=library.path).strip() != base:
            git("reset", "--soft", "--quiet", base, cwd=library.path)  # staged again
    return []


@pytest.mark.parametrize("lock", LOCKS)
def test_the_lock_of_a_killed_git_process_is_taken_away_when_the_library_is_opened(library, lock):
    (library.path / "wiki/topics/staged.md").write_bytes(b"staged\n")
    git("add", "--all", cwd=library.path)
    if lock not in killed(library):
        # Only index.lock was ever left behind by a killed commit (Git 2.54, on a Mac): the other
        # two are held for too short a time. The file is put there by hand for this lock.
        (library.path / lock).parent.mkdir(parents=True, exist_ok=True)
        (library.path / lock).write_bytes(b"")
    library.close()
    reopened = DiskLibrary.open(library.path, clock=clock())
    try:
        assert not (library.path / lock).exists()
        assert reopened.sync() == 2  # the staged change: the write goes through
        assert reopened.apply({"raw/notes/x.md": b"x\n"}, "ingest", "x")[0] == 3
        assert git("status", "--porcelain", cwd=library.path) == ""
    finally:
        reopened.close()
