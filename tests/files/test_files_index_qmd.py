"""The index against the real QMD (LL-L6a-1 #143): the checks a fake cannot answer.

They run on the Mac of Kover only, when ``LORE_LIBRARY_TEST_QMD_BIN`` names the binary; anywhere
else they are skipped.
"""

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from lore_library.files_index import ensure_collection, ensure_current, qmd_factory, ran, read_state
from lore_library.library_git import LibraryGit

BINARY = os.environ.get("LORE_LIBRARY_TEST_QMD_BIN")
if not BINARY and Path("/opt/homebrew/bin/qmd").exists():
    BINARY = "/opt/homebrew/bin/qmd"  # the Mac of Kover: the binary the design was written against

pytestmark = pytest.mark.skipif(
    not BINARY or not Path(BINARY).exists(), reason="the real QMD of this Mac is not named"
)


def a_library(tmp_path):
    """A library enough like one: a Git repository with a ``wiki/`` and the ``config()`` the index
    reads."""
    repo = tmp_path / "topics" / "attendance"
    repo.mkdir(parents=True)
    git = LibraryGit(repo)
    git.init()
    article = repo / "wiki" / "annual-leave.md"
    article.parent.mkdir(parents=True)
    article.write_text("# 年假\n\n全职员工每年享有十天年假。\n", encoding="utf-8")
    git.commit_all("one", None)
    return SimpleNamespace(path=repo, git=git, config=lambda: {"wiki_id": "test-attendance-0001"})


def test_a_real_collection_is_registered_is_updated_and_knows_its_path(tmp_path, monkeypatch):
    monkeypatch.setenv("LORE_LIBRARY_QMD_BIN", BINARY)
    library = a_library(tmp_path)
    home = tmp_path / "runtime" / "qmd-files"
    call = qmd_factory(home)
    assert ensure_current(call, home, library, "wiki") is True
    recorded = read_state(home)
    ((name, entry),) = recorded.items()
    assert name == "lib-test-attendance-0001"
    assert entry["path"] == str((library.path / "wiki").resolve())
    shown = ran(call, "collection", "show", name)
    assert str((library.path / "wiki").resolve()) in shown
    # Nothing of QMD is in the library: its work tree is clean.
    assert library.git.command(["status", "--porcelain"]).stdout.strip() == b""
    # A file added by hand is stale until the next update, and found after it.
    new = library.path / "wiki" / "overtime.md"
    new.write_text("# 加班\n\n加班需要部门负责人批准。\n", encoding="utf-8")
    assert ensure_current(call, home, library, "wiki") is True
    found = ran(call, "search", "加班", "-c", name, "-n", "5", "--format", "json")
    assert "overtime.md" in found
    # A library that moved is registered where it is now, by the next use.
    moved = tmp_path / "topics" / "attendance-renamed"
    library.path.rename(moved)
    library.path = moved
    print("SHOW BEFORE:", ran(call, "collection", "show", name))
    assert ensure_collection(call, name, library.path / "wiki") is True
    shown = ran(call, "collection", "show", name)
    assert str((library.path / "wiki").resolve()) in shown
    # LL-188-4: a search right after the re-registration, before any `update`, tells whether
    # `collection add` builds an index on the spot; a hit is expected here.
    found = ran(call, "search", "加班", "-c", name, "-n", "5", "--format", "json")
    print("SEARCH RIGHT AFTER ADD:", found.strip()[:300])
    assert "overtime.md" in found
