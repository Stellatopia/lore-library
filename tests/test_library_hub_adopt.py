"""Adopting a library of llm-wiki that LoreLibrary did not make (LL-L2e).

The libraries adopted here are laid out by hand below ``topics/`` of the root: every file llm-wiki
checks, and a raw file without ``lore_`` fields, as llm-wiki itself stores one. Real Git, temporary
directories, no database, as in ``test_library_hub.py``, whose fixtures are repeated here.
"""

import hashlib
import json
import shutil

import pytest
from library_files import DAY
from library_tools import clock, git, tree

from lore_library import library_disk, library_hub
from lore_library.library_disk import RAW_TYPES, WIKI_DIRECTORIES
from lore_library.library_git import LibraryError
from lore_library.library_hub import LibraryHub

TITLE = "考勤和休假制度"
WIKI_ID = "0b7d3b9e-5c1a-4f2e-9d8c-6a4b2c1e0f33"
FRONT = '---\ntitle: "Rules"\ntype: "articles"\n---\n\nfirst line\nsecond line\n'
BODY = b"first line\nsecond line\n"


@pytest.fixture
def root(tmp_path, monkeypatch):
    for module in (library_disk, library_hub):
        monkeypatch.setattr(module, "today", lambda: DAY)
    path = tmp_path / "root"
    path.mkdir()
    return path


@pytest.fixture
def hub(root):
    hub = LibraryHub.open(root, clock=clock())
    try:
        yield hub
    finally:
        hub.close()


def wiki(root, name="attendance", *, wiki_id=WIKI_ID, gitignore=None, readme=None):
    """A library of llm-wiki that nobody made a repository of, below ``topics/`` of the root; one
    raw file without ``lore_`` fields in it, and a body of two lines."""
    path = root / "topics" / name
    areas = [library_disk.RAW, library_disk.WIKI, library_disk.OUTPUT]
    areas += [f"raw/{kind}" for kind in RAW_TYPES] + [f"wiki/{kind}" for kind in WIKI_DIRECTORIES]
    for directory in areas:
        (path / directory).mkdir(parents=True)
        (path / directory / "_index.md").write_text(f"# {directory.split('/')[-1]} Index\n")
    (path / "_index.md").write_text(f"# {name} Index\n")
    front = f'---\ntitle: "{TITLE}"\ndescription: "{TITLE}"\ncreated: "2026-12-19"\n'
    if wiki_id:
        front += f'wiki_id: "{wiki_id}"\n'
    (path / "config.md").write_text(front + "---\n\n# Wiki Configuration\n", encoding="utf-8")
    (path / "log.md").write_text("# Wiki Activity Log\n", encoding="utf-8")
    (path / "raw" / "articles" / "2026-12-19-rules.md").write_text(FRONT, encoding="utf-8")
    if gitignore is not None:
        (path / ".gitignore").write_text(gitignore, encoding="utf-8")
    if readme is not None:
        (path / "README.md").write_text(readme, encoding="utf-8")
    return path


def entry_of(root, name="attendance"):
    return json.loads((root / "wikis.json").read_text(encoding="utf-8"))["wikis"][name]


def registry_of(root, data):
    """A registry that llm-wiki wrote, with the entries of ``data`` beside the hub."""
    hub_entry = {"path": "<HUB>", "description": "Global knowledge base"}
    (root / "wikis.json").write_text(
        json.dumps({"default": "<HUB>", "wikis": {"hub": hub_entry, **data}, "local_wikis": []}, indent=2)
        + "\n",
        encoding="utf-8",
    )


def body_sha():
    return hashlib.sha256(BODY).hexdigest()


def repository_of(path, commits=1):
    """A repository that Kover made of the library, every file of it committed."""
    git("init", "--quiet", "--initial-branch=main", cwd=path)
    git("add", "--all", cwd=path)
    git("commit", "--quiet", "--message", "the library of Kover", cwd=path)
    assert git("rev-list", "--count", "HEAD", cwd=path).strip() == str(commits)


# ---- the main path --------------------------------------------------------------------------


