"""The library root (LL-L2c-2a): the directory that registers the libraries, creating one below
``topics/``, listing them, opening one, and changing its title and description.

The tests use real Git in temporary directories outside every repository: no database, no service.
The checks that run the script of llm-wiki are in ``test_library_hub_llm_wiki.py``.
"""

import json
import os
import shutil
import subprocess
import threading
import time
from datetime import date
from uuid import uuid4

import pytest
from library_files import DAY, changed_in, hand, names, stored, tracked
from library_tools import clock, code_repository, git, state, tree

from lore_library import frontmatter, library_disk, library_hub
from lore_library.library_disk import RAW_TYPES, WIKI_DIRECTORIES
from lore_library.library_git import LibraryError
from lore_library.library_hub import LibraryHub

SETTINGS = [".obsidian/app.json", ".obsidian/appearance.json", ".obsidian/graph.json"]
LIBRARY_FILES = sorted(  # every file a new library holds, as test_library_disk lists them
    [
        ".gitignore",
        "README.md",
        "_index.md",
        "config.md",
        "log.md",
        "schema.md",
        "output/_index.md",
        "raw/_index.md",
        "wiki/_index.md",
        *SETTINGS,
        *[f"raw/{kind}/_index.md" for kind in RAW_TYPES],
        *[f"wiki/{kind}/_index.md" for kind in WIKI_DIRECTORIES],
    ]
)
ROOT_FILES = ["_index.md", "log.md", "topics", "wikis.json"]
FIRST = b"first line\nsecond line\n"
TITLE = "考勤和休假制度"
HOURS = "全职员工的工作时间、请假和加班规定。"
NOBODY = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"  # a well-formed id, that of no library of the tests
HUB_INDEX = (  # the index of the root, as write_hub_index of llm-wiki writes it
    "# Wiki Hub Index\n"
    "\n"
    "> Registry of active topic wikis.\n"
    "\n"
    "Last updated: 2026-12-20\n"
    "\n"
    "## Statistics\n"
    "\n"
    "- Active topics: {active}\n"
    "- Archived topics: {archived}\n"
    "\n"
    "## Topic Wikis\n"
    "\n"
    "| Wiki | Title | Description |\n"
    "|------|-------|-------------|\n"
    "{rows}"
    "\n"
    "## Archive\n"
    "\n"
    "Archived topics are preserved under `topics/.archive/`: {archived}\n"
)


def hub_index(active, archived, *rows):
    """The index of the root for ``rows`` (``(name, path, title, description)`` each, in the order
    they are listed): the template above, every cell as llm-wiki writes it."""
    return HUB_INDEX.format(
        rows="".join(
            f"| [{name}]({path}) | {title} | {description} |\n" for name, path, title, description in rows
        ),
        active=active,
        archived=archived,
    )


@pytest.fixture
def root(tmp_path, monkeypatch):
    """An empty directory that is to be the library root; every date of the tests is the same day."""
    for module in (library_disk, library_hub):
        monkeypatch.setattr(module, "today", lambda: DAY)
    path = tmp_path / "root"
    path.mkdir()
    return path


@pytest.fixture
def hub(root):
    """The root, open and empty."""
    hub = LibraryHub.open(root, clock=clock())
    try:
        yield hub
    finally:
        hub.close()


def made(hub, name="attendance", title=TITLE, description=TITLE, **options):
    """A library made through the root; the test closes it."""
    return hub.create(name=name, title=title, description=description, **options)


def registered(root, name="attendance"):
    """The entry of one library in the registry of the root."""
    return json.loads((root / "wikis.json").read_bytes())["wikis"][name]


def listed(hub, status="active"):
    records, warnings = hub.libraries(status)
    assert warnings == []
    return records


def opened():
    """How many descriptors this process holds open."""
    return len(os.listdir("/dev/fd"))


needs_descriptors = pytest.mark.skipif(not os.path.isdir("/dev/fd"), reason="no /dev/fd here")


# ---- the main path: create, list, open, update ---------------------------------------------


