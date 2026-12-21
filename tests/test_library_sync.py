"""``sync`` of a library laid out the way llm-wiki lays out a wiki (LL-L2c-1): what Kover and other
agents leave uncommitted is committed once, and nothing of theirs is taken back.

The tests use real Git in temporary directories outside every repository: no database, no service.
"""

import os
import shutil

import pytest
from library_files import DAY, changed_in, hand, manifest_of, names, stored, tracked
from library_tools import clock, code_repository, git, sha256, tree

from lore_library import library_disk
from lore_library.library_disk import DiskLibrary
from lore_library.library_git import LibraryError

FIRST = b"first line\nsecond line\n"
PLAIN = "raw/articles/2026-12-20-plain.md"
PLAIN_FILE = b'---\ntitle: "Plain"\n---\n\nplain body\n'
INDEXES = ["_index.md", "log.md", "raw/_index.md", "raw/articles/_index.md", "wiki/topics/_index.md"]


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(library_disk, "today", lambda: DAY)
    library = DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())
    try:
        yield library
    finally:
        library.close()


def failing_commit(library, monkeypatch):
    """Let ``git commit`` fail; ``git add`` and every other command run as they are."""
    original = library.git.command

    def failing(arguments, instant=None, check=True):
        if arguments[0] == "commit":
            raise LibraryError("git-failed", "injected failure")
        return original(arguments, instant, check)

    monkeypatch.setattr(library.git, "command", failing)


def filled(library):
    """A library with a stored source, a raw file of llm-wiki and an article; return their paths."""
    raw = stored(library, "rules.md", FIRST)
    article = "wiki/topics/old.md"
    library.apply({PLAIN: PLAIN_FILE, article: b"old article\n"}, "ingest", "two files")
    return raw, article


def changed_by_hand(library, raw, article):
    """Two files written by hand (one of them a raw file whose body grew), one added, one deleted."""
    hand(library, raw, (library.path / raw).read_bytes() + b"third line\n")
    grown = FIRST + b"third line\n"
    hand(library, PLAIN, PLAIN_FILE + b"a second line of the body\n")
    hand(library, "wiki/topics/new.md", b'---\ntitle: "New"\n---\n\nnew article\n')
    os.remove(library.path / article)
    return grown


def test_sync_is_one_commit_and_changes_nothing_of_what_was_written_by_hand(library):
    raw, article = filled(library)
    head, revision = library.history()[0]["commit"], library.revision()
    grown = changed_by_hand(library, raw, article)
    (library.path / "inbox/loose.txt").write_bytes(b"loose\n")
    seen, command = {}, library.git.command

    def reading(arguments, instant=None, check=True):  # the manifest, as it stands while the commit is made
        if arguments[0] == "commit":
            seen.update(manifest_of(library))
        return command(arguments, instant, check)

    library.git.command = reading
    try:
        assert library.sync() == revision + 1
    finally:
        library.git.command = command
    assert git("status", "--porcelain", cwd=library.path) == "" and names(library.path / ".lore") == []
    # Everything that changed is committed, and nothing else: the file written again with the same
    # bytes is no change, and an index that says the same as before is not in the commit.
    written = set(changed_in(library))
    assert {raw, article, "wiki/topics/new.md", "inbox/loose.txt"} <= written
    assert written <= {raw, PLAIN, article, "wiki/topics/new.md", "inbox/loose.txt", *INDEXES}
    assert "LoreLibrary-Write: " + seen["id"] in git("log", "-1", "--format=%B", cwd=library.path)
    assert set(seen) == {"id", "operation", "log_bytes", "log_line"} and seen["operation"] == "sync"
    # A raw file whose body changed gets the digest and the line count of its body; nothing else.
    sources = {record["path"]: record for record in library.sources()}
    record = sources[raw]
    assert record["line_count"] == 3
    assert record["content_sha256"] == record["stored_sha256"] == sha256(grown)
    assert record["source_id"] == sha256(FIRST) and record["frontmatter"]["lore_filename"] == "rules.md"
    assert library.source(record["source_id"]) == grown
    assert sources[PLAIN]["stored_sha256"] is None and sources[PLAIN]["path"] == PLAIN
    assert [entry["path"] for entry in library.articles()] == ["wiki/topics/new.md"]
    assert library.log()[-1] == {
        "date": "2026-12-20",
        "operation": "sync",
        "description": "5 files changed outside LoreLibrary",
        "previous": head,
    }
    assert tracked(library) == {path: (library.path / path).read_bytes() for path in tracked(library)}
    assert library.sync() == revision + 1  # nothing left: no commit
    assert names(library.path / ".lore") == [] and len(library.log()) == 4