def test_adopting_a_library_that_no_repository_holds_makes_it_one(root, hub):
    path = wiki(root)
    before = tree(path)
    library = hub.adopt(name="attendance")
    try:
        assert library.revision() == 1  # the content of the library is one commit
        assert library.config()["wiki_id"] == WIKI_ID == entry_of(root)["id"]
        assert git("log", "-1", "--format=%s", cwd=path).strip() == "init: attendance"
        assert git("config", "--local", "--get", "maintenance.auto", cwd=path).strip() == "false"
        assert git("config", "--local", "--get", "gc.auto", cwd=path).strip() == "0"
        assert (path / "lore").is_dir() and (path / ".lore").is_dir()
        assert library.log()[-1] == {
            "date": "2026-12-20",
            "operation": "adopt",
            "description": "adopted by LoreLibrary",
            "previous": None,
        }
        record = library.sources()[0]
        assert record["path"] == "raw/articles/2026-12-19-rules.md"
        assert record["source_id"] == body_sha()  # no lore_sha256: the body is the source of the id
        assert record["status"] == "current" and record["stored_sha256"] is None
        assert library.source(record["source_id"]) == BODY
    finally:
        library.close()
    after = tree(path)
    assert {name for name in before if after[name] != before[name]} == {
        "log.md",
    }  # the wiki_id was there already; only the line of the adoption is new
    assert (path / ".gitignore").read_bytes() == library_disk.GITIGNORE
    assert entry_of(root) == {
        "path": "topics/attendance",
        "id": WIKI_ID,
        "description": TITLE,
        "status": "active",
    }
    assert hub.log()[-1]["description"] == "adopted topic attendance"
    records, warnings = hub.libraries()
    assert warnings == [] and [record["name"] for record in records] == ["attendance"]


def test_adopting_keeps_the_gitignore_and_the_readme_of_kover(root, hub):
    theirs = "target/\n*.pyc\n"
    path = wiki(root, gitignore=theirs, readme="# Mine\n\nMine, not the library's.\n")
    library = hub.adopt(name="attendance")
    library.close()
    assert (path / "README.md").read_text(encoding="utf-8") == "# Mine\n\nMine, not the library's.\n"
    assert (path / ".gitignore").read_text(encoding="utf-8") == theirs + ".lore/\n"


def test_adopting_a_config_md_written_with_the_line_feeds_of_windows_is_refused(root, hub):
    """``config.md`` is read as bytes, and nothing is written into a front matter that the lines
    of Windows would hide from the reader of the fields: the adoption is refused, the file keeping
    its bytes."""
    path = wiki(root, wiki_id=None)
    theirs = (path / "config.md").read_bytes().replace(b"\n", b"\r\n")
    (path / "config.md").write_bytes(theirs)
    with pytest.raises(LibraryError) as refused:
        hub.adopt(name="attendance")
    assert refused.value.reason == "invalid-library"
    assert (path / "config.md").read_bytes() == theirs


def test_adopting_a_library_without_a_wiki_id_is_given_one_in_one_commit(root, hub):
    path = wiki(root, wiki_id=None)
    library = hub.adopt(name="attendance")
    try:
        identity = library.config()["wiki_id"]
        assert library.revision() == 2  # the content first, then the identity
        assert entry_of(root)["id"] == identity
        assert library.log()[-1]["operation"] == "identity"
        assert "assigned stable wiki identity" in library.log()[-1]["description"]
        # the line of the identity names the commit it started from, the commit of the content
        assert library.log()[-1]["previous"] == git("rev-parse", "HEAD~1", cwd=path).strip()
        assert git("log", "-1", "--format=%s", cwd=path).strip().startswith("identity: ")
    finally:
        library.close()


def test_adopting_a_library_that_the_registry_names_alone_is_given_that_id(root, hub):
    """A library of llm-wiki has no ``wiki_id`` of its own: the id of its entry in the registry is
    filled into ``config.md``, and the registry keeps it."""
    wiki(root, wiki_id=None)
    registry_of(root, {"attendance": {"path": "topics/attendance", "id": WIKI_ID}})
    library = hub.adopt(name="attendance")
    try:
        assert library.config()["wiki_id"] == WIKI_ID == entry_of(root)["id"]
        assert library.revision() == 2  # the content, then the identity
        assert library.log()[-1]["operation"] == "identity"
    finally:
        library.close()


def test_adopting_a_repository_with_uncommitted_changes_to_config_md_or_log_md_is_refused(root, hub):
    """Whatever Kover left uncommitted stays for ``sync``; a change to a file the adoption itself
    commits is refused, the commit taking it in otherwise."""
    path = wiki(root, wiki_id=None)
    repository_of(path)
    with (path / "log.md").open("a", encoding="utf-8") as handle:  # a line that lint --fix left
        handle.write("\n## [2026-12-21] lint | fixed\n")
    with pytest.raises(LibraryError) as refused:
        hub.adopt(name="attendance")
    assert refused.value.reason == "invalid-library" and "log.md" in str(refused.value)
    assert "log.md" in git("status", "--porcelain", cwd=path)  # nothing was committed
    registered = json.loads((root / "wikis.json").read_text(encoding="utf-8"))["wikis"]
    assert "attendance" not in registered  # and nothing was registered