def test_a_library_made_in_an_empty_root_completes_the_root_and_is_registered(root, hub):
    assert hub.libraries() == ([], []) and names(root) == []  # nothing is written for an empty root
    library = made(hub)
    try:
        identity = library.config()["wiki_id"]
        assert library.path == root / "topics" / "attendance" and library.revision() == 1
    finally:
        library.close()
    assert names(root) == ROOT_FILES and names(root / "topics") == ["attendance"]
    assert registered(root) == {
        "path": "topics/attendance",
        "id": identity,
        "description": TITLE,
        "status": "active",
    }
    data = json.loads((root / "wikis.json").read_bytes())
    assert data["default"] == "<HUB>"
    assert data["wikis"]["hub"] == {"path": "<HUB>", "description": "Global knowledge base"}
    assert list(data["wikis"]) == ["hub", "attendance"] and data["local_wikis"] == []
    assert (root / "wikis.json").read_bytes() == (json.dumps(data, indent=2) + "\n").encode()
    assert "\\u8003\\u52e4" in (root / "wikis.json").read_text(encoding="utf-8")  # escaped in the file
    assert hub.log() == [
        {
            "date": "2026-12-20",
            "operation": "init",
            "description": "created topic attendance",
            "previous": None,
        }
    ]
    assert (root / "log.md").read_text(encoding="utf-8") == (
        "# Wiki Activity Log\n\n## [2026-12-20] init | created topic attendance\n"
    )
    index = (root / "_index.md").read_text(encoding="utf-8")
    assert index == hub_index(1, 0, ("attendance", "topics/attendance", TITLE, TITLE))
    record = {
        "id": identity,
        "name": "attendance",
        "title": TITLE,
        "description": TITLE,
        "path": "topics/attendance",
        "status": "active",
    }
    assert hub.libraries() == ([record], [])
    reopened = LibraryHub.open(root, clock=clock())  # the root as it was left is opened again
    try:
        assert reopened.libraries() == ([record], []) and reopened.log() == hub.log()
    finally:
        reopened.close()


def test_the_library_the_root_made_is_one_commit_that_holds_every_file_of_the_layout(hub):
    library = made(hub)
    try:
        path = library.path
        assert git("log", "-1", "--format=%B", cwd=path).startswith("init: attendance\n\nLoreLibrary-Write: ")
        assert sorted(tracked(library)) == LIBRARY_FILES
        assert library.log() == [
            {"date": "2026-12-20", "operation": "init", "description": "Wiki initialized", "previous": None}
        ]
        assert library.config()["wiki_id"] == registered(hub.path)["id"]
        assert git("config", "--local", "--get", "maintenance.auto", cwd=path).strip() == "false"
        assert git("config", "--local", "--get", "gc.auto", cwd=path).strip() == "0"
        assert library.revision() == 1 and git("status", "--porcelain", cwd=path) == ""
    finally:
        library.close()


def test_the_title_and_the_description_are_changed_in_one_commit(hub):
    library = hub.create(name="attendance", title="考勤制度", description="考勤和休假制度")
    registry = (hub.path / "wikis.json").read_bytes()
    try:
        before, first = tracked(library), library.git.head()
        revision, commit = hub.update(library, expected_revision=1, title=TITLE, description=HOURS)
        after = tracked(library)
        assert revision == 2 and commit == library.git.head() != first
        assert library.config() == {
            "title": TITLE,
            "description": HOURS,
            "created": "2026-12-20",
            "wiki_id": registered(hub.path)["id"],
        }
        assert library.log() == [
            {"date": "2026-12-20", "operation": "init", "description": "Wiki initialized", "previous": None},
            {"date": "2026-12-20", "operation": "config", "description": "updated config", "previous": first},
        ]
    finally:
        library.close()
    assert library.git.log()[0][2] == "config: updated config"
    assert changed_in(library) == ["_index.md", "config.md", "log.md"]  # nothing else: not schema.md
    assert sorted(path for path in after if after[path] != before[path]) == sorted(changed_in(library))
    expected = frontmatter.replace(
        before["config.md"].decode("utf-8"), {"title": TITLE, "description": HOURS}
    ).encode("utf-8")
    assert after["config.md"] == expected  # the other fields and the body: as they were written
    assert after["schema.md"] == before["schema.md"]  # Kover's file: it still names the old title
    index = after["_index.md"].decode("utf-8")
    assert f"# {TITLE} Index\n" in index and "考勤制度" not in index
    index = (hub.path / "_index.md").read_text(encoding="utf-8")  # the index of the root follows
    assert index == hub_index(1, 0, ("attendance", "topics/attendance", TITLE, HOURS))
    assert "考勤制度" not in index
    before_registry = json.loads(registry)
    after_registry = json.loads((hub.path / "wikis.json").read_bytes())
    assert after_registry == {
        **before_registry,
        "wikis": {
            **before_registry["wikis"],
            "attendance": {**before_registry["wikis"]["attendance"], "description": HOURS},
        },
    }  # the description of the entry follows the library; nothing else of the registry moves
    assert (hub.path / "wikis.json").read_bytes() == (json.dumps(after_registry, indent=2) + "\n").encode()
    assert listed(hub) == [
        {
            "id": registered(hub.path)["id"],
            "name": "attendance",
            "title": TITLE,
            "description": HOURS,
            "path": "topics/attendance",
            "status": "active",
        }
    ]