def a_raw_file_by_path(library, path):
    return next(record for record in library.sources() if record["path"] == path)


def test_a_file_without_lore_fields_is_not_changed_by_sync(library):
    raw, article = filled(library)
    hand(library, PLAIN, PLAIN_FILE + b"changed by hand\n")
    library.sync()
    assert (library.path / PLAIN).read_bytes() == PLAIN_FILE + b"changed by hand\n"
    assert a_raw_file_by_path(library, PLAIN)["stored_sha256"] is None
    assert (library.path / raw).read_bytes().endswith(FIRST)


def test_sync_commits_what_someone_staged_and_takes_a_second_try_after_a_failure(library, monkeypatch):
    raw, article = filled(library)
    hand(library, "wiki/topics/staged.md", b"staged by hand, then added\n")
    git("add", "wiki/topics/staged.md", cwd=library.path)
    git("rm", "--quiet", article, cwd=library.path)
    failing_commit(library, monkeypatch)
    with pytest.raises(LibraryError) as refused:
        library.sync()
    assert refused.value.reason == "git-failed" and names(library.path / ".lore") == []
    # The index of Git keeps what ``git add`` staged, the deleted file included; nothing is taken back.
    listed = git("status", "--porcelain", cwd=library.path).splitlines()
    assert {line[3:] for line in listed} == {
        "wiki/topics/staged.md",
        article,
        "log.md",
        "wiki/topics/_index.md",
    }
    assert "sync" not in (library.path / "log.md").read_text(encoding="utf-8")
    monkeypatch.undo()
    assert library.sync() == 4 and git("status", "--porcelain", cwd=library.path) == ""
    assert not (library.path / article).exists() and (library.path / raw).read_bytes().endswith(FIRST)
    assert (library.path / "wiki/topics/staged.md").read_bytes() == b"staged by hand, then added\n"
    assert "wiki/topics/staged.md" in tracked(library) and article not in tracked(library)


def test_sync_takes_a_path_as_it_is_spelled(library):
    hand(library, "raw/notes/考勤.md", "考勤制度\n".encode())
    hand(library, "raw/notes/my note (v2).md", b"note\n")
    hand(library, "raw/notes/report [v2].md", b"report two\n")
    hand(library, "raw/notes/report v.md", b"report one\n")
    hand(library, 'raw/notes/"quoted".md', b"quoted\n")
    (library.path / "raw/notes/nested/deep").mkdir(parents=True)  # an untracked directory within one
    hand(library, "raw/notes/nested/deep/leaf.md", b"leaf\n")
    os.rename(library.path / "raw/notes/report [v2].md", library.path / "raw/notes/report [v3].md")
    library.sync()
    listing = git("ls-tree", "-r", "-z", "--name-only", "HEAD", "--", "raw/notes", cwd=library.path)
    assert sorted(path for path in listing.split("\0") if path) == sorted(
        [
            "raw/notes/_index.md",
            "raw/notes/考勤.md",
            "raw/notes/my note (v2).md",
            "raw/notes/nested/_index.md",  # llm-wiki wants an index at every depth below raw/
            "raw/notes/report [v3].md",
            "raw/notes/report v.md",
            "raw/notes/nested/deep/_index.md",
            "raw/notes/nested/deep/leaf.md",
            'raw/notes/"quoted".md',
        ]
    )
    assert (library.path / "raw/notes/report v.md").read_bytes() == b"report one\n"  # not taken along
    assert (library.path / "raw/notes/report [v3].md").read_bytes() == b"report two\n"
    assert sorted(record["path"] for record in library.sources()) == sorted(
        [
            "raw/notes/考勤.md",
            "raw/notes/my note (v2).md",
            "raw/notes/report [v3].md",
            "raw/notes/report v.md",
            'raw/notes/"quoted".md',
        ]
    )
    created = (library.path / "raw/notes/nested/deep/_index.md").read_text(encoding="utf-8")
    assert created.startswith("# Deep Index\n") and created.endswith("| [leaf](leaf.md) |  |  |  |\n")


