"""A personal library on disk (LL-L2a): one directory that is one Git repository.

The tests use real Git in temporary directories outside every repository: no database, no service.
They cover the writes of the module, the state a failed write leaves behind, and the refusals.
"""

import json
import os
import shutil
import subprocess
import sys
from itertools import count
from pathlib import Path

import pytest
from library_tools import article, clock, git, sha256, state, tree

from lore_library import library_disk
from lore_library.library_disk import DiskLibrary
from lore_library.library_git import LibraryError

FIRST = "11111111-2222-4333-8444-555555555555"
SECOND = "21111111-2222-4333-8444-555555555555"
ORIGINAL = b"first line\nsecond line\n"
TIME = "2026-12-19T08:00:{:02d}Z"


def at(seconds):
    return TIME.format(seconds)


@pytest.fixture
def library(tmp_path):
    library = DiskLibrary.create(tmp_path / "notes", name="Notes", description="d", clock=clock())
    try:
        yield library
    finally:
        library.close()


@pytest.fixture
def published(library):
    """A library with one original and a Wiki of two articles."""
    library.ingest("rules.md", ORIGINAL, source_id=FIRST)
    library.publish([article("01-rules.md", "# Rules v1\n"), article("02-old.md", "# Old\n")])
    return library


def names(directory):
    return sorted(path.name for path in directory.iterdir())


def wiki_names(library):
    return names(library.path / "wiki")


# ---- create and ingest ----------------------------------------------------------------


def test_create_leaves_the_layout_and_one_commit(library):
    path = library.path
    info = {
        "id": library.info()["id"],
        "name": "Notes",
        "description": "d",
        "status": "active",
        "revision": 1,
    }
    assert library.info() == info
    assert json.loads((path / "library.json").read_text(encoding="utf-8")) == info
    assert names(path) == [".git", ".gitignore", ".lore", "library.json", "log.md", "raw", "wiki"]
    assert (path / ".gitignore").read_bytes() == b".lore/\n"
    assert git("ls-files", cwd=path).splitlines() == [".gitignore", "library.json", "log.md"]
    assert [(entry["operation"], entry["summary"], entry["time"]) for entry in library.history()] == [
        ("create", "Notes", at(0))
    ]
    reopened = DiskLibrary.open(path, clock=clock())
    try:
        assert reopened.info() == info
        assert reopened.sources() == [] and reopened.articles() == []
    finally:
        reopened.close()


def test_create_refuses_a_path_that_exists(tmp_path):
    path = tmp_path / "notes"
    path.mkdir()
    (path / "keep").write_text("kept", encoding="utf-8")
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.create(path, name="Notes", clock=clock())
    assert refused.value.reason == "library-not-created"
    assert names(path) == ["keep"]


def test_ingest_is_one_commit_and_the_bytes_do_not_change(library):
    data = b"h1\nh2\n\nh3"  # four lines: no trailing newline
    record = library.ingest("rules.md", data, source_id=FIRST)
    stored = library.path / "raw" / FIRST
    assert record == {
        "filename": "rules.md",
        "format": "md",
        "version": 1,
        "byte_size": len(data),
        "line_count": 4,
        "sha256": sha256(data),
        "created_at": at(1),
    }
    assert (stored / "original").read_bytes() == data
    assert json.loads((stored / "source.json").read_text(encoding="utf-8")) == record
    assert library.source(FIRST) == data
    assert library.sources() == [record]
    assert git("ls-tree", "-r", "--name-only", "HEAD", cwd=library.path).splitlines() == [
        ".gitignore",
        "library.json",
        "log.md",
        f"raw/{FIRST}/original",
        f"raw/{FIRST}/source.json",
    ]
    assert (
        git("show", "--stat", "--format=%s", "HEAD", cwd=library.path).splitlines()[0] == "ingest: rules.md"
    )
    assert git("log", "-1", "--format=%cI", cwd=library.path).strip() == at(1)
    assert library.info()["revision"] == 2


def test_an_original_is_never_replaced(library):
    library.ingest("rules.md", ORIGINAL, source_id=FIRST)
    before = state(library.path)
    with pytest.raises(LibraryError) as refused:
        library.ingest("other.md", b"other\n", source_id=FIRST)
    assert refused.value.reason == "source-exists"
    assert state(library.path) == before


