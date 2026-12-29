"""The checker of llm-wiki on a library root this module made (LL-L2c-2a), and its renderers beside
the files of the root.

These tests use ``scripts/llm-wiki`` of nvk/llm-wiki at ``d60674f`` and are skipped unless
``LORE_LIBRARY_TEST_LLM_WIKI_BIN`` names that script. CI does not set the variable.

The checker runs without ``--fix``, on the root named on its command line, with a ``HOME`` of its
own: without a path it would look for the hub of whoever runs the tests. For the two files the
root writes the script is loaded as a module and asked for what it writes for the same registry:
the index of the root by ``write_hub_index``, ``wikis.json`` by ``write_registry``, byte for byte.
llm-wiki writes into the root of the test only.
"""

import json
import os
import subprocess
import sys

import pytest
from library_files import DAY, names
from library_tools import clock
from test_library_llm_wiki import checker

from lore_library import library_disk, library_hub
from lore_library.library_git import LibraryError
from lore_library.library_hub import LibraryHub

TITLE = "考勤和休假制度"
NOTHING = {"critical": 0, "warning": 0, "suggestion": 0, "info": 0}
BIN = os.environ.get("LORE_LIBRARY_TEST_LLM_WIKI_BIN")
pytestmark = pytest.mark.skipif(not BIN, reason="LORE_LIBRARY_TEST_LLM_WIKI_BIN is not set")


