"""Git rules of a personal library (LL-L2a): the repository is the library directory and nothing else.

The tests use real Git in temporary directories: no database, no service. Git commands of the tests
themselves go through ``library_tools.git`` and name their own committer.
"""

import shutil
from datetime import UTC, date, datetime

import pytest
from library_tools import TEST_COMMITTER, clock, code_repository, git, sha256

from lore_library.library_disk import DiskLibrary, raw_file
from lore_library.library_git import COMMITTER, LibraryError, LibraryGit


def ingest(library, data):
    """Store one upload through ``apply``; return the id of the source, the digest of the upload."""
    path, content = raw_file("notes.md", data, ingested=date(2026, 12, 20))
    library.apply({path: content}, "ingest", "notes.md")
    return sha256(data)


def test_the_repository_is_the_library_directory_with_one_commit(tmp_path):
    library = DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())
    try:
        path = library.path
        assert (path / ".git").is_dir() and not (path / ".git").is_symlink()
        assert LibraryGit(path).run("rev-parse", "--show-toplevel").strip() == str(path.resolve())
        assert LibraryGit(path).run("branch", "--show-current").strip() == "main"
        assert [entry["operation"] for entry in library.history()] == ["init"]
        assert (path / ".gitignore").read_bytes() == (
            b".lore/\n.DS_Store\n.obsidian/*\n!.obsidian/app.json\n!.obsidian/appearance.json\n"
            b"!.obsidian/graph.json\n"
        )
    finally:
        library.close()


def test_a_library_is_not_created_inside_a_code_repository(tmp_path):
    code = code_repository(tmp_path / "code")
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.create(code / "library", name="notes", clock=clock())
    assert refused.value.reason == "library-inside-repository"
    assert not (code / "library").exists()
    assert git("status", "--porcelain", cwd=code) == ""


def test_a_library_inside_a_code_repository_is_refused_when_opened(tmp_path):
    code = code_repository(tmp_path / "code")
    DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock()).close()
    shutil.move(str(tmp_path / "notes"), code / "notes")
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.open(code / "notes")
    assert refused.value.reason == "library-inside-repository"


def test_a_library_is_not_created_inside_the_git_directory_of_a_code_repository(tmp_path):
    """Below ``.git`` Git names no top level; the repository is still there."""
    code = code_repository(tmp_path / "code")
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.create(code / ".git" / "notes", name="notes", clock=clock())
    assert refused.value.reason == "library-inside-repository"
    assert not (code / ".git" / "notes").exists()
    assert git("status", "--porcelain", cwd=code) == ""


def test_a_library_inside_the_git_directory_of_a_code_repository_is_refused_when_opened(tmp_path):
    code = code_repository(tmp_path / "code")
    DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock()).close()
    shutil.move(str(tmp_path / "notes"), code / ".git" / "notes")
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.open(code / ".git" / "notes")
    assert refused.value.reason == "library-inside-repository"
    assert git("rev-parse", "--show-toplevel", cwd=code).strip() == str(code.resolve())


@pytest.mark.parametrize("present", ["nothing", "a config.md", "an empty .git"])
def test_a_directory_that_is_not_a_library_is_refused(tmp_path, present):
    plain = tmp_path / "plain"
    plain.mkdir()
    if present == "a config.md":
        (plain / "config.md").write_text("{}", encoding="utf-8")
    elif present == "an empty .git":
        (plain / ".git").mkdir()
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.open(plain)
    assert refused.value.reason == "not-a-library-repository"


SOURCE_ID = "11111111-2222-4333-8444-555555555555"


def test_the_git_environment_of_the_caller_cannot_redirect_the_library(tmp_path, monkeypatch):
    decoy = code_repository(tmp_path / "decoy")
    git("commit", "--quiet", "--allow-empty", "--message", "decoy", cwd=decoy)
    before = git("rev-parse", "HEAD", cwd=decoy)
    monkeypatch.setenv("GIT_DIR", str(decoy / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(decoy))
    monkeypatch.setenv("GIT_INDEX_FILE", str(decoy / "git-index-decoy"))
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Caller Name")  # read by Git from the environment as well
    library = DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())
    try:
        source_id = ingest(library, b"first\nsecond\n")
        assert library.source(source_id) == b"first\nsecond\n"
        assert [entry["operation"] for entry in library.history()] == ["ingest", "init"]
        identity = f"{COMMITTER[0]} <{COMMITTER[1]}>"
        assert git("log", "--format=%an <%ae>", cwd=library.path).splitlines() == [identity] * 2
    finally:
        library.close()
    assert git("rev-parse", "HEAD", cwd=decoy) == before
    assert git("status", "--porcelain", cwd=decoy) == ""
    assert not (decoy / "git-index-decoy").exists()