@pytest.mark.parametrize("filename, data", [("rules.txt", b"x\n"), ("rules", b"x\n"), ("rules.md", "text")])
def test_what_cannot_be_an_original_is_refused(library, filename, data):
    before = state(library.path)
    with pytest.raises(LibraryError) as refused:
        library.ingest(filename, data)
    assert refused.value.reason == "invalid-source"
    assert state(library.path) == before


@pytest.mark.parametrize("where", ["the record", "the commit"])
def test_a_failed_ingest_leaves_the_library_as_it_was(published, monkeypatch, where):
    library = published
    before = state(library.path)
    if where == "the record":
        original = library_disk._write

        def failing_write(parent, name, data):
            if name == library_disk.SOURCE:
                raise OSError(28, "injected: no space left")
            return original(parent, name, data)

        monkeypatch.setattr(library_disk, "_write", failing_write)
        expected = "io-failure"
    else:
        original = library.git.command

        def failing_command(arguments, instant=None, check=True):
            if arguments[0] == "commit":
                raise LibraryError("git-failed", "injected failure")
            return original(arguments, instant, check)

        monkeypatch.setattr(library.git, "command", failing_command)
        expected = "git-failed"
    with pytest.raises(LibraryError) as refused:
        library.ingest("plan.csv", b"a,b\n1,2\n", source_id=SECOND)
    assert refused.value.reason == expected
    assert state(library.path) == before
    assert not (library.path / "raw" / SECOND).exists()
    assert names(library.path / ".lore") == []
    monkeypatch.undo()
    library.ingest("plan.csv", b"a,b\n1,2\n", source_id=SECOND)  # the library still takes writes
    assert library.source(SECOND) == b"a,b\n1,2\n"


# ---- publish -------------------------------------------------------------------------


def test_publish_is_one_commit_and_reads_back(library):
    library.ingest("rules.md", ORIGINAL, source_id=FIRST)
    library.ingest("plan.csv", b"a,b\n1,2\n", source_id=SECOND)
    before = library.history()[0]["commit"]
    verify_seen = {}

    def verify(staging):
        verify_seen["names"] = names(staging)
        verify_seen["rules"] = (staging / "01-rules.md").read_text(encoding="utf-8")

    use = article("02-use.md", "# Use\n\nText.\n", title="Use", citations=2, unverified=1)
    metadata = library.publish([use, article("01-rules.md", "# Rules\n\nText.\n")], verify)
    assert verify_seen == {"names": ["01-rules.md", "02-use.md"], "rules": "# Rules\n\nText.\n"}
    assert [entry["filename"] for entry in metadata] == ["01-rules.md", "02-use.md"]  # file order
    assert metadata[1] == {
        "filename": "02-use.md",
        "title": "Use",
        "citations": 2,
        "unverified": 1,
        "created_at": at(3),
        "sha256": sha256(b"# Use\n\nText.\n"),
    }
    assert library.articles() == metadata
    assert json.loads((library.path / "wiki" / "_articles.json").read_text(encoding="utf-8")) == metadata
    assert library.article("01-rules.md") == "# Rules\n\nText.\n"
    assert library.article("02-use.md") == "# Use\n\nText.\n"
    assert wiki_names(library) == ["01-rules.md", "02-use.md", "_articles.json"]
    history = library.history()
    assert len(history) == 4 and history[0]["commit"] != before
    assert (history[0]["operation"], history[0]["summary"], history[0]["time"]) == (
        "publish",
        "2 article(s)",
        at(3),
    )
    with pytest.raises(LibraryError) as missing:
        library.article("03-none.md")
    assert missing.value.reason == "article-not-found"


def test_publish_replaces_the_whole_wiki_and_can_empty_it(library):
    library.publish([article("01-rules.md", "# Rules v1\n")])
    first = library.history()[0]["commit"]
    library.publish([article("01-rules.md", "# Rules v2\n"), article("02-use.md", "# Use\n")])
    assert library.article("01-rules.md") == "# Rules v2\n"
    library.publish([article("03-plan.md", "# Plan\n")])
    assert wiki_names(library) == ["03-plan.md", "_articles.json"]
    assert [entry["filename"] for entry in library.articles()] == ["03-plan.md"]
    with pytest.raises(LibraryError) as gone:
        library.article("01-rules.md")
    assert gone.value.reason == "article-not-found"
    library.publish([])
    assert wiki_names(library) == ["_articles.json"] and library.articles() == []
    assert library.wiki_at(first)["articles"] == {"01-rules.md": "# Rules v1\n"}