def lint(tmp_path, root):
    """What the checker of llm-wiki reports on the root, as its JSON says it."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    result = subprocess.run(
        [sys.executable, BIN, "lint", "--json", str(root)],
        cwd=tmp_path,
        env={**os.environ, "HOME": str(home)},
        capture_output=True,
        text=True,
    )
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError:
        pytest.fail(f"the checker did not answer in JSON:\n{result.stdout}\n{result.stderr}")
    assert report["root"] == str(root.resolve())  # this root, and no other
    return report


def test_a_root_that_holds_a_library_passes_the_checker_of_llm_wiki(tmp_path, monkeypatch):
    """No finding of any kind: the root is laid out as llm-wiki lays out its hub, and its index is
    one the checker finds nothing to say about."""
    for module in (library_disk, library_hub):
        monkeypatch.setattr(module, "today", lambda: DAY)
    root = tmp_path / "root"
    root.mkdir()
    hub = LibraryHub.open(root, clock=clock())
    try:
        hub.create(name="attendance", title=TITLE, description=TITLE).close()
        assert not list(root.rglob(".DS_Store"))  # it is a warning of its own
        report = lint(tmp_path, root)
    finally:
        hub.close()
    assert names(root) == ["_index.md", "log.md", "topics", "wikis.json"], report
    assert report["counts"] == NOTHING, report
    assert report["issues"] == [] and report["fixes"] == [], report


def registry_of(root):
    return json.loads((root / "wikis.json").read_bytes())


def write_registry_by_hand(root, data):
    (root / "wikis.json").write_bytes((json.dumps(data, indent=2) + "\n").encode("utf-8"))


def test_the_index_of_the_root_is_what_llm_wiki_writes(tmp_path, monkeypatch):
    """``write_hub_index`` of llm-wiki on the registry of the root, against the index the root wrote
    for it, byte for byte. A root without libraries; then libraries in use whose title and
    description hold whitespace runs and pipes, a library archived as #161 leaves one, one
    registered whose directory is gone (a row all the same, titled by its name), one archived by
    its path alone."""
    for module in (library_disk, library_hub):
        monkeypatch.setattr(module, "today", lambda: DAY)
    wiki = checker(monkeypatch)
    root = tmp_path / "root"
    root.mkdir()

    def not_made(*arguments, **keywords):
        raise LibraryError("git-unavailable", "injected failure")

    def same():
        ours, data = (root / "_index.md").read_bytes(), registry_of(root)
        wiki.write_hub_index(root, data)
        assert (root / "_index.md").read_bytes() == ours

    hub = LibraryHub.open(root, clock=clock())
    try:
        with monkeypatch.context() as failing:  # the root is made whole, and no library is made
            failing.setattr(library_hub.DiskLibrary, "create", not_made)
            with pytest.raises(LibraryError):
                hub.create(name="first")
        same()
        hub.create(name="team-notes", title="Team  Notes | draft").close()  # no description: the title is
        attendance = hub.create(name="attendance", title=TITLE, description=TITLE)
        identity = attendance.config()["wiki_id"]
        attendance.close()
    finally:
        hub.close()
    (root / "topics" / ".archive").mkdir()
    attendance.path.rename(root / "topics" / ".archive" / "attendance")
    data = registry_of(root)
    data["wikis"]["attendance"] = {  # as archiving leaves the entry
        "path": "topics/.archive/attendance",
        "id": identity,
        "description": "已经不用的旧制度",
        "status": "archived",
        "archived": "2026-12-20",
        "archive_reason": "被 fresh 取代",
    }
    data["wikis"]["gone-from-disk"] = {
        "path": "topics/gone-from-disk",
        "id": "3f2504e0-4f89-41d3-9a0c-0305e82c3301",
        "description": "kept   for a while | superseded",
        "status": "active",
    }
    data["wikis"]["moved-by-hand"] = {"path": "topics/.archive/moved-by-hand", "id": "moved-by-hand"}
    write_registry_by_hand(root, data)
    hub = LibraryHub.open(root, clock=clock())
    try:
        hub.create(name="fresh", title="Fresh", description="new").close()  # the index follows
    finally:
        hub.close()
    index = (root / "_index.md").read_text(encoding="utf-8")
    assert "- Active topics: 3\n- Archived topics: 2\n" in index
    assert (
        "| [gone-from-disk](topics/gone-from-disk) | Gone From Disk | kept for a while \\| superseded |\n"
        "| [team-notes](topics/team-notes) | Team Notes \\| draft | Team Notes \\| draft |\n" in index
    )
    assert "fresh" in index and "attendance" not in index and "moved-by-hand" not in index
    same()


def test_an_adopted_library_passes_the_checker_as_it_did_before_it_was_adopted(tmp_path, monkeypatch):
    """The checker on a library of llm-wiki that is adopted: the findings of before, with two
    warnings more, for ``lore/`` and ``.lore/`` (LL-L2e)."""
    from test_library_hub_adopt import wiki

    for module in (library_disk, library_hub):
        monkeypatch.setattr(module, "today", lambda: DAY)
    root = tmp_path / "root"
    root.mkdir()
    hub = LibraryHub.open(root, clock=clock())
    try:
        path = wiki(root)  # the root is a hub already: the library is laid out below its topics/
        before = lint(tmp_path, path)
        hub.adopt(name="attendance").close()
    finally:
        hub.close()
    after = lint(tmp_path, path)
    assert after["counts"] == {**before["counts"], "warning": before["counts"]["warning"] + 2}, after
    added = {issue["path"] for issue in after["issues"]} - {issue["path"] for issue in before["issues"]}
    assert added == {".lore", "lore"}, after


def test_the_registry_is_what_llm_wiki_writes(tmp_path, monkeypatch):
    """``write_registry`` of llm-wiki on the data of the ``wikis.json`` the root wrote, byte for byte:
    indented, no key sorted, other alphabets escaped, one line feed at the end. The registry held
    more than LoreLibrary writes before the library was made in it."""
    for module in (library_disk, library_hub):
        monkeypatch.setattr(module, "today", lambda: DAY)
    wiki = checker(monkeypatch)
    root = tmp_path / "root"
    (root / "topics").mkdir(parents=True)
    held = {
        "default": "<HUB>",
        "wikis": {
            "hub": {"path": "<HUB>", "description": "Global knowledge base"},
            "old-rules": {
                "path": "topics/.archive/old-rules",
                "id": "0b7d3b9e-5c1a-4f2e-9d8c-6a4b2c1e0f33",
                "description": "已经不用的旧制度",
                "status": "archived",
                "archived": "2026-12-20",
                "archive_reason": "被 attendance 取代",
            },
        },
        "local_wikis": ["~/notes"],
        "schema_version": 2,
    }
    write_registry_by_hand(root, held)
    (root / "_index.md").write_text("# Wiki Hub Index\n", encoding="utf-8")
    (root / "log.md").write_text("# Wiki Activity Log\n", encoding="utf-8")
    hub = LibraryHub.open(root, clock=clock())
    try:
        hub.create(name="attendance", title=TITLE, description=TITLE).close()
    finally:
        hub.close()
    theirs = tmp_path / "theirs"
    theirs.mkdir()
    wiki.write_registry(theirs, registry_of(root))
    assert (root / "wikis.json").read_bytes() == (theirs / "wikis.json").read_bytes()
    assert (
        b'"description": "\\u8003\\u52e4\\u548c\\u4f11\\u5047\\u5236\\u5ea6"'
        in (root / "wikis.json").read_bytes()
    )