def test_the_git_configuration_of_the_machine_is_not_read(tmp_path, monkeypatch):
    home = tmp_path / "home"
    hooks = tmp_path / "hooks"
    home.mkdir()
    hooks.mkdir()
    marker, alias = tmp_path / "hook-ran", tmp_path / "alias-ran"
    (hooks / "pre-commit").write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    (hooks / "pre-commit").chmod(0o755)
    configuration = home / ".gitconfig"
    configuration.write_text(
        "[core]\n"
        f"\thooksPath = {hooks}\n"
        "[user]\n"
        "\tname = Someone Else\n"
        "\temail = someone@example.invalid\n"
        "[commit]\n"
        "\tgpgsign = true\n"
        "[alias]\n"
        f"\tcommit = !touch {alias}\n"
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(configuration))  # a redirected global file is not read either
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "xdg"))
    library = DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())
    try:
        ingest(library, b"first\n")
    finally:
        library.close()
    assert not marker.exists() and not alias.exists()
    identity = f"{COMMITTER[0]} <{COMMITTER[1]}>"
    log = git("log", "--format=%an <%ae> | %cn <%ce>", cwd=library.path).splitlines()
    assert log == [identity + " | " + identity] * 2
    assert "gpgsig" not in git("cat-file", "-p", "HEAD", cwd=library.path).split("\n\n")[0]


def test_the_tests_name_their_own_committer(tmp_path):
    """A commit the tests make carries the committer the tests name, whatever the machine configured."""
    code = code_repository(tmp_path / "code")
    git("commit", "--quiet", "--allow-empty", "--message", "fixture", cwd=code)
    assert git("log", "--format=%cn <%ce>", cwd=code).strip() == f"{TEST_COMMITTER[0]} <{TEST_COMMITTER[1]}>"


INSTANT = datetime(2026, 12, 19, 9, tzinfo=UTC)


def test_commit_all_takes_what_a_path_cannot_name(tmp_path):
    """A staged deletion, a file added to the index and deleted again, an untracked file and a change
    that was never staged: one commit holds them all, and the work tree is clean afterwards."""
    library = DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())
    try:
        path, notes = library.path, library.path / "raw" / "notes"
        for name in ("gone.md", "vanished.md", "kept.md"):
            (notes / name).write_bytes(b"old\n")
        library.git.commit_all("three files", INSTANT)
        git("rm", "--quiet", "raw/notes/gone.md", cwd=path)  # D
        (notes / "vanished.md").write_bytes(b"changed\n")
        git("add", "raw/notes/vanished.md", cwd=path)
        (notes / "vanished.md").unlink()  # AD
        (notes / "new.md").write_bytes(b"new\n")  # ??
        (notes / "kept.md").write_bytes(b"changed by hand\n")  # unstaged
        # A commit that names the paths cannot be made in the first two cases, now or on a later try.
        with pytest.raises(LibraryError) as refused:
            library.git.commit("named", ["raw/notes/gone.md"], INSTANT)
        assert refused.value.reason == "git-failed"
        commit = library.git.commit_all("everything", INSTANT)
        assert commit == git("rev-parse", "HEAD", cwd=path).strip()
        assert git("status", "--porcelain", cwd=path) == ""
        assert not (notes / "gone.md").exists() and not (notes / "vanished.md").exists()
        assert git("show", "--name-only", "--format=", "HEAD", cwd=path).splitlines() == [
            "raw/notes/gone.md",
            "raw/notes/kept.md",
            "raw/notes/new.md",
            "raw/notes/vanished.md",
        ]
        assert LibraryGit(path).run("ls-tree", "-r", "--name-only", "HEAD", "--", "raw/notes").split() == [
            "raw/notes/_index.md",
            "raw/notes/kept.md",
            "raw/notes/new.md",
        ]
        assert library.git.content(commit, "raw/notes/new.md") == b"new\n"
        assert library.git.commit_all("nothing left", INSTANT) is None  # no commit, no error
        assert git("rev-list", "--count", "HEAD", cwd=path).strip() == "3"
    finally:
        library.close()


def test_a_path_is_taken_literally(tmp_path):
    """``[``, ``*`` and ``?`` in a file name never stand for other files."""
    library = DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())
    try:
        notes = library.path / "raw" / "notes"
        (notes / "report v.md").write_bytes(b"one\n")
        (notes / "report [v2].md").write_bytes(b"two\n")
        library.git.run("add", "--all", "--", "raw/notes/report [v2].md")
        staged = library.git.run("diff", "--cached", "--name-only", "-z").split("\0")
        assert staged == ["raw/notes/report [v2].md", ""]  # not ``report v.md`` as well
    finally:
        library.close()