def test_the_wiki_of_a_commit_can_be_read(library):
    library.publish([article("01-rules.md", "# Rules v1\n")])
    first = library.history()[0]["commit"]
    library.publish([article("01-rules.md", "# Rules v2\n"), article("02-use.md", "# Use\n")])
    second = library.history()[0]["commit"]
    earlier = library.wiki_at(first)
    assert earlier["articles"] == {"01-rules.md": "# Rules v1\n"}
    assert [entry["filename"] for entry in earlier["metadata"]] == ["01-rules.md"]
    assert set(library.wiki_at(second)["articles"]) == {"01-rules.md", "02-use.md"}
    assert library.wiki_at(first[:7])["articles"] == {"01-rules.md": "# Rules v1\n"}  # an abbreviated id
    with pytest.raises(LibraryError) as refused:
        library.wiki_at("--output=/dev/null")
    assert refused.value.reason == "invalid-revision"


def refuse_verify(staging):
    assert names(staging) == ["01-rules.md", "03-new.md"]  # the complete next Wiki is there to be checked
    raise ValueError("citation check failed")


def fail_commit(original):
    def command(arguments, instant=None, check=True):
        if arguments[0] == "commit":  # the files were staged already: the restore point must undo that
            raise LibraryError("git-failed", "injected failure")
        return original(arguments, instant, check)

    return command


def fail_once_on_articles(original):
    """Let the write of the new ``_articles.json`` fail: the articles were moved into place already."""

    def write(parent, name, data):
        if name == library_disk.ARTICLES and "03-new.md" in data.decode():
            raise OSError(28, "injected: no space left")
        return original(parent, name, data)

    return write


@pytest.mark.parametrize("where", ["verification", "during the swap", "the commit"])
def test_a_failed_publish_leaves_the_library_as_it_was(published, monkeypatch, where):
    library = published
    before = state(library.path)
    following = [article("01-rules.md", "# Rules v2\n"), article("03-new.md", "# New\n")]
    options = {}
    if where == "verification":
        options["verify"] = refuse_verify
        failure = ValueError  # the caller's own exception, unchanged
    elif where == "during the swap":
        monkeypatch.setattr(library_disk, "_write", fail_once_on_articles(library_disk._write))
        failure = LibraryError
    else:
        monkeypatch.setattr(library.git, "command", fail_commit(library.git.command))
        failure = LibraryError
    with pytest.raises(failure) as refused:
        library.publish(following, **options)
    if where == "verification":
        assert str(refused.value) == "citation check failed"
    else:
        assert refused.value.reason == {"during the swap": "io-failure", "the commit": "git-failed"}[where]
    assert state(library.path) == before
    assert wiki_names(library) == ["01-rules.md", "02-old.md", "_articles.json"]
    assert library.article("01-rules.md") == "# Rules v1\n" and library.article("02-old.md") == "# Old\n"
    assert names(library.path / ".lore") == []
    monkeypatch.undo()
    library.publish(following)  # the library still takes writes
    assert wiki_names(library) == ["01-rules.md", "03-new.md", "_articles.json"]


def lose_the_commit_id(original):
    """Git makes the commit; its id cannot be read afterwards."""
    committed = []

    def command(arguments, instant=None, check=True):
        if arguments[0] == "commit":
            committed.append(True)
        elif arguments[:2] == ("rev-parse", "HEAD") and committed:
            raise LibraryError("git-unavailable", "injected failure")
        return original(arguments, instant, check)

    return command


@pytest.mark.parametrize("write", ["ingest", "publish"])
def test_a_commit_that_may_exist_is_never_undone(published, monkeypatch, write):
    library = published
    before = library.history()[0]["commit"]
    monkeypatch.setattr(library.git, "command", lose_the_commit_id(library.git.command))
    with pytest.raises(LibraryError) as refused:
        if write == "ingest":
            library.ingest("plan.csv", b"a,b\n1,2\n", source_id=SECOND)
        else:
            library.publish([article("03-new.md", "# New\n")])
    assert refused.value.reason == "commit-outcome-unknown"
    monkeypatch.undo()
    assert library.history()[0]["commit"] != before  # the commit exists: its files belong to it
    assert library.info()["revision"] == 4  # the third write of the library was counted
    assert library.log()[-1]["commit"] == before  # its line is missing: the write reported a failure
    if write == "ingest":
        assert library.source(SECOND) == b"a,b\n1,2\n"
        assert wiki_names(library) == ["01-rules.md", "02-old.md", "_articles.json"]
    else:
        assert wiki_names(library) == ["03-new.md", "_articles.json"]