def test_adopting_a_repository_with_uncommitted_changes_to_the_gitignore_is_refused(root, hub):
    path = wiki(root, gitignore="target/\n")
    repository_of(path)
    with (path / ".gitignore").open("a", encoding="utf-8") as handle:
        handle.write("*.pyc\n")
    with pytest.raises(LibraryError) as refused:
        hub.adopt(name="attendance")
    assert refused.value.reason == "invalid-library" and ".gitignore" in str(refused.value)
    assert ".gitignore" in git("status", "--porcelain", cwd=path)
    assert (path / ".gitignore").read_bytes() == b"target/\n*.pyc\n"  # the bytes are as they were


def test_adopting_a_repository_keeps_the_bytes_of_the_gitignore_of_kover(root, hub):
    """``.gitignore`` is appended to as bytes: a byte that is no text and a line feed of Windows
    survive, only ``.lore/`` being added."""
    path = wiki(root)
    (path / ".gitignore").write_bytes(b"# caf\xe9\ntarget/\r\n")
    repository_of(path)
    library = hub.adopt(name="attendance")
    library.close()
    assert (path / ".gitignore").read_bytes() == b"# caf\xe9\ntarget/\r\n.lore/\n"
    assert git("status", "--porcelain", cwd=path).strip() == ""  # nothing was left over


def test_adopting_a_repository_with_commits_keeps_them_and_the_changes_of_kover(root, hub):
    path = wiki(root)
    repository_of(path)
    (path / "raw" / "notes" / "2026-12-19-jotted.md").write_text("jotted\n", encoding="utf-8")
    head = git("rev-parse", "HEAD", cwd=path).strip()
    library = hub.adopt(name="attendance")
    try:
        assert library.revision() == 2  # the commit of Kover, and the one of .gitignore
        assert git("rev-parse", "HEAD~1", cwd=path).strip() == head  # the history is kept
        assert "raw/notes/2026-12-19-jotted.md" in git("status", "--porcelain", cwd=path)
    finally:
        library.close()


def test_adopting_a_repository_without_commits_commits_its_content_first(root, hub):
    path = wiki(root, wiki_id=None)  # no id anywhere: the content first, then the identity
    git("init", "--quiet", "--initial-branch=main", cwd=path)
    library = hub.adopt(name="attendance")
    try:
        assert library.revision() == 2  # the content first, then the identity: no id anywhere
        assert git("log", "--format=%s", cwd=path).splitlines()[1] == "init: attendance"
        assert library.config()["wiki_id"] == entry_of(root)["id"]
    finally:
        library.close()


def test_adopting_a_repository_with_commits_adds_the_ignored_directory_in_one_commit(root, hub):
    path = wiki(root, gitignore="target/\n")
    repository_of(path)
    library = hub.adopt(name="attendance")
    library.close()
    assert (path / ".gitignore").read_text(encoding="utf-8") == "target/\n.lore/\n"
    assert git("show", "--name-only", "--format=", "HEAD", cwd=path).split() == [".gitignore"]


# ---- the refusals --------------------------------------------------------------------------