def test_libraries_are_listed_by_name_and_opened_by_their_id(hub):
    later = made(hub, name="later", title="Later", description="second")
    sooner = made(hub, name="sooner", title="Sooner", description="first")
    try:
        assert [(record["name"], record["title"]) for record in listed(hub)] == [
            ("later", "Later"),
            ("sooner", "Sooner"),
        ]
        identity = sooner.config()["wiki_id"]
        assert hub.entry(identity) == ("sooner", registered(hub.path, "sooner"))
        opened = hub.open_library(identity)
        try:
            assert opened.path == sooner.path and opened.revision() == 1
        finally:
            opened.close()
        for unknown in (NOBODY, None, "sooner"):
            with pytest.raises(LibraryError) as refused:
                hub.open_library(unknown)
            assert refused.value.reason == "library-not-found"  # by id, never by name
    finally:
        later.close()
        sooner.close()


def test_every_date_of_the_root_comes_from_today(root, hub, monkeypatch):
    monkeypatch.setattr(library_hub, "today", lambda: date(2027, 1, 2))
    made(hub, description="").close()
    assert hub.log() == [
        {
            "date": "2027-01-02",
            "operation": "init",
            "description": "created topic attendance",
            "previous": None,
        }
    ]
    assert "Last updated: 2027-01-02" in (root / "_index.md").read_text(encoding="utf-8")
    assert registered(root)["description"] == TITLE  # no description: the title stands in for it


@needs_descriptors
def test_the_root_is_read_and_makes_libraries_without_leaving_a_descriptor_open(hub):
    before = opened()
    for number in range(5):
        hub.libraries(), hub.libraries("all"), hub.log(), hub.registry()
        made(hub, name=f"n{number}").close()
        assert opened() == before


# ---- what is refused ------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["Notes", "my_notes", "考勤", "hub", ".notes", "n" * 41])
def test_a_name_that_cannot_name_a_library_is_refused_and_nothing_is_written(root, hub, name):
    with pytest.raises(LibraryError) as refused:
        hub.create(name=name)
    assert refused.value.reason == "invalid-library"
    assert names(root) == []


def test_a_name_that_is_taken_is_refused_and_the_root_is_left_as_it_is(root, hub):
    made(hub).close()
    (root / "topics" / "unadopted").mkdir()  # a directory nobody registered: a create does not take it
    before = tree(root)
    for name in ("attendance", "unadopted"):
        with pytest.raises(LibraryError) as refused:
            made(hub, name=name)
        assert refused.value.reason == "library-exists"
    assert tree(root) == before


def test_a_root_that_held_nothing_is_a_library_root_even_when_the_library_is_not_made(root, hub, monkeypatch):
    def not_made(*arguments, **keywords):
        raise LibraryError("git-unavailable", "injected failure")

    monkeypatch.setattr(library_hub.DiskLibrary, "create", not_made)
    with pytest.raises(LibraryError) as refused:
        made(hub)
    assert refused.value.reason == "git-unavailable"
    assert names(root) == ROOT_FILES and names(root / "topics") == []
    assert hub.libraries() == ([], []) and hub.log() == []
    LibraryHub.open(root, clock=clock()).close()  # it is opened as it is: not a mistake of the configuration
    monkeypatch.undo()
    made(hub).close()
    assert registered(root)["status"] == "active"


@pytest.mark.parametrize("dots", [[], [".DS_Store"]])
def test_a_root_that_is_empty_or_holds_dot_files_only_lists_nothing_and_writes_nothing(
    tmp_path, monkeypatch, dots
):
    for module in (library_disk, library_hub):
        monkeypatch.setattr(module, "today", lambda: DAY)
    root = tmp_path / "root"
    root.mkdir()
    for name in dots:
        (root / name).write_bytes(b"\x00")
    hub = LibraryHub.open(root, clock=clock())
    try:
        assert hub.libraries() == ([], []) and hub.libraries("all") == ([], []) and hub.log() == []
        assert names(root) == sorted(dots)  # opened and read: still nothing but dot files
        made(hub).close()  # the first library makes the root whole
    finally:
        hub.close()
    assert names(root) == sorted([*ROOT_FILES, *dots])  # made whole; the dot file stays