def test_history_and_log_name_every_write(library):
    library.ingest("rules.md", ORIGINAL, source_id=FIRST)
    library.publish([article("01-rules.md", "# Rules\n")])
    history = library.history()
    assert [(entry["operation"], entry["summary"]) for entry in history] == [
        ("publish", "1 article(s)"),
        ("ingest", "rules.md"),
        ("create", "Notes"),
    ]
    assert [entry["time"] for entry in history] == [at(2), at(1), at(0)]
    records = library.log()
    assert [(record["time"], record["operation"], record["commit"]) for record in records] == [
        (entry["time"], entry["operation"], entry["commit"]) for entry in reversed(history)
    ]
    lines = (library.path / "log.md").read_text(encoding="utf-8").splitlines()
    assert lines == [f"- {record['time']} {record['operation']} {record['commit']}" for record in records]


def test_what_someone_else_staged_stays_outside_the_commit(library):
    """A file someone staged by hand is neither committed nor unstaged by a write of the library."""
    (library.path / "notes.txt").write_text("mine", encoding="utf-8")
    git("add", "notes.txt", cwd=library.path)
    library.ingest("rules.md", ORIGINAL, source_id=FIRST)
    assert git("show", "--name-only", "--format=", "HEAD", cwd=library.path).splitlines() == [
        "library.json",
        f"raw/{FIRST}/original",
        f"raw/{FIRST}/source.json",
    ]
    assert sorted(git("status", "--porcelain", cwd=library.path).splitlines()) == [
        " M log.md",
        "A  notes.txt",
    ]


def test_a_write_interrupted_by_a_crash_blocks_later_writes(library):
    staging = library.path / "wiki" / library_disk.STAGING
    staging.mkdir()
    for write in (
        lambda: library.ingest("rules.md", ORIGINAL, source_id=FIRST),
        lambda: library.publish([article("01-rules.md", "# Rules\n")]),
    ):
        with pytest.raises(LibraryError) as refused:
            write()
        assert refused.value.reason == "unfinished-write"
    assert library.info()["revision"] == 1 and library.sources() == []  # reads still work
    staging.rmdir()
    (library.path / ".lore" / "index.abc").write_bytes(b"")
    with pytest.raises(LibraryError) as refused:
        library.ingest("rules.md", ORIGINAL, source_id=FIRST)
    assert refused.value.reason == "unfinished-write"


@pytest.mark.parametrize(
    "articles",
    [
        ["01-a.md"],
        [article("1-a.md", "x")],
        [article("01-A.md", "x")],
        [article("01-a_b.md", "x")],
        [article("../01-a.md", "x")],
        [article("01-a.md", "x"), article("01-a.md", "y")],
        [article("01-a.md", "x", title=" ")],
        [article("01-a.md", "x", citations=-1)],
        [article("01-a.md", "x", unverified=True)],
        [{**article("01-a.md", "x"), "content": b"bytes"}],
        [{key: value for key, value in article("01-a.md", "x").items() if key != "unverified"}],
    ],
)
def test_articles_that_cannot_be_stored_are_refused_before_anything_is_written(library, articles):
    before = state(library.path)
    with pytest.raises(LibraryError) as refused:
        library.publish(articles)
    assert refused.value.reason == "invalid-article"
    assert state(library.path) == before


# ---- integrity and links --------------------------------------------------------------


def test_original_bytes_that_changed_are_refused(library):
    library.ingest("rules.md", ORIGINAL, source_id=FIRST)
    (library.path / "raw" / FIRST / "original").write_bytes(b"changed\n")
    with pytest.raises(LibraryError) as refused:
        library.source(FIRST)
    assert refused.value.reason == "source-integrity-failure"


def test_a_missing_original_is_not_found(library):
    with pytest.raises(LibraryError) as refused:
        library.source(FIRST)
    assert refused.value.reason == "source-not-found"
    with pytest.raises(LibraryError) as refused:
        library.source("../outside")
    assert refused.value.reason == "source-not-found"