def test_adopting_a_library_whose_two_ids_differ_is_refused(root, hub):
    other = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
    path = wiki(root)
    repository_of(path)
    (root / "_index.md").write_text("# Wiki Hub Index\n", encoding="utf-8")
    (root / "log.md").write_text("# Wiki Activity Log\n", encoding="utf-8")
    data = {
        "default": "<HUB>",
        "wikis": {
            "hub": {"path": "<HUB>", "description": "Global knowledge base"},
            "attendance": {"path": "topics/attendance", "id": other},
        },
        "local_wikis": [],
    }
    (root / "wikis.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    with pytest.raises(LibraryError) as refused:
        hub.adopt(name="attendance")
    assert refused.value.reason == "invalid-library" and WIKI_ID in str(refused.value)
    assert git("rev-list", "--count", "HEAD", cwd=path).strip() == "1"  # nothing was committed


def test_adopting_a_directory_that_is_not_laid_out_as_llm_wiki_lays_one_out_is_refused(root, hub):
    path = wiki(root)
    (path / "wiki" / "references" / "_index.md").unlink()
    with pytest.raises(LibraryError) as refused:
        hub.adopt(name="attendance")
    assert refused.value.reason == "invalid-library"
    assert "wiki/references/_index.md is missing" in str(refused.value)
    assert "llm-wiki lint --fix" in str(refused.value)
    assert not (path / ".git").exists()  # nothing was begun


def test_adopting_a_library_that_belongs_to_another_repository_is_refused(root, hub):
    path = wiki(root)
    (path / ".git").write_text("gitdir: ../elsewhere\n", encoding="utf-8")
    with pytest.raises(LibraryError) as refused:
        hub.adopt(name="attendance")
    assert refused.value.reason == "invalid-library" and "another repository" in str(refused.value)


def test_adopting_a_library_below_a_topics_that_is_a_repository_is_refused(root, hub):
    """A library of another repository is refused before anything is changed: no repository is
    begun, and the registry, the log and the index of the root hold nothing of it."""
    path = wiki(root)
    git("init", "--quiet", cwd=root / "topics")
    with pytest.raises(LibraryError) as refused:
        hub.adopt(name="attendance")
    assert refused.value.reason == "invalid-library" and "another repository" in str(refused.value)
    assert not (path / ".git").exists()
    assert not (root / "wikis.json").exists() and not (root / "log.md").exists()
    records, warnings = hub.libraries()
    assert records == [] and warnings == []


def test_adopting_a_library_whose_wiki_id_is_malformed_is_refused(root, hub):
    path = wiki(root, wiki_id="short")  # fewer characters than an id of llm-wiki has
    with pytest.raises(LibraryError) as refused:
        hub.adopt(name="attendance")
    assert refused.value.reason == "invalid-library"
    assert not (path / ".git").exists() and not (root / "wikis.json").exists()
    assert hub.libraries() == ([], [])


def test_adopting_a_library_whose_registry_id_is_malformed_is_refused(root, hub):
    path = wiki(root, wiki_id=None)
    registry_of(root, {"attendance": {"path": "topics/attendance", "id": "short"}})
    with pytest.raises(LibraryError) as refused:
        hub.adopt(name="attendance")
    assert refused.value.reason == "invalid-library" and "short" in str(refused.value)
    assert not (path / ".git").exists()
    assert entry_of(root)["id"] == "short"  # the registry is as it was


def test_adopting_a_directory_with_a_file_where_a_directory_belongs_is_refused(root, hub):
    path = wiki(root)
    shutil.rmtree(path / "raw")
    (path / "raw").write_text("not a directory\n", encoding="utf-8")
    with pytest.raises(LibraryError) as refused:
        hub.adopt(name="attendance")
    assert refused.value.reason == "invalid-library"
    assert "raw/_index.md" in str(refused.value) and "raw" in str(refused.value)
    assert not (path / ".git").exists()  # nothing was begun


def test_adopting_a_library_that_is_registered_already_is_refused(root, hub):
    with hub.create(name="attendance") as library:
        identity = library.config()["wiki_id"]
    wiki(root, name="notes")
    with pytest.raises(LibraryError) as refused:
        hub.adopt(name="attendance")
    assert refused.value.reason == "library-exists"
    assert entry_of(root)["id"] == identity  # the registry is untouched


def test_adopting_a_directory_that_is_not_there_and_a_name_that_cannot_name_one(root, hub):
    with pytest.raises(LibraryError) as refused:
        hub.adopt(name="gone")
    assert refused.value.reason == "invalid-library" and "topics/gone" in str(refused.value)
    for name in ("Hub", "Attendance", "with.dot", ""):
        with pytest.raises(LibraryError) as refused:
            hub.adopt(name=name)
        assert refused.value.reason == "invalid-library"


def test_adopting_a_library_whose_config_md_cannot_be_read_is_refused(root, hub):
    path = wiki(root, wiki_id=None)
    (path / "config.md").write_bytes(b"---\ntags:\n  - a: b\n---\n\nbroken\n")
    with pytest.raises(LibraryError) as refused:
        hub.adopt(name="attendance")
    assert refused.value.reason == "invalid-library" and "cannot be read" in str(refused.value)


# ---- what the root says of the library afterwards -------------------------------------------


def test_a_adopted_library_is_listed_with_the_title_of_its_config_md(root, hub):
    wiki(root)
    library = hub.adopt(name="attendance")
    library.close()
    assert entry_of(root)["description"] == TITLE
    reopened = LibraryHub.open(root, clock=clock())
    try:
        records, warnings = reopened.libraries()
        assert warnings == []
        assert records[0]["title"] == TITLE and records[0]["description"] == TITLE
    finally:
        reopened.close()