@pytest.mark.parametrize("missing", ["log.md", "topics", "wikis.json", "_index.md"])
def test_a_root_that_holds_something_and_is_not_a_library_root_is_refused(tmp_path, monkeypatch, missing):
    for module in (library_disk, library_hub):
        monkeypatch.setattr(module, "today", lambda: DAY)
    root = tmp_path / "root"
    root.mkdir()
    hub = LibraryHub.open(root, clock=clock())
    made(hub).close()
    hub.close()
    gone = root / missing
    shutil.rmtree(gone) if gone.is_dir() else gone.unlink()
    before = names(root)
    with pytest.raises(LibraryError) as refused:
        LibraryHub.open(root, clock=clock())
    assert refused.value.reason == "hub-misconfigured" and missing in str(refused.value)
    assert names(root) == before  # nothing is made for a root that is refused


@pytest.mark.parametrize(
    "written, detail",
    [
        (b"not json", "is not JSON in UTF-8"),
        (b'{"wikis": []}', "is not a registry"),
        (b'{"wikis": {"attendance": null}}', "is not a registry"),
    ],
)
def test_a_root_whose_registry_cannot_be_read_is_refused(tmp_path, monkeypatch, written, detail):
    monkeypatch.setattr(library_hub, "today", lambda: DAY)
    root = tmp_path / "root"
    root.mkdir()
    hub = LibraryHub.open(root, clock=clock())
    made(hub).close()
    hub.close()
    (root / "wikis.json").write_bytes(written)
    with pytest.raises(LibraryError) as refused:
        LibraryHub.open(root, clock=clock())
    assert refused.value.reason == "hub-misconfigured" and detail in str(refused.value)


def test_a_library_root_made_by_llm_wiki_is_opened_and_its_registry_keeps_what_it_held(tmp_path, monkeypatch):
    """A library root that LoreLibrary did not make, whose registry holds more than LoreLibrary
    writes: another library, local wikis, a key of its own at the top and one in the entry of the
    hub. It is opened as it is, a library is made in it, and nothing of what was there is lost or
    moved."""
    for module in (library_disk, library_hub):
        monkeypatch.setattr(module, "today", lambda: DAY)
    root = tmp_path / "root"
    (root / "topics").mkdir(parents=True)
    other = library_disk.DiskLibrary.create(  # made by llm-wiki, as far as the root is concerned
        root / "topics" / "old-rules", name="old-rules", title="Old Rules", clock=clock()
    )
    identity = other.config()["wiki_id"]
    other.close()
    held = {
        "schema_version": 2,  # what llm-wiki or Kover added: kept, where it was
        "default": "<HUB>",
        "wikis": {
            "hub": {"path": "<HUB>", "description": "Global knowledge base", "pinned": True},
            "old-rules": {
                "path": "topics/old-rules",
                "id": identity,
                "description": "已经不用的旧制度",
                "status": "active",
                "owner": "kover",
            },
        },
        "local_wikis": ["~/notes", {"path": "elsewhere/notes", "description": "a wiki outside the hub"}],
    }
    (root / "wikis.json").write_bytes((json.dumps(held, indent=2) + "\n").encode("utf-8"))
    (root / "_index.md").write_text("# Wiki Hub Index\n", encoding="utf-8")
    (root / "log.md").write_text(
        "# Wiki Activity Log\n\n## [2026-12-19] init | created topic old-rules\n", encoding="utf-8"
    )
    hub = LibraryHub.open(root, clock=clock())
    try:
        assert [record["name"] for record in listed(hub)] == ["old-rules"]
        hub.create(name="new-one", title="New One").close()
    finally:
        hub.close()
    data = json.loads((root / "wikis.json").read_bytes())
    made_entry = {
        "path": "topics/new-one",
        "id": data["wikis"]["new-one"]["id"],
        "description": "New One",  # no description was given: the title stands in for it
        "status": "active",
    }
    assert data == {**held, "wikis": {**held["wikis"], "new-one": made_entry}}
    assert list(data) == list(held) and list(data["wikis"]) == ["hub", "old-rules", "new-one"]
    assert list(data["wikis"]["hub"]) == ["path", "description", "pinned"]  # the keys are not sorted
    assert (root / "wikis.json").read_bytes() == (json.dumps(data, indent=2) + "\n").encode("utf-8")
    assert b"\\u5df2\\u7ecf" in (root / "wikis.json").read_bytes()  # written as llm-wiki escapes it
    hub = LibraryHub.open(root, clock=clock())  # and it is still a library root
    try:
        assert [record["name"] for record in listed(hub)] == ["new-one", "old-rules"]
        assert hub.log() == [
            {
                "date": "2026-12-19",
                "operation": "init",
                "description": "created topic old-rules",
                "previous": None,
            },
            {
                "date": "2026-12-20",
                "operation": "init",
                "description": "created topic new-one",
                "previous": None,
            },
        ]
    finally:
        hub.close()
    assert (root / "_index.md").read_text(encoding="utf-8") == hub_index(
        2,
        0,
        ("new-one", "topics/new-one", "New One", "New One"),
        ("old-rules", "topics/old-rules", "Old Rules", "已经不用的旧制度"),
    )