def test_sync_does_not_take_anything_back(library, monkeypatch):
    raw, article = filled(library)
    grown = changed_by_hand(library, raw, article)
    log = (library.path / "log.md").read_bytes()
    failing_commit(library, monkeypatch)
    with pytest.raises(LibraryError) as refused:
        library.sync()
    assert refused.value.reason == "git-failed"
    monkeypatch.undo()
    assert (library.path / raw).read_bytes().endswith(grown)
    assert (library.path / PLAIN).read_bytes() == PLAIN_FILE + b"a second line of the body\n"
    assert (library.path / "wiki/topics/new.md").exists() and not (library.path / article).exists()
    assert (library.path / "log.md").read_bytes() == log and names(library.path / ".lore") == []
    listed = {line[3:] for line in git("status", "--porcelain", cwd=library.path).splitlines()}
    assert {raw, PLAIN, article, "wiki/topics/new.md"} <= listed  # every change of Kover is still there
    assert git("fsck", "--strict", cwd=library.path) == ""  # no object was deleted under the index
    library.sync()
    assert git("status", "--porcelain", cwd=library.path) == ""
    assert tracked(library) == {path: (library.path / path).read_bytes() for path in tracked(library)}


def test_the_line_of_a_failed_sync_goes_and_what_others_appended_stays(library, monkeypatch):
    raw, _ = filled(library)
    hand(library, raw, (library.path / raw).read_bytes() + b"third line\n")

    def appending(message, instant):  # ``llm-wiki lint --fix``, or Kover, while the commit is made
        with open(library.path / "log.md", "ab") as handle:
            handle.write(b"\n## [2026-12-20] lint | fixed something\n")
        raise LibraryError("git-failed", "injected failure")

    monkeypatch.setattr(library.git, "commit_all", appending)
    with pytest.raises(LibraryError) as refused:
        library.sync()
    assert refused.value.reason == "git-failed"
    monkeypatch.undo()
    reopened = DiskLibrary.open(library.path, clock=clock())
    try:
        entries = reopened.log()
    finally:
        reopened.close()
    assert [entry["operation"] for entry in entries] == ["init", "ingest", "ingest", "lint"]
    assert entries[-1]["description"] == "fixed something" and names(library.path / ".lore") == []


@pytest.mark.parametrize("when", ["before the files are touched", "before the commit"])
def test_nothing_left_to_commit_is_no_write(library, monkeypatch, when):
    gone = library.path / "wiki/topics/gone.md"
    gone.write_bytes(b"here, then gone\n")
    log = (library.path / "log.md").read_bytes()

    def take_back():  # Kover undid every change after the library saw them
        git("checkout", "--", ".", cwd=library.path)  # log.md and the indexes as they were
        gone.unlink(missing_ok=True)

    if when == "before the files are touched":
        written = library._write_manifest

        def withdrawn(manifest):
            written(manifest)
            os.remove(gone)

        monkeypatch.setattr(library, "_write_manifest", withdrawn)
    else:
        committed = library.git.commit_all

        def withdrawn(message, instant):
            take_back()
            return committed(message, instant)

        monkeypatch.setattr(library.git, "commit_all", withdrawn)
    assert library.sync() == 1 and (library.path / "log.md").read_bytes() == log
    assert names(library.path / ".lore") == [] and git("status", "--porcelain", cwd=library.path) == ""
    assert len(library.history()) == 1


