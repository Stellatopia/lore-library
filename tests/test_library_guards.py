"""What a library on disk refuses (LL-L2a, LL-L2c-1): a path through a symbolic link, and a place
inside another repository.

The tests use real Git in temporary directories outside every repository: no database, no service.
"""

import shutil

import pytest
from library_files import DAY, names, stored
from library_tools import clock, code_repository, git, state, tree

from lore_library import library_disk
from lore_library.library_disk import DiskLibrary
from lore_library.library_git import LibraryError

FIRST = b"first line\nsecond line\n"
RULES = "raw/articles/2026-12-20-rules.md"
ARTICLE = "wiki/concepts/rules.md"


def today_is_fixed(monkeypatch):
    monkeypatch.setattr(library_disk, "today", lambda: DAY)


# ---- symbolic links ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "replaced, read",
    [
        (RULES, lambda library: library.sources()),
        (ARTICLE, lambda library: library.articles()),
        ("raw/articles", lambda library: library.sources()),
        ("wiki/concepts", lambda library: library.articles()),
        ("raw", lambda library: library.sources()),
        ("wiki", lambda library: library.sync()),
        ("config.md", lambda library: library.config()),  # the identity: refused when it is opened
        ("log.md", lambda library: library.log()),
    ],
)
def test_a_symbolic_link_below_the_library_is_refused_and_not_followed(tmp_path, monkeypatch, replaced, read):
    """Whatever a link replaces, the place it points to is neither read nor written."""
    today_is_fixed(monkeypatch)
    library = DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())
    assert stored(library, "rules.md", FIRST) == RULES
    library.apply({ARTICLE: b"article\n"}, "compile", "x")
    library.close()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / replaced.replace("/", "_")
    if replaced.endswith(".md"):
        target.write_text("outside", encoding="utf-8")
    else:
        target.mkdir()
    link = library.path / replaced
    if link.is_dir() and not link.is_symlink():
        shutil.rmtree(link)
    else:
        link.unlink()
    link.symlink_to(target, target_is_directory=target.is_dir())
    before = tree(outside)
    opened = None
    try:
        with pytest.raises(LibraryError):
            opened = DiskLibrary.open(library.path, clock=clock())
            read(opened)
    finally:
        if opened is not None:  # the library was opened, only the reading was refused: close it
            opened.close()
    assert tree(outside) == before


def test_the_library_itself_is_not_opened_through_a_link(tmp_path):
    library = DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())
    library.close()
    link = tmp_path / "link"
    link.symlink_to(library.path, target_is_directory=True)
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.open(link)
    assert refused.value.reason == "library-unavailable"  # not followed, so not a directory to open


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
        DiskLibrary.create(through, name="notes", clock=clock())
    assert refused.value.reason == "symbolic-link"
    assert not direct.exists() and names(real / "one" / "two") == []
    DiskLibrary.create(direct, name="notes", clock=clock()).close()
    before = tree(direct)
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.open(through, clock=clock())
    assert refused.value.reason == "symbolic-link"
    assert tree(direct) == before


def test_a_level_above_the_library_that_becomes_a_link_is_refused(tmp_path, monkeypatch):
    """The library was opened through real directories; one of them is replaced by a link afterwards."""
    today_is_fixed(monkeypatch)
    holder = tmp_path / "holder"
    holder.mkdir()
    library = DiskLibrary.create(holder / "notes", name="notes", clock=clock())
    try:
        raw = stored(library, "rules.md", FIRST)
        moved = tmp_path / "moved"
        holder.rename(moved)
        holder.symlink_to(moved, target_is_directory=True)
        before = state(moved / "notes")
        for write in (lambda: library.apply({raw: b"changed\n"}, "ingest", "x"), library.sync):
            with pytest.raises(LibraryError) as refused:
                write()
            assert refused.value.reason == "symbolic-link"
        assert state(moved / "notes") == before
    finally:
        library.close()


# ---- inside another repository -------------------------------------------------------------


@pytest.mark.parametrize("below", [1, 2])
def test_a_library_inside_another_repository_is_refused(tmp_path, below):
    """One or two directories below the top level of a code checkout."""
    code = code_repository(tmp_path / "code")
    inside = code.joinpath(*["deep"] * below)
    inside.mkdir(parents=True)
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.create(inside / "notes", name="notes", clock=clock())
    assert refused.value.reason == "library-inside-repository"
    assert not (inside / "notes").exists()  # nothing of a repository was made inside
    DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock()).close()
    shutil.move(str(tmp_path / "notes"), inside / "notes")
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.open(inside / "notes", clock=clock())
    assert refused.value.reason == "library-inside-repository"


def test_a_library_inside_the_git_directory_of_another_repository_is_refused(tmp_path):
    """Below ``.git`` Git names no top level; the repository is still there."""
    code = code_repository(tmp_path / "code")
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.create(code / ".git" / "notes", name="notes", clock=clock())
    assert refused.value.reason == "library-inside-repository"
    assert not (code / ".git" / "notes").exists()
    DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock()).close()
    shutil.move(str(tmp_path / "notes"), code / ".git" / "notes")
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.open(code / ".git" / "notes", clock=clock())
    assert refused.value.reason == "library-inside-repository"
    assert git("status", "--porcelain", cwd=code) == ""