def test_a_root_that_is_not_there_is_not_opened(tmp_path):
    with pytest.raises(LibraryError) as refused:
        LibraryHub.open(tmp_path / "nowhere", clock=clock())
    assert refused.value.reason == "hub-unavailable"


@pytest.mark.parametrize("own", [True, False])
def test_a_root_that_is_a_repository_or_is_inside_one_is_refused(tmp_path, own):
    """The root has a ``.git`` of its own, or sits two directories below the top level of a checkout
    that is not its own. The repositories of the libraries below it are not what this is about."""
    code = code_repository(tmp_path / "code")
    root = code if own else code / "deep" / "deeper"
    root.mkdir(parents=True, exist_ok=True)
    with pytest.raises(LibraryError) as refused:
        LibraryHub.open(root, clock=clock())
    assert refused.value.reason == "library-inside-repository"
    assert names(root) == ([".git"] if own else []) and git("status", "--porcelain", cwd=code) == ""


@pytest.mark.parametrize("itself", [True, False])
def test_a_root_reached_through_a_symbolic_link_is_refused(tmp_path, itself):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    through = link if itself else link / "root"  # the root is the link, or is reached through one
    if not itself:
        (real / "root").mkdir()
    with pytest.raises(LibraryError) as refused:
        LibraryHub.open(through, clock=clock())
    assert refused.value.reason == "symbolic-link"
    assert names(real) == ([] if itself else ["root"])  # nothing was made or written through the link


@pytest.mark.parametrize("how", ["malformed", "another library"])
def test_a_library_whose_identity_is_malformed_or_another_one_is_not_opened(root, hub, how):
    library = made(hub)
    identity = library.config()["wiki_id"]
    library.close()
    if how == "malformed":  # written by hand, and left uncommitted: the identity is read as the file is
        config = library.path / "config.md"
        config.write_bytes(config.read_bytes().replace(identity.encode(), b"short"))
        asked, detail = identity, "wiki_id is missing or malformed"
    else:  # the registry was edited by hand, or the library was replaced by another one
        asked, detail = NOBODY, f"names library {NOBODY}, config.md names {identity}"
        path = root / "wikis.json"
        data = json.loads(path.read_bytes())
        data["wikis"]["attendance"]["id"] = NOBODY
        path.write_bytes((json.dumps(data, indent=2) + "\n").encode())
    before, holding = tree(root), opened()
    with pytest.raises(LibraryError) as refused:
        hub.open_library(asked)
    assert refused.value.reason == "not-a-library" and detail in str(refused.value)
    assert tree(root) == before and opened() == holding  # the library that was opened is closed again


# ---- what is listed --------------------------------------------------------------------------


def test_a_registered_library_whose_directory_is_gone_is_not_listed_and_is_warned_about(root, hub):
    library = made(hub)
    identity = library.config()["wiki_id"]
    library.close()
    shutil.rmtree(library.path)
    before = tree(root)
    gone = "topics/attendance is registered, but its directory is not there"
    assert hub.libraries() == ([], [gone]) and hub.libraries("all") == ([], [gone])
    with pytest.raises(LibraryError) as refused:
        hub.open_library(identity)
    assert refused.value.reason == "library-unavailable"
    assert tree(root) == before  # a listing writes nothing, the index included
    made(hub, name="fresh", title="Fresh", description="new").close()  # the next write leaves it out
    index = (hub.path / "_index.md").read_text(encoding="utf-8")
    # ... of the listing. The index counts from the registry: the library keeps a row, titled by its name
    assert index == hub_index(
        2,
        0,
        ("attendance", "topics/attendance", "Attendance", TITLE),
        ("fresh", "topics/fresh", "Fresh", "new"),
    )


def test_a_registered_library_whose_config_cannot_be_read_is_not_listed_and_is_warned_about(root, hub):
    library = made(hub)
    identity = library.config()["wiki_id"]
    library.close()
    (library.path / "config.md").write_bytes(b"---\ntitle: [unclosed\n---\n\n# broken\n")
    hand_written = "topics/attendance is registered, but its config.md cannot be read"
    before = tree(root)
    assert hub.libraries() == ([], [hand_written]) and hub.libraries("all") == ([], [hand_written])
    with pytest.raises(LibraryError) as refused:
        hub.open_library(identity)
    assert refused.value.reason == "not-a-library"
    assert tree(root) == before  # a listing writes nothing: the index still shows the title it read then
    assert (root / "_index.md").read_text(encoding="utf-8") == hub_index(
        1, 0, ("attendance", "topics/attendance", TITLE, TITLE)
    )
    made(hub, name="fresh", title="Fresh", description="new").close()  # the next write: titled by its name
    assert (root / "_index.md").read_text(encoding="utf-8") == hub_index(
        2,
        0,
        ("attendance", "topics/attendance", "Attendance", TITLE),
        ("fresh", "topics/fresh", "Fresh", "new"),
    )