@pytest.mark.parametrize("changed", ["log.md", "raw/articles/_index.md"])
def test_a_change_of_log_md_or_of_an_index_alone_is_committed(library, changed):
    """Only a file the library writes itself was changed by hand. That is not a change taken back:
    it is committed like any other, or it would stay uncommitted and refuse every ``apply``."""
    first = library.history()[0]["commit"]
    if changed == "log.md":
        with open(library.path / changed, "ab") as handle:
            handle.write(b"\n## [2026-12-20] note | written by hand\n")
        theirs = [
            {"date": "2026-12-20", "operation": "note", "description": "written by hand", "previous": None}
        ]
    else:
        hand(library, changed, b"a line added by hand at the end\n")
        theirs = []
    assert library.sync() == 2  # one commit
    assert git("status", "--porcelain", cwd=library.path) == "" and names(library.path / ".lore") == []
    assert library.log() == [
        {"date": "2026-12-20", "operation": "init", "description": "Wiki initialized", "previous": None},
        *theirs,
        {
            "date": "2026-12-20",
            "operation": "sync",
            "description": "0 files changed outside LoreLibrary",
            "previous": first,
        },
    ]
    assert library.apply({"raw/notes/x.md": b"x\n"}, "ingest", "x")[0] == 3  # the library still takes writes


def test_a_failed_add_in_sync_is_an_ordinary_failure(library, monkeypatch):
    """No commit was asked for: Git is not asked whether it was made, and the library stays usable."""
    raw, _ = filled(library)
    hand(library, raw, (library.path / raw).read_bytes() + b"third line\n")
    hand(library, "wiki/topics/new.md", b"new article\n")
    log = (library.path / "log.md").read_bytes()
    original, asked = library.git.command, []

    def failing(arguments, instant=None, check=True):  # add fails; log would fail as well
        asked.append(arguments[0])
        if arguments[0] in ("add", "log"):
            raise LibraryError("git-failed", "injected failure")
        return original(arguments, instant, check)

    monkeypatch.setattr(library.git, "command", failing)
    with pytest.raises(LibraryError) as refused:
        library.sync()
    assert refused.value.reason == "git-failed" and "commit" not in asked
    monkeypatch.undo()
    assert (library.path / raw).read_bytes().endswith(b"third line\n") and (
        library.path / "wiki/topics/new.md"
    ).exists()
    assert (library.path / "log.md").read_bytes() == log and names(library.path / ".lore") == []
    assert library.sync() == 4 and git("status", "--porcelain", cwd=library.path) == ""


@pytest.mark.parametrize(
    "how", ["that cannot be read", "without a wiki_id", "with the wiki_id of another library"]
)
def test_a_config_md_that_names_another_library_or_none_stops_sync_before_anything_is_touched(library, how):
    """The identity is read first, as it is before ``apply``. Were it read only when the index of the
    library is written, the digests renewed before that would stay, and a ``config.md`` that can be
    read but names no library, or another one, would be committed."""
    raw, _ = filled(library)
    hand(library, raw, (library.path / raw).read_bytes() + b"third line\n")  # its digest sync renews
    hand(library, "wiki/topics/new.md", b"new article\n")
    identity = (library.path / "config.md").read_bytes()
    another = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"  # a well-formed wiki_id, that of no library
    broken = {
        "that cannot be read": identity.replace(b"---\n\n# Wiki", b"tags:\n  a: b\n---\n\n# Wiki"),
        "without a wiki_id": identity.replace(b"wiki_id: ", b"identity: "),
        "with the wiki_id of another library": identity.replace(
            library.config()["wiki_id"].encode(), another.encode()
        ),
    }[how]
    hand(library, "config.md", broken)
    before = tree(library.path)
    with pytest.raises(LibraryError) as refused:
        library.sync()
    assert refused.value.reason == "not-a-library"
    assert tree(library.path) == before  # every file as it was, log.md and the digest of the raw file too
    assert git("status", "--porcelain", cwd=library.path).splitlines() == [
        " M config.md",
        f" M {raw}",
        "?? wiki/topics/new.md",
    ]  # what Kover changed by hand, and nothing else
    hand(library, "config.md", identity)  # put right, the library syncs as usual
    assert library.revision() == 3  # the refused sync was no write
    assert library.sync() == 4 and git("status", "--porcelain", cwd=library.path) == ""