@pytest.mark.parametrize(
    "replaced, action",
    [
        ("library", lambda library: library.ingest("rules.md", ORIGINAL, source_id=FIRST)),
        ("library.json", None),
        ("raw", lambda library: library.ingest("rules.md", ORIGINAL, source_id=FIRST)),
        ("source", lambda library: library.sources()),
        ("original", lambda library: library.source(FIRST)),
        ("source.json", lambda library: library.sources()),
        ("wiki", lambda library: library.publish([article("01-rules.md", "# Rules\n")])),
        ("article", lambda library: library.publish([article("01-rules.md", "# Rules\n")])),
    ],
)
def test_a_symbolic_link_below_the_library_is_refused_and_not_followed(tmp_path, replaced, action):
    outside = tmp_path / "outside"
    target = outside / replaced
    target.mkdir(parents=True)
    if replaced in {"original", "source.json", "article"}:
        target.rmdir()
        target.write_text("outside", encoding="utf-8")
    library = DiskLibrary.create(tmp_path / "notes", name="Notes", clock=clock())
    library.ingest("rules.md", ORIGINAL, source_id=FIRST)
    library.close()
    path = library.path
    link = {
        "library": tmp_path / "link",
        "library.json": path / "library.json",
        "raw": path / "raw",
        "source": path / "raw" / FIRST,
        "original": path / "raw" / FIRST / "original",
        "source.json": path / "raw" / FIRST / "source.json",
        "wiki": path / "wiki",
        "article": path / "wiki" / "01-rules.md",
    }[replaced]
    if replaced == "library":
        link.symlink_to(path, target_is_directory=True)
    else:
        if link.is_dir() and not link.is_symlink():
            shutil.rmtree(link)
        elif link.exists():
            link.unlink()
        link.symlink_to(target, target_is_directory=target.is_dir())
    before = tree(outside)
    with pytest.raises(LibraryError):
        library = DiskLibrary.open(link, clock=clock())
        action(library)
    assert tree(outside) == before


@pytest.mark.parametrize("below", [1, 2, 3])
def test_a_link_at_any_level_above_the_library_is_refused(tmp_path, below):
    """Not only the library itself: a link one, two or three levels above it, with real
    directories in between."""
    real = tmp_path / "real"
    (real / "one" / "two").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    above = ["one", "two"][: below - 1]
    through, direct = link.joinpath(*above, "notes"), real.joinpath(*above, "notes")
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.create(through, name="Notes", clock=clock())
    assert refused.value.reason == "symbolic-link"
    assert not direct.exists() and names(real / "one" / "two") == []
    DiskLibrary.create(direct, name="Notes", clock=clock()).close()
    before = tree(direct)
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.open(through, clock=clock())
    assert refused.value.reason == "symbolic-link"
    assert tree(direct) == before


def test_a_level_above_the_library_that_becomes_a_link_is_refused(tmp_path):
    """The library was opened through real directories; one of them is replaced by a link afterwards."""
    holder = tmp_path / "holder"
    holder.mkdir()
    library = DiskLibrary.create(holder / "notes", name="Notes", clock=clock())
    try:
        library.ingest("rules.md", ORIGINAL, source_id=FIRST)
        moved = tmp_path / "moved"
        holder.rename(moved)
        holder.symlink_to(moved, target_is_directory=True)
        before = state(moved / "notes")
        for step in (
            lambda: library.source(FIRST),
            lambda: library.ingest("plan.csv", b"a,b\n1,2\n", source_id=SECOND),
        ):
            with pytest.raises(LibraryError) as refused:
                step()
            assert refused.value.reason == "symbolic-link"
        assert state(moved / "notes") == before
    finally:
        library.close()


# ---- a write ended by a hard exit ------------------------------------------------------


HARD_EXIT = 93
CRASHING_WRITE = """
import os
import sys
from datetime import UTC, datetime

from lore_library import library_disk
from lore_library.library_disk import DiskLibrary

path, where, step = sys.argv[1:4]
library = DiskLibrary.open(path, clock=lambda: datetime(2026, 12, 19, 9, tzinfo=UTC))
write, command = library_disk._write, library.git.command


def crashing_write(parent, name, data):
    if step == "before the record" and name == library_disk.SOURCE:
        os._exit(93)
    write(parent, name, data)


def crashing_command(arguments, instant=None, check=True):
    if arguments[0] == "commit":
        if step == "before the commit":
            os._exit(93)
        command(arguments, instant, check)
        os._exit(93)
    return command(arguments, instant, check)


def entry(filename, title, content, citations):
    return {"filename": filename, "title": title, "content": content, "citations": citations, "unverified": 0}


library_disk._write, library.git.command = crashing_write, crashing_command
if where == "ingest":
    library.ingest("plan.csv", b"a,b\\n1,2\\n", source_id="21111111-2222-4333-8444-555555555555")
else:
    library.publish(
        [entry("01-rules.md", "Rules", "# Rules v2\\n", 3), entry("03-new.md", "New", "# New\\n", 0)]
    )
"""