@pytest.mark.parametrize("name", ["../outside", "..", ".archive/old-rules", "Old Rules"])
def test_a_registered_name_that_cannot_name_a_library_is_left_alone(root, hub, monkeypatch, name):
    """Written into the registry by hand. With ``..`` in it, ``topics/<name>`` is a directory outside
    the root (the root itself for ``..``), and ``.archive/`` would pass the status by: none of them is
    opened. The library is not listed, a warning says so, and it is not found by its id."""
    outside = root.parent / "outside"  # a directory beside the root, holding what a library's config.md holds
    outside.mkdir()
    identity = str(uuid4())
    (outside / "config.md").write_text(f'---\ntitle: "Outside"\nwiki_id: "{identity}"\n', encoding="utf-8")
    made(hub).close()
    path = root / "wikis.json"
    data = json.loads(path.read_bytes())
    data["wikis"][name] = {"path": "elsewhere", "id": identity, "description": "outside", "status": "active"}
    path.write_bytes((json.dumps(data, indent=2) + "\n").encode())
    opened, asked = library_hub._chain, []

    def asking(parent, *levels, **keywords):
        asked.extend(levels)
        return opened(parent, *levels, **keywords)

    monkeypatch.setattr(library_hub, "_chain", asking)
    before = tree(root)
    warned = f"{name!r} is registered, but it is not a name a library can have"
    records, warnings = hub.libraries()
    assert [record["name"] for record in records] == ["attendance"] and warnings == [warned]
    assert hub.libraries("all") == (records, [warned])
    assert hub.libraries("archived") == ([], [])  # not selected: nothing is said of it
    for asking_for in (hub.entry, hub.open_library):
        with pytest.raises(LibraryError) as refused:
            asking_for(identity)
        assert refused.value.reason == "library-not-found"
    assert set(asked) <= {"wikis.json", "topics", "attendance"}  # nothing was opened outside the root
    assert tree(root) == before  # a listing writes nothing, the index included
    made(hub, name="fresh", title="Fresh", description="new").close()  # the next write leaves it out
    assert (root / "_index.md").read_text(encoding="utf-8") == hub_index(
        2, 0, ("attendance", "topics/attendance", TITLE, TITLE), ("fresh", "topics/fresh", "Fresh", "new")
    )


def test_an_archived_library_is_listed_only_when_it_is_asked_for(root, hub):
    library = made(hub)
    identity = library.config()["wiki_id"]
    library.close()
    archive = root / "topics" / ".archive"
    archive.mkdir()
    library.path.rename(archive / "attendance")  # where archiving moves the directory
    path = root / "wikis.json"
    data = json.loads(path.read_bytes())
    data["wikis"]["attendance"] = {
        "path": "topics/.archive/attendance",
        "id": identity,
        "description": "已经不用的旧制度",
        "status": "archived",
        "archived": "2026-12-20",
        "archive_reason": "被 fresh 取代",
    }
    path.write_bytes((json.dumps(data, indent=2) + "\n").encode())
    made(hub, name="fresh", title="Fresh", description="new").close()
    fresh = {
        "id": registered(root, "fresh")["id"],
        "name": "fresh",
        "title": "Fresh",
        "description": "new",
        "path": "topics/fresh",
        "status": "active",
    }
    old = {
        "id": identity,
        "name": "attendance",
        "title": TITLE,  # from the config.md of the library
        # from its entry in the registry, where the index of the root reads it
        "description": "已经不用的旧制度",
        "path": "topics/.archive/attendance",
        "status": "archived",
    }
    assert listed(hub) == [fresh]  # the default
    assert listed(hub, "archived") == [old] and listed(hub, "all") == [old, fresh]
    with pytest.raises(ValueError):
        hub.libraries("gone")
    for asking in (hub.entry, hub.open_library):
        with pytest.raises(LibraryError) as refused:
            asking(identity)
        assert refused.value.reason == "library-archived"
    index = (root / "_index.md").read_text(encoding="utf-8")  # counted, not listed
    assert index == hub_index(1, 1, ("fresh", "topics/fresh", "Fresh", "new"))