def test_what_obsidian_writes_on_its_own_is_not_committed_and_does_not_stop_apply(library):
    raw = stored(library, "rules.md", FIRST)
    hand(library, ".obsidian/workspace.json", b"{}\n")
    (library.path / ".obsidian/plugins/example").mkdir(parents=True)
    hand(library, ".obsidian/plugins/example/main.js", b"//\n")
    assert library.apply({raw: b"changed\n"}, "ingest", "x")[0] == 3
    library.sync()
    assert [path for path in tracked(library) if path.startswith(".obsidian/")] == sorted(
        [".obsidian/app.json", ".obsidian/appearance.json", ".obsidian/graph.json"]
    )


def directory(library, tmp_path, where):
    """A repository of its own inside the library: its ``.git`` is a directory."""
    place = library.path / where
    place.parent.mkdir(parents=True, exist_ok=True)
    code_repository(place)
    (place / "file.txt").write_text("inside the nested repository", encoding="utf-8")


def linked(library, tmp_path, where):
    """A linked worktree of the library itself, moved into the library: its ``.git`` is a file."""
    worktree = tmp_path / "worktree"
    git("worktree", "add", "--quiet", str(worktree), "-b", "side", cwd=library.path)
    shutil.move(str(worktree), library.path / where)


@pytest.mark.parametrize("where, make", [("inbox/tool", directory), ("tool", directory), ("linked", linked)])
def test_a_nested_repository_stops_sync_until_it_is_moved_out(tmp_path, monkeypatch, where, make):
    monkeypatch.setattr(library_disk, "today", lambda: DAY)
    library = DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())
    try:
        head = library.history()[0]["commit"]
        make(library, tmp_path, where)
        with pytest.raises(LibraryError) as refused:
            library.sync()
        assert refused.value.reason == "nested-repository"
        assert where + "/" in str(refused.value) and ".git" in str(refused.value)  # which, and what to do
        assert library.history()[0]["commit"] == head and names(library.path / ".lore") == []
        shutil.rmtree(library.path / where)
        git("worktree", "prune", cwd=library.path)
        assert library.sync() == 1 and git("status", "--porcelain", cwd=library.path) == ""
    finally:
        library.close()


def test_an_empty_git_directory_or_one_pointing_nowhere_is_no_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(library_disk, "today", lambda: DAY)
    library = DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())
    try:
        for where, dot_git in (("empty", "directory"), ("dangling", "file")):
            place = library.path / "inbox" / where
            (place / ".git").mkdir(parents=True)
            if dot_git == "file":
                (place / ".git").rmdir()
                (place / ".git").write_text("gitdir: /nonexistent/path\n", encoding="utf-8")
            (place / "file.txt").write_text("an ordinary file", encoding="utf-8")
        library.sync()
        assert git("status", "--porcelain", cwd=library.path) == ""
        assert [path for path in tracked(library) if path.startswith("inbox/")] == [
            "inbox/dangling/file.txt",
            "inbox/empty/file.txt",
        ]
    finally:
        library.close()