def hard_exit(path, where, step):
    """Run one write in a process that ends at ``step``; return the exit status of that process."""
    root = Path(library_disk.__file__).resolve().parent.parent
    result = subprocess.run(
        [sys.executable, "-c", CRASHING_WRITE, str(path), where, step],
        cwd=path.parent,
        env={**os.environ, "PYTHONPATH": str(root)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == HARD_EXIT, result.stderr
    return result.returncode


EARLIER_WIKI = {"01-rules.md": "# Rules v1\n", "02-old.md": "# Old\n"}
SWAPPED = [  # staged for the commit when the process ends before it
    "D  wiki/02-old.md",
    "M  library.json",
    "M  wiki/01-rules.md",
    "M  wiki/_articles.json",
    "A  wiki/03-new.md",
]
# The withdrawn articles in wiki/.previous; an empty directory such as wiki/.staging is not reported.
WITHDRAWN = [f"?? wiki/.previous/{name}" for name in ("01-rules.md", "02-old.md", "_articles.json")]
STORED = [f"A  raw/{SECOND}/original", f"A  raw/{SECOND}/source.json"]  # staged for the commit


@pytest.mark.parametrize(
    "where, step, changed, untracked, unserved",
    [
        ("publish", "before the commit", SWAPPED, WITHDRAWN, ["info", "articles", "article"]),
        ("publish", "after the commit", [], WITHDRAWN, ["info", "articles", "article"]),  # not cleaned up
        ("ingest", "before the record", [], [f"?? raw/{SECOND}/original"], ["sources"]),
        ("ingest", "before the commit", ["M  library.json", *STORED], [], ["info", "sources"]),
    ],
)
def test_no_read_serves_what_a_hard_exit_left_without_its_commit(
    published, where, step, changed, untracked, unserved
):
    """The process ends where the write stands between its files and its commit (or just after it)."""
    path = published.path
    served = {
        "info": published.info(),
        "articles": published.articles(),
        "article": published.article("01-rules.md"),
        "sources": published.sources(),
        "source": published.source(FIRST),
    }
    before = state(path)
    assert hard_exit(path, where, step) == HARD_EXIT
    after = state(path)
    assert sorted(after["status"].splitlines()) == sorted([*changed, " M log.md", *untracked])
    reopened = DiskLibrary.open(path, clock=clock())
    try:
        committed = step == "after the commit"
        assert (after["head"] != before["head"]) is committed
        assert after["commits"] == str(int(before["commits"]) + committed)
        assert len(reopened.log()) == 3  # the line of the write that did not end is missing
        reads = {
            "info": (reopened.info, served["info"]),
            "articles": (reopened.articles, served["articles"]),
            "article": (lambda: reopened.article("01-rules.md"), served["article"]),
            "sources": (reopened.sources, served["sources"]),
            "source": (lambda: reopened.source(FIRST), served["source"]),
        }
        for name, (read, expected) in reads.items():
            if name in unserved:
                with pytest.raises(LibraryError, match="unfinished-write"):
                    read()
            else:
                assert read() == expected  # what was committed before is still what a read returns
        if where == "ingest":
            with pytest.raises(LibraryError, match="unfinished-write"):
                reopened.source(SECOND)  # the original of the write that did not end
        else:
            with pytest.raises(LibraryError, match="source-not-found"):
                reopened.source(SECOND)
        expected = {"01-rules.md": "# Rules v2\n", "03-new.md": "# New\n"} if committed else EARLIER_WIKI
        assert reopened.wiki_at(after["head"])["articles"] == expected  # history names what HEAD holds
        with pytest.raises(LibraryError, match="unfinished-write"):
            reopened.ingest("plan.csv", b"a,b\n1,2\n", source_id=SECOND)
    finally:
        reopened.close()


# ---- a write whose undoing fails ------------------------------------------------------


def disk_fills_up(made, original):
    """Let every write of article metadata and of ``library.json`` fail once ``made`` of them were made.

    The write itself gets as far as it can; the disk is full before the commit and stays so while the
    write is being undone.
    """
    writes = count()

    def write(parent, name, data):
        if name in (library_disk.ARTICLES, library_disk.INFO) and next(writes) >= made:
            raise OSError(28, "injected: no space left")
        return original(parent, name, data)

    return write


def test_the_undoing_of_a_failed_publish_writes_nothing(published, monkeypatch):
    """The new metadata and the new ``library.json`` were written; the disk is full when the commit fails."""
    library = published
    before = state(library.path)
    monkeypatch.setattr(library.git, "command", fail_commit(library.git.command))
    monkeypatch.setattr(library_disk, "_write", disk_fills_up(2, library_disk._write))
    with pytest.raises(LibraryError) as refused:
        library.publish([article("01-rules.md", "# Rules v2\n"), article("03-new.md", "# New\n")])
    assert refused.value.reason == "git-failed"
    assert state(library.path) == before  # undone by moves and removals: nothing more could fail
    assert names(library.path / ".lore") == []
    assert library.article("01-rules.md") == "# Rules v1\n" and library.article("02-old.md") == "# Old\n"


def test_the_undoing_of_a_failed_ingest_writes_nothing(published, monkeypatch):
    library = published
    before = state(library.path)
    monkeypatch.setattr(library.git, "command", fail_commit(library.git.command))
    monkeypatch.setattr(library_disk, "_write", disk_fills_up(1, library_disk._write))
    with pytest.raises(LibraryError) as refused:
        library.ingest("plan.csv", b"a,b\n1,2\n", source_id=SECOND)
    assert refused.value.reason == "git-failed"
    assert state(library.path) == before
    assert not (library.path / "raw" / SECOND).exists() and names(library.path / ".lore") == []
    monkeypatch.undo()
    library.ingest("plan.csv", b"a,b\n1,2\n", source_id=SECOND)  # the library still takes writes
    assert library.source(SECOND) == b"a,b\n1,2\n"


def fail_to_put_back(name, original):
    """Let the second move of ``name`` fail: the first is a step of the write, the second its undoing."""
    moves = count()

    def rename(source, target, *arguments, **options):
        if source == name == target and next(moves):
            raise OSError(5, "injected: the move back fails")
        return original(source, target, *arguments, **options)

    return rename


STAYS = {  # what stays in wiki/.previous once the undoing stops, and what the Wiki then holds
    "an article": (["02-old.md"], [".previous", "01-rules.md", "_articles.json"]),
    "the metadata": (["_articles.json"], [".previous", "01-rules.md", "02-old.md", "_articles.json"]),
}
MOVED_BACK = {"an article": "02-old.md", "the metadata": library_disk.ARTICLES}
UNSERVED = {
    "an article": ["articles", "article"],
    "the metadata": ["articles", "article"],
    "library.json": ["info"],
}
UNRESTORED = {  # what Git reports, beyond the line of log.md that is always uncommitted
    "an article": [" D wiki/02-old.md", "?? wiki/.previous/02-old.md"],
    "the metadata": [" M wiki/_articles.json", "?? wiki/.previous/_articles.json"],  # the new one stayed
    "library.json": [" M library.json"],
}


@pytest.mark.parametrize("step", ["an article", "the metadata", "library.json"])
def test_a_publish_whose_undoing_fails_leaves_the_part_it_did_not_restore_unserved(
    published, monkeypatch, step
):
    """The commit fails, and while the swap is being undone one move back fails as well."""
    library = published
    path = library.path
    served = {
        "info": library.info(),
        "articles": library.articles(),
        "article": library.article("01-rules.md"),
        "sources": library.sources(),
    }
    before = state(path)
    monkeypatch.setattr(library.git, "command", fail_commit(library.git.command))
    moved = MOVED_BACK.get(step, library_disk.INFO)
    monkeypatch.setattr(os, "rename", fail_to_put_back(moved, os.rename))
    with pytest.raises(LibraryError) as refused:
        library.publish([article("01-rules.md", "# Rules v2\n"), article("03-new.md", "# New\n")])
    assert refused.value.reason == {"library.json": "io-failure"}.get(step, "git-failed")
    monkeypatch.undo()
    after = state(path)
    # No commit was made, the index is the one of before and the line of the write was not added.
    for observed in ("head", "commits", "references", "index"):
        assert after[observed] == before[observed]
    assert sorted(after["status"].splitlines()) == sorted([*before["status"].splitlines(), *UNRESTORED[step]])
    assert len(library.log()) == len(library.history()) == 3
    assert library.sources() == served["sources"] and library.source(FIRST) == ORIGINAL
    assert library.wiki_at(before["head"])["articles"] == EARLIER_WIKI
    earlier = before["files"]["library.json"][2]
    if step == "library.json":
        assert wiki_names(library) == ["01-rules.md", "02-old.md", "_articles.json"]  # the Wiki was undone
        assert names(path / ".lore") == ["library.json"]  # the file of before could not be put back
        assert sha256((path / ".lore" / "library.json").read_bytes()) == earlier
        assert sha256((path / "library.json").read_bytes()) != earlier  # it counts the write that failed
        assert (
            library.articles() == served["articles"] and library.article("01-rules.md") == served["article"]
        )
    else:
        stays, holds = STAYS[step]
        assert names(path / "wiki" / library_disk.PREVIOUS) == stays  # left there, with the earlier bytes
        kept = path / "wiki" / library_disk.PREVIOUS / stays[0]
        assert sha256(kept.read_bytes()) == before["files"][f"wiki/{stays[0]}"][2]
        assert wiki_names(library) == holds
        assert names(path / ".lore") == []
        assert sha256((path / "library.json").read_bytes()) == earlier
        assert library.info() == served["info"]
    unserved_reads = {
        "articles": library.articles,
        "article": lambda: library.article("01-rules.md"),
        "info": library.info,
    }
    for name in UNSERVED[step]:
        with pytest.raises(LibraryError, match="unfinished-write"):
            unserved_reads[name]()
    with pytest.raises(LibraryError, match="unfinished-write"):
        library.publish([article("01-rules.md", "# Rules v3\n")])


def test_an_ingest_whose_library_json_cannot_be_put_back_is_not_served(published, monkeypatch):
    library = published
    path = library.path
    before = state(path)
    monkeypatch.setattr(library.git, "command", fail_commit(library.git.command))
    monkeypatch.setattr(os, "rename", fail_to_put_back(library_disk.INFO, os.rename))
    with pytest.raises(LibraryError) as refused:
        library.ingest("plan.csv", b"a,b\n1,2\n", source_id=SECOND)
    assert refused.value.reason == "io-failure"
    monkeypatch.undo()
    assert not (path / "raw" / SECOND).exists()  # the original of the failed write is gone
    assert names(path / ".lore") == ["library.json"]
    after = state(path)
    for observed in ("head", "commits", "references", "index"):
        assert after[observed] == before[observed]
    with pytest.raises(LibraryError, match="unfinished-write"):
        library.info()
    assert [record["sha256"] for record in library.sources()] == [sha256(ORIGINAL)]
    assert library.article("01-rules.md") == "# Rules v1\n"  # the Wiki was not touched
    with pytest.raises(LibraryError, match="unfinished-write"):
        library.ingest("plan.csv", b"a,b\n1,2\n", source_id=SECOND)


# ---- the text of a write --------------------------------------------------------------


def test_history_names_a_write_however_its_name_separates_lines(tmp_path):
    """U+2028 and U+2029 end a line for ``str.splitlines``; in a name they are characters like any other."""
    name = "Notes\u2028two\u2029lines"
    spelled = DiskLibrary.create(tmp_path / "spelled", name=name, clock=clock())
    try:
        record = spelled.ingest("rules\u2028set.md", ORIGINAL, source_id=FIRST)
        assert [(entry["operation"], entry["summary"]) for entry in spelled.history()] == [
            ("ingest", "rules\u2028set.md"),
            ("create", name),
        ]
        assert spelled.info()["name"] == name and record["filename"] == "rules\u2028set.md"
        assert [entry["operation"] for entry in spelled.log()] == ["create", "ingest"]
    finally:
        spelled.close()


@pytest.mark.parametrize("line", ["-", "- ", "- 2026-12-19T08:00:00Z", "- 2026-12-19T08:00:00Z create"])
def test_a_line_of_the_log_that_is_too_short_is_not_a_log(library, line):
    (library.path / "log.md").write_text(line, encoding="utf-8")
    with pytest.raises(LibraryError) as refused:
        library.log()
    assert refused.value.reason == "not-a-log"