def test_a_library_whose_path_is_below_the_archive_is_archived_as_llm_wiki_reads_it(root, hub):
    """The entry says ``active``, or nothing, and its path is below ``topics/.archive/``: archived
    all the same, for the listing as for the index."""
    library = made(hub)
    identity = library.config()["wiki_id"]
    library.close()
    archive = root / "topics" / ".archive"
    archive.mkdir()
    library.path.rename(archive / "attendance")
    path = root / "wikis.json"
    data = json.loads(path.read_bytes())
    del data["wikis"]["attendance"]["status"]
    data["wikis"]["attendance"]["path"] = "topics/.archive/attendance"
    path.write_bytes((json.dumps(data, indent=2) + "\n").encode())
    assert listed(hub) == []
    assert [(record["path"], record["status"]) for record in listed(hub, "archived")] == [
        ("topics/.archive/attendance", "archived")
    ]
    for asking in (hub.entry, hub.open_library):
        with pytest.raises(LibraryError) as refused:
            asking(identity)
        assert refused.value.reason == "library-archived"
    made(hub, name="fresh").close()
    assert (root / "_index.md").read_text(encoding="utf-8") == hub_index(
        1, 1, ("fresh", "topics/fresh", TITLE, TITLE)
    )


# ---- the title and the description ------------------------------------------------------------


def test_a_revision_that_is_not_the_one_the_caller_saw_is_refused_before_anything_is_touched(hub):
    library = made(hub)
    try:
        before = state(library.path)
        for expected in (2, "1", None):
            with pytest.raises(LibraryError) as refused:
                hub.update(library, expected_revision=expected, title="New")
            assert refused.value.reason == "stale-revision"
        assert state(library.path) == before and library.config()["title"] == TITLE
        for given in ({}, {"title": None}, {"description": 3}):  # nothing to change, or not text
            with pytest.raises(LibraryError) as refused:
                hub.update(library, expected_revision=1, **given)
            assert refused.value.reason == "invalid-library"
        assert library.revision() == 1
    finally:
        library.close()


def test_the_revision_is_compared_before_sync_commits_what_others_left(hub):
    """The caller saw revision 1. A file was added by hand since; it is committed by ``sync`` first,
    and the title is changed all the same: the comparison does not follow the ``sync``."""
    library = made(hub)
    try:
        hand(library, "wiki/topics/hand.md", b'---\ntitle: "Hand"\n---\n\nhand\n')
        revision, _ = hub.update(library, expected_revision=1, description=HOURS)
        assert revision == 3 and library.config()["title"] == TITLE
        assert [entry["operation"] for entry in library.log()] == ["init", "sync", "config"]
    finally:
        library.close()


def test_the_registry_follows_the_description_of_the_library_and_not_its_title(hub):
    """The index of the root reads the description from the registry: it changes with the library.
    The title is read from ``config.md``: the registry is not rewritten for it."""
    library = made(hub)
    identity, registry = library.config()["wiki_id"], (hub.path / "wikis.json").read_bytes()
    try:
        hub.update(library, expected_revision=1, title="考勤制度")
        assert (hub.path / "wikis.json").read_bytes() == registry
        assert (hub.path / "_index.md").read_text(encoding="utf-8") == hub_index(
            1, 0, ("attendance", "topics/attendance", "考勤制度", TITLE)
        )
        hub.update(library, expected_revision=2, description="")  # an empty description is a description
        assert library.config() == {
            "title": "考勤制度",
            "description": "",
            "created": "2026-12-20",
            "wiki_id": identity,
        }
    finally:
        library.close()
    assert registered(hub.path)["description"] == ""
    assert listed(hub)[0]["description"] == "" and listed(hub)[0]["title"] == "考勤制度"
    assert (hub.path / "_index.md").read_text(encoding="utf-8") == hub_index(
        1, 0, ("attendance", "topics/attendance", "考勤制度", "")
    )
    data = json.loads(registry)
    data["wikis"]["attendance"]["description"] = ""
    assert (hub.path / "wikis.json").read_bytes() == (json.dumps(data, indent=2) + "\n").encode()


def test_when_the_write_of_the_library_fails_the_registry_stays_as_it_was(hub, monkeypatch):
    """The registry is written after the commit of the library: a description is not announced for
    a library that was not changed."""
    library = made(hub)
    before = tree(hub.path)

    def not_written(*arguments, **keywords):
        raise LibraryError("git-unavailable", "injected failure")

    monkeypatch.setattr(library, "apply", not_written)
    with pytest.raises(LibraryError) as refused:
        hub.update(library, expected_revision=1, title="New", description=HOURS)
    assert refused.value.reason == "git-unavailable"
    assert tree(hub.path) == before and registered(hub.path)["description"] == TITLE


