"""A personal library on disk (LL-L2a): one directory that is one Git repository.

The tests use real Git in temporary directories outside every repository: no database, no service.
They cover the writes of the module, the state a failed write leaves behind, and the refusals.
"""

import json
import shutil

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