def test_an_archived_library_is_not_renamed(root, hub):
    library = made(hub)
    path, before = root / "wikis.json", state(library.path)
    data = json.loads(path.read_bytes())
    data["wikis"]["attendance"]["status"] = "archived"  # as archiving leaves the registry
    path.write_bytes((json.dumps(data, indent=2) + "\n").encode())
    try:
        with pytest.raises(LibraryError) as refused:
            hub.update(library, expected_revision=1, title="New")
        assert refused.value.reason == "library-archived"
        assert state(library.path) == before
    finally:
        library.close()


# ---- what the library a root makes keeps -----------------------------------------------------


def test_locked_holds_the_library_while_several_steps_are_done(hub):
    library = made(hub)
    try:
        identity = library.config()
        inside, release, read = threading.Event(), threading.Event(), []

        def holding():
            with library.locked():
                inside.set()
                release.wait(10)

        holder = threading.Thread(target=holding)
        holder.start()
        assert inside.wait(10)
        reader = threading.Thread(target=lambda: read.append(library.config()))
        reader.start()
        reader.join(0.5)
        assert reader.is_alive() and read == []  # a read of the library waits for the block
        release.set()
        holder.join(10)
        reader.join(10)
        assert read == [identity]
    finally:
        library.close()


def test_writes_to_the_root_queue_up_and_none_of_them_is_lost(root, hub, monkeypatch):
    making, entered, release, calls = library_hub.DiskLibrary.create, threading.Event(), threading.Event(), []

    def slow_making(path, **keywords):
        calls.append(keywords["name"])
        entered.set()
        assert release.wait(10)
        return making(path, **keywords)

    monkeypatch.setattr(library_hub.DiskLibrary, "create", slow_making)
    outcome = {}

    def run(name):
        try:
            hub.create(name=name).close()
            outcome[name] = "made"
        except BaseException as error:  # reported below, where the test can say which thread
            outcome[name] = error

    first = threading.Thread(target=run, args=("first",))
    first.start()
    assert entered.wait(10)
    second = threading.Thread(target=run, args=("second",))
    second.start()
    second.join(0.5)
    assert second.is_alive() and calls == ["first"]  # it waits: it has not got as far as making its library
    release.set()
    first.join(10)
    second.join(10)
    assert outcome == {"first": "made", "second": "made"}
    assert [record["name"] for record in listed(hub)] == ["first", "second"]
    assert [entry["description"] for entry in hub.log()] == [
        "created topic first",
        "created topic second",
    ]  # the registry, the log and the index of the root were written one after the other
    assert sorted(json.loads((root / "wikis.json").read_bytes())["wikis"]) == ["first", "hub", "second"]


def test_commits_leave_the_loose_objects_of_the_library_alone_and_make_no_pack(hub):
    library = made(hub)
    try:
        unreferenced = set()
        for number in range(300):  # as a failed sync leaves behind: loose, and referenced by nothing
            unreferenced.add(
                subprocess.run(
                    ["git", "-C", str(library.path), "hash-object", "-w", "--stdin", "--no-filters"],
                    input=f"unreferenced {number}\n".encode(),
                    capture_output=True,
                    check=True,
                    env={name: value for name, value in os.environ.items() if not name.startswith("GIT_")},
                )
                .stdout.decode()
                .strip()
            )
        for number in range(3):
            stored(library, f"rules-{number}.md", FIRST)
        time.sleep(5)  # the automatic maintenance of Git, started by a commit, runs in the background
        left = {
            shard.name + name
            for shard in (library.path / ".git" / "objects").iterdir()
            if len(shard.name) == 2
            for name in os.listdir(shard)
        }
        pack = library.path / ".git" / "objects" / "pack"
        packed = [name for name in os.listdir(pack)] if pack.is_dir() else []
        assert unreferenced <= left and packed == []
    finally:
        library.close()


def test_the_revision_is_counted_once_per_head(hub, monkeypatch):
    library = made(hub)
    try:
        command, counted = library.git.command, []

        def counting(arguments, instant=None, check=True):
            if list(arguments[:2]) == ["rev-list", "--count"]:
                counted.append(arguments)
            return command(arguments, instant, check)

        monkeypatch.setattr(library.git, "command", counting)
        assert library.revision() == library.revision() == 1 and len(counted) == 1
        stored(library, "rules.md", FIRST)
        assert library.revision() == 2 and len(counted) == 2  # HEAD moved: counted again, once
    finally:
        library.close()
