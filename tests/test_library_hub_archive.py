"""Archiving a library of the root and restoring it (LL-L2c-2b), and what the root does when it is
opened with an archiving or a restoring that did not end.

The tests use real Git in temporary directories outside every repository: no database, no service.
What a root, a registry and a made library look like is in ``test_library_hub``, whose helpers and
fixtures are used here.
"""

import json
import os
import shutil
import threading
from contextlib import contextmanager
from datetime import date

import pytest
from library_files import DAY, hand, names
from library_tools import clock, code_repository, git, state, tree
from test_library_hub import (
    NOBODY,
    TITLE,
    hub,
    hub_index,
    listed,
    made,
    needs_descriptors,
    registered,
    root,
)

from lore_library import clock as clock_module
from lore_library import library_disk, library_hub
from lore_library.library_disk import read_log
from lore_library.library_git import LibraryError
from lore_library.library_hub import ARCHIVED, REGISTRY, TOPICS, LibraryHub

# The two fixtures the tests take by parameter. Named here, the imports are not reported as names
# that a test defines a second time.
__all__ = ["hub", "root"]

INIT = "init: attendance"
SYNC = "sync: 1 files changed outside LoreLibrary"
SET_ASIDE = "archive: archived topic attendance"
TAKEN_BACK = "archive: restored topic attendance"
HAND = b"---\ntitle: Hand\n---\n\nwritten by hand\n"
HAND_FILE = "wiki/topics/hand.md"
# What is made to fail to leave the root as a process stopped after step ``step`` of an archiving or
# of a restoring leaves it: the step after. The registry is not written where the step after is the
# registry; the index alone where it is the index. ``5`` is the registry written and the index not:
# the registry agrees with the directory there, and only the index tells of it.
AFTER = {
    2: (library_disk.DiskLibrary, "apply"),
    3: (LibraryHub, "_append_log"),
    4: (LibraryHub, "_enter"),
    5: (LibraryHub, "_write_index"),
}
STEPS = [2, 3, 4, 5]
CHANGED = [False, True]
REASONS = [None, "被 fresh 取代"]
USE = ("attendance", "topics/attendance", TITLE, TITLE)


@contextmanager
def stopped_after(step, monkeypatch):
    """While the block runs, the next archiving or restoring stops after step ``step``."""
    owner, name = AFTER[step]

    def not_done(*arguments, **keywords):
        raise LibraryError("io-failure", f"stopped after step {step}")

    with monkeypatch.context() as stopped:
        stopped.setattr(owner, name, not_done)
        yield


def made_and_closed(hub, name="attendance"):
    """The library ``name`` made through the root and closed; its id."""
    library = made(hub, name=name)
    identity = library.config()["wiki_id"]
    library.close()
    return identity


def hand_in(directory, path, data):
    """What Kover does in a library that is not open, as after its directory was moved."""
    (directory / path).write_bytes(data)


def commits(path):
    """``(id, subject)`` of every commit of the repository at ``path``, newest first."""
    return [tuple(line.split(" ", 1)) for line in git("log", "--format=%H %s", cwd=path).splitlines()]


def subjects(path):
    """The subjects of the commits of the repository at ``path``, newest first."""
    return [subject for _, subject in commits(path)]


def tracked_paths(path):
    """The paths HEAD holds in the repository at ``path``."""
    return git("ls-tree", "-r", "--name-only", "HEAD", cwd=path).splitlines()


def entries(path):
    """The entries of the ``log.md`` of a library or of a root, as ``read_log`` gives them."""
    return read_log((path / "log.md").read_text(encoding="utf-8"))


def clean(path):
    """Nothing is left uncommitted in the repository at ``path``."""
    return git("status", "--porcelain", "--untracked-files=all", cwd=path) == ""


def about_attendance(path):
    """The entries of the ``log.md`` at ``path`` that tell of the library ``attendance``."""
    return [entry for entry in entries(path) if entry["description"].endswith(" topic attendance")]


def record(description, operation="init", previous=None):
    """One entry of a ``log.md`` as ``read_log`` gives it. Every date of the tests is ``DAY``."""
    return {"date": str(DAY), "operation": operation, "description": description, "previous": previous}


def place_of(root, name="attendance"):
    """Where the library ``name`` is once it is archived."""
    return root / TOPICS / ARCHIVED / name


def archived(root, identity, reason=None, *others, kept=None):
    """The root and the registry are as one archiving of ``attendance`` leaves them: the directory
    below the archive, the entry, the line of the root, the index that counts and does not list it.
    ``others`` are the rows of the libraries in use besides it, as ``hub_index`` takes them;
    ``kept`` what the entry held before and archiving leaves in it."""
    assert not (root / TOPICS / "attendance").exists()  # moved, and it is the only one below the archive
    assert names(root / TOPICS / ARCHIVED) == ["attendance"]
    assert registered(root) == {
        "path": "topics/.archive/attendance",
        "id": identity,
        "description": TITLE,
        "status": "archived",
        "archived": str(DAY),
        **(kept or {}),
        **({"archive_reason": reason} if reason else {}),
    }
    assert about_attendance(root)[-1] == record("archived topic attendance", "archive")  # its last line
    assert (root / "_index.md").read_text(encoding="utf-8") == hub_index(len(others), 1, *others)
    assert clean(place_of(root))


def restored(root, identity):
    """The root and the registry are as one restoring of ``attendance`` leaves them."""
    assert (root / TOPICS / "attendance").is_dir() and names(root / TOPICS / ARCHIVED) == []  # moved back
    assert list(registered(root).items()) == [
        ("path", "topics/attendance"),
        ("id", identity),
        ("description", TITLE),
        ("status", "active"),
        ("restored", str(DAY)),
    ]
    assert about_attendance(root) == [
        record("created topic attendance"),
        record("archived topic attendance", "archive"),
        record("restored topic attendance", "archive"),
    ]
    assert (root / "_index.md").read_text(encoding="utf-8") == hub_index(
        1, 0, ("attendance", "topics/attendance", TITLE, TITLE)
    )
    assert clean(root / TOPICS / "attendance")


def as_it_was(root, place):
    """The registry of the root and what anyone can observe of the library at ``place``, to be
    compared with after a request was refused. None stands for a library that is not there."""
    return (root / REGISTRY).read_bytes(), state(place) if place.is_dir() else None


# ---- the main path: archive, restore ---------------------------------------------------------


def test_archiving_moves_the_library_and_changes_the_registry_last(root, hub):
    identity = made_and_closed(hub)
    made(hub, name="fresh", title="Fresh", description="new").close()
    revision, commit = hub.archive(identity, expected_revision=1, reason="被 fresh 取代")
    archived(root, identity, "被 fresh 取代", ("fresh", "topics/fresh", "Fresh", "new"))
    place = place_of(root)
    history = commits(place)
    assert (revision, commit) == (2, history[0][0])  # those of step 3, the commit of the library
    assert [subject for _, subject in history] == [SET_ASIDE, INIT]
    assert about_attendance(root) == [
        record("created topic attendance"),
        record("archived topic attendance", "archive"),
    ]  # no commit named: the root is no repository
    assert entries(place) == [
        record("Wiki initialized"),
        record("archived topic attendance", "archive", history[1][0]),  # the commit the write started from
    ]
    assert listed(hub) == [  # the other library is where it was, and is all that is listed by default
        {
            "id": registered(root, "fresh")["id"],
            "name": "fresh",
            "title": "Fresh",
            "description": "new",
            "path": "topics/fresh",
            "status": "active",
        }
    ]


def test_restoring_moves_the_library_back_and_changes_the_registry_last(root, hub):
    identity = made_and_closed(hub)
    hub.archive(identity, expected_revision=1, reason="被 fresh 取代")
    revision, commit = hub.restore(identity, expected_revision=2)
    restored(root, identity)
    place = root / TOPICS / "attendance"
    history = commits(place)
    assert (revision, commit) == (3, history[0][0])
    assert [subject for _, subject in history] == [TAKEN_BACK, SET_ASIDE, INIT]
    assert entries(place) == [
        record("Wiki initialized"),
        record("archived topic attendance", "archive", history[2][0]),
        record("restored topic attendance", "archive", history[1][0]),
    ]


def test_what_was_left_uncommitted_is_committed_before_the_directory_is_moved(root, hub):
    """The caller saw revision 1. A file was added by hand since: the revision is compared with 1
    all the same, the file is committed by ``sync`` first, and it travels with the directory."""
    library = made(hub)
    identity = library.config()["wiki_id"]
    hand(library, HAND_FILE, HAND)
    library.close()
    assert hub.archive(identity, expected_revision=1)[0] == 3  # sync, then the line of the library
    place = place_of(root)
    history = commits(place)
    assert [subject for _, subject in history] == [SET_ASIDE, SYNC, INIT]
    assert HAND_FILE in git("show", "--name-only", "--format=", history[1][0], cwd=place).splitlines()
    # in the commit of sync, with the line of log.md and the indexes that sync renews
    assert hub.restore(identity, expected_revision=3)[0] == 4
    assert subjects(root / TOPICS / "attendance") == [TAKEN_BACK, SET_ASIDE, SYNC, INIT]


def test_the_reason_is_written_only_when_one_is_given(root, hub):
    """As llm-wiki writes the entry: ``archive_reason`` when a reason was given, and nothing in its
    place when none was. Restoring takes the reason away with the date. Other keys of the entry and
    of the registry are kept."""
    for name in ("silent", "explained", "empty"):
        made_and_closed(hub, name)
    path = root / REGISTRY
    data = json.loads(path.read_bytes())
    data["schema_version"] = 2
    data["wikis"]["silent"]["owner"] = "kover"
    path.write_bytes((json.dumps(data, indent=2) + "\n").encode())

    def library(name):
        return registered(root, name)["id"]

    reasons = {"silent": None, "explained": "被 fresh 取代", "empty": ""}
    for name, reason in reasons.items():
        hub.archive(library(name), expected_revision=1, reason=reason)
    for name in ("silent", "empty"):
        assert "archive_reason" not in registered(root, name)
    explained = registered(root, "explained")
    assert list(explained) == ["path", "id", "description", "status", "archived", "archive_reason"]
    for name in reasons:
        hub.restore(library(name), expected_revision=2)
        entry = registered(root, name)
        assert "archived" not in entry and "archive_reason" not in entry
        assert (entry["path"], entry["status"], entry["restored"]) == (f"topics/{name}", "active", str(DAY))
    data = json.loads(path.read_bytes())
    assert data["schema_version"] == 2 and data["wikis"]["silent"]["owner"] == "kover"
    assert "archive_reason" not in json.dumps(data["wikis"])


def test_an_empty_reason_is_as_none_when_the_directory_is_not_yet_moved(root, hub, monkeypatch):
    """An empty reason is taken as none from the moment the registry would hold it: stopped between
    that moment and the moving of the directory, the library is in use still and its entry has no
    ``archive_reason``, not an empty one; the registry is not written at all."""

    def not_moved(*arguments, **keywords):
        raise LibraryError("io-failure", "stopped before the directory was moved")

    identity = made_and_closed(hub)
    registry = registered(root)
    with monkeypatch.context() as stopped:
        stopped.setattr(library_hub, "_shift", not_moved)
        with pytest.raises(LibraryError):
            hub.archive(identity, expected_revision=1, reason="")
    assert (root / TOPICS / "attendance").is_dir()  # still in use
    assert registered(root) == registry  # no key in the place of the reason
    hub.archive(identity, expected_revision=1, reason="")
    archived(root, identity)  # ended once made: no empty reason in the entry of the archived library


def test_an_archived_library_is_not_listed_by_default_and_is_not_opened(root, hub):
    identity = made_and_closed(hub)
    hub.archive(identity, expected_revision=1)
    old = {
        "id": identity,
        "name": "attendance",
        "title": TITLE,  # from the config.md of the library, where it is now
        "description": TITLE,
        "path": "topics/.archive/attendance",
        "status": "archived",
    }
    assert listed(hub) == []  # the default
    assert listed(hub, "archived") == [old] and listed(hub, "all") == [old]
    assert hub.archived_revision("attendance") == 2  # the revision archiving answered (LL-204)
    for asking in (hub.entry, hub.open_library):
        with pytest.raises(LibraryError) as refused:
            asking(identity)
        assert refused.value.reason == "library-archived"  # not opened, not to read only
    hub.restore(identity, expected_revision=2)
    assert listed(hub) == [{**old, "path": "topics/attendance", "status": "active"}]
    hub.open_library(identity).close()


def test_the_revision_of_a_library_without_a_repository_is_none(root, hub):
    """A directory below the archive that Git cannot count says no revision (LL-204)."""
    (root / TOPICS / ARCHIVED / "empty").mkdir(parents=True)
    assert hub.archived_revision("empty") is None


# ---- what is refused --------------------------------------------------------------------------

ARCHIVING_REFUSED = [
    ("destination is there", "library-exists", 1),
    ("archived already", "library-archived", 2),
    ("directory is gone", "library-unavailable", 1),
    ("repository is nested", "nested-repository", 1),
    ("not registered", "library-not-found", 1),
    ("another revision", "stale-revision", 2),
]
RESTORING_REFUSED = [
    ("destination is there", "library-exists", 2),
    ("directory is gone", "library-unavailable", 2),
    ("repository is nested", "nested-repository", 2),
    ("not registered", "library-not-found", 2),
    ("another revision", "stale-revision", 3),
]


def refusing(case, root, where):
    """What makes ``case`` a refusal for a library that is to be moved to or from ``where``: a
    directory in the way, the library gone, a repository nested in it."""
    if case == "destination is there":
        where.mkdir(parents=True)  # a directory someone left where the library would go
    elif case == "directory is gone":
        shutil.rmtree(where)
    elif case == "repository is nested":
        code_repository(where / "nested")  # what sync refuses


@pytest.mark.parametrize("case, reason, expected", ARCHIVING_REFUSED)
def test_archiving_is_refused_and_leaves_the_directory_and_the_registry_as_they_were(
    root, hub, case, reason, expected
):
    library = made(hub)
    identity, place = library.config()["wiki_id"], library.path
    library.close()
    if case == "archived already":
        hub.archive(identity, expected_revision=1)
        place = place_of(root)
    else:
        refusing(case, root, place_of(root) if case == "destination is there" else place)
    before = as_it_was(root, place)
    with pytest.raises(LibraryError) as refused:
        hub.archive(NOBODY if case == "not registered" else identity, expected_revision=expected)
    assert refused.value.reason == reason
    assert place_of(root).is_dir() == (case in ("archived already", "destination is there"))
    assert as_it_was(root, place) == before  # the library was not moved to the archive


@pytest.mark.parametrize("case, reason, expected", RESTORING_REFUSED)
def test_restoring_is_refused_and_leaves_the_directory_and_the_registry_as_they_were(
    root, hub, case, reason, expected
):
    identity = made_and_closed(hub)
    hub.archive(identity, expected_revision=1)
    back = root / TOPICS / "attendance"
    refusing(case, root, back if case == "destination is there" else place_of(root))
    place = place_of(root)
    before = as_it_was(root, place)
    with pytest.raises(LibraryError) as refused:
        hub.restore(NOBODY if case == "not registered" else identity, expected_revision=expected)
    assert refused.value.reason == reason
    assert back.exists() == (case == "destination is there")  # the library was not moved back
    assert as_it_was(root, place) == before


def test_the_revision_is_compared_before_sync_commits_what_others_left(root, hub):
    """A file was added by hand since the caller saw revision 1. A request that is refused does not
    commit it: the file is still uncommitted afterwards."""
    library = made(hub)
    identity = library.config()["wiki_id"]
    hand(library, HAND_FILE, HAND)
    before = state(library.path)
    with pytest.raises(LibraryError) as refused:
        hub.archive(identity, expected_revision=2)
    assert refused.value.reason == "stale-revision" and state(library.path) == before
    library.close()


# ---- what did not end is ended when the root is opened ---------------------------------------


@pytest.mark.parametrize("reason", REASONS, ids=["no-reason", "reason-given"])
@pytest.mark.parametrize("changed", CHANGED, ids=["untouched", "changed-by-hand"])
@pytest.mark.parametrize("step", STEPS)
def test_an_archiving_that_stopped_is_ended_when_the_root_is_opened(
    root, hub, monkeypatch, step, changed, reason
):
    """What the steps that are left make is what one archiving makes, with the reason when one was
    given: it is written in the registry before the directory is moved, and read there when the
    archiving is ended."""
    identity = made_and_closed(hub)
    registry = registered(root)
    index = hub_index(1, 0, USE)  # what the index says while the library is in use
    with stopped_after(step, monkeypatch), pytest.raises(LibraryError):
        hub.archive(identity, expected_revision=1, reason=reason)
    place = place_of(root)
    assert place.is_dir() and not (root / TOPICS / "attendance").exists()  # the directory was moved
    said = registered(root)
    if step < 5:  # the registry was not changed, but for the reason
        assert said == {**registry, **({"archive_reason": reason} if reason else {})}
    else:  # the entry is that of an archived library already, and the index is the old one
        assert said == {
            **registry,
            "path": "topics/.archive/attendance",
            "status": "archived",
            "archived": str(DAY),
            **({"archive_reason": reason} if reason else {}),
        }
        assert (root / "_index.md").read_text(encoding="utf-8") == index
    if changed:  # Kover worked in the library after its directory was moved
        hand_in(place, HAND_FILE, HAND)
    LibraryHub.open(root, clock=clock()).close()
    # Once the registry says archived, the library is not opened to be ended: what Kover left in it
    # after that stays uncommitted until the library is restored. Taken away, the root is as one
    # archiving leaves it.
    left = changed and step == 5
    assert clean(place) == (not left)
    assert (HAND_FILE in tracked_paths(place)) == (changed and not left)
    if left:
        (place / HAND_FILE).unlink()
    archived(root, identity, reason)
    # What Kover left is committed by sync before the steps that are left: before the line of the
    # library when that was still to do, after it when the line was made already. Newest first.
    expected = [SET_ASIDE, INIT]
    if changed and not left:
        expected = [SET_ASIDE, SYNC, INIT] if step == 2 else [SYNC, SET_ASIDE, INIT]
    assert subjects(place) == expected
    assert (root / "_index.md").read_text(encoding="utf-8") == hub_index(0, 1)
    before = tree(root)
    LibraryHub.open(root, clock=clock()).close()
    assert tree(root) == before  # ended once: opening it again writes nothing


@pytest.mark.parametrize("changed", CHANGED, ids=["untouched", "changed-by-hand"])
@pytest.mark.parametrize("step", STEPS)
def test_a_restoring_that_stopped_is_ended_when_the_root_is_opened(root, hub, monkeypatch, step, changed):
    identity = made_and_closed(hub)
    hub.archive(identity, expected_revision=1, reason="被 fresh 取代")
    registry = registered(root)
    assert registry["archive_reason"] == "被 fresh 取代"  # what restoring takes away
    with stopped_after(step, monkeypatch), pytest.raises(LibraryError):
        hub.restore(identity, expected_revision=2)
    place = root / TOPICS / "attendance"
    assert place.is_dir() and not place_of(root).exists()  # the directory was moved back
    if step < 5:
        assert registered(root) == registry  # the registry still says archived, reason and all
    else:  # the registry says active already, and the index still counts the library as archived
        assert registered(root) == {
            **{key: value for key, value in registry.items() if key not in ("archived", "archive_reason")},
            "path": "topics/attendance",
            "status": "active",
            "restored": str(DAY),
        }
        assert (root / "_index.md").read_text(encoding="utf-8") == hub_index(0, 1)
    if changed:
        hand_in(place, HAND_FILE, HAND)
    LibraryHub.open(root, clock=clock()).close()
    # Once the registry says in use, the library is no longer opened to be ended: what Kover left in
    # it after that is left uncommitted, as in any library in use. Taken away, the root is as one
    # restoring leaves it.
    left = changed and step == 5
    assert clean(place) == (not left)
    assert (HAND_FILE in tracked_paths(place)) == (changed and not left)
    if left:
        (place / HAND_FILE).unlink()
    restored(root, identity)
    expected = [TAKEN_BACK, SET_ASIDE, INIT]  # newest first, as above
    if changed and not left:
        expected = [TAKEN_BACK, SYNC, SET_ASIDE, INIT] if step == 2 else [SYNC, TAKEN_BACK, SET_ASIDE, INIT]
    assert subjects(place) == expected


@pytest.mark.parametrize("step", [2, 3])
def test_a_library_archived_again_is_not_taken_for_archived_by_an_older_line(root, hub, monkeypatch, step):
    """Archived, restored, archived again and stopped the second time: the lines of the first archiving
    are still in both logs. The step is done again all the same, with its line and its own commit."""
    identity = made_and_closed(hub)
    hub.archive(identity, expected_revision=1)
    hub.restore(identity, expected_revision=2)
    with stopped_after(step, monkeypatch), pytest.raises(LibraryError):
        hub.archive(identity, expected_revision=3)
    LibraryHub.open(root, clock=clock()).close()
    archived(root, identity, kept={"restored": str(DAY)})  # of the restoring: archiving leaves it in
    place = place_of(root)
    history = commits(place)
    assert [subject for _, subject in history] == [SET_ASIDE, TAKEN_BACK, SET_ASIDE, INIT]
    assert len({commit for commit, _ in history}) == 4  # a commit of its own, not the first one again
    assert entries(place)[1:] == [
        record("archived topic attendance", "archive", history[3][0]),
        record("restored topic attendance", "archive", history[2][0]),
        record("archived topic attendance", "archive", history[1][0]),
    ]
    assert [entry["description"] for entry in entries(root)] == [
        "created topic attendance",
        "archived topic attendance",
        "restored topic attendance",
        "archived topic attendance",
    ]


def test_opening_a_root_whose_libraries_are_where_the_registry_says_writes_nothing(root, hub):
    identity = made_and_closed(hub)
    hub.archive(identity, expected_revision=1)
    before = tree(root)
    LibraryHub.open(root, clock=clock()).close()  # registered as archived, and below the archive
    assert tree(root) == before
    hub.restore(identity, expected_revision=2)
    fresh = made(hub, name="fresh")
    hand(fresh, HAND_FILE, HAND)  # left uncommitted: not the business of the opening
    fresh.close()
    before = tree(root)
    LibraryHub.open(root, clock=clock()).close()  # registered as in use, and below topics/
    assert tree(root) == before
    shutil.rmtree(root / TOPICS / "fresh")  # registered, and its directory is gone: left alone
    before = tree(root)
    LibraryHub.open(root, clock=clock()).close()
    assert tree(root) == before


def test_an_index_that_is_not_what_the_registry_makes_is_written_again_when_the_root_is_opened(
    root, hub, monkeypatch
):
    """The index of the root is what the registry makes. Changed by hand, it is written again from
    the registry, with the date of that day; a date of another day alone does not make it written."""
    made_and_closed(hub)
    made(hub, name="fresh", title="Fresh", description="new").close()
    index = root / "_index.md"
    wanted = hub_index(2, 0, USE, ("fresh", "topics/fresh", "Fresh", "new"))
    assert index.read_text(encoding="utf-8") == wanted
    monkeypatch.setattr(library_hub, "today", lambda: date(2027, 1, 2))  # another day
    before = tree(root)
    LibraryHub.open(root, clock=clock()).close()
    assert tree(root) == before  # a date of another day alone does not make it written
    index.write_text(wanted.replace("| Fresh |", "| Changed by hand |"), encoding="utf-8")
    LibraryHub.open(root, clock=clock()).close()
    assert index.read_text(encoding="utf-8") == wanted.replace(str(DAY), "2027-01-02")  # today now
    before = tree(root)
    LibraryHub.open(root, clock=clock()).close()
    assert tree(root) == before  # written once
    # A library whose directory is gone is titled as the index titles it, not by its name spelled as
    # a title, when the index is written again for another difference.
    made(hub, name="rules", title="Old Rules", description="old").close()
    shutil.rmtree(root / TOPICS / "rules")
    index.write_text(index.read_text(encoding="utf-8").replace("| old |", "| Changed by hand |"))
    LibraryHub.open(root, clock=clock()).close()
    assert index.read_text(encoding="utf-8") == hub_index(
        3, 0, USE, ("fresh", "topics/fresh", "Fresh", "new"), ("rules", "topics/rules", "Old Rules", "old")
    ).replace(str(DAY), "2027-01-02")


@pytest.mark.parametrize("aside", [True, False], ids=["archiving", "restoring"])
def test_a_root_whose_archiving_cannot_be_ended_is_not_opened(root, hub, monkeypatch, aside):
    identity = made_and_closed(hub)
    if aside:
        with stopped_after(2, monkeypatch), pytest.raises(LibraryError):
            hub.archive(identity, expected_revision=1)
        place, said, where = place_of(root), "archiving", f"topics/{ARCHIVED}/attendance"
    else:
        hub.archive(identity, expected_revision=1)
        with stopped_after(2, monkeypatch), pytest.raises(LibraryError):
            hub.restore(identity, expected_revision=2)
        place, said, where = root / TOPICS / "attendance", "restoring", "topics/attendance"
    code_repository(place / "nested")  # what sync refuses: the archiving cannot be ended
    before = tree(root)
    with pytest.raises(LibraryError) as refused:
        LibraryHub.open(root, clock=clock())
    assert refused.value.reason == "nested-repository" and tree(root) == before
    message = str(refused.value)  # says which library, what did not end, and where to look
    assert all(part in message for part in (said, "library attendance", where))
    shutil.rmtree(place / "nested")  # what stood in the way is gone: it is ended now
    LibraryHub.open(root, clock=clock()).close()
    if aside:
        archived(root, identity)
    else:
        restored(root, identity)


@needs_descriptors
def test_archiving_restoring_and_the_check_of_an_opened_root_leave_no_descriptor_open(root, hub):
    identity = made_and_closed(hub)
    made(hub, name="fresh").close()
    before = len(os.listdir("/dev/fd"))
    hub.archive(identity, expected_revision=1)
    hub.restore(identity, expected_revision=2)
    hub.archive(identity, expected_revision=3)
    LibraryHub.open(root, clock=clock()).close()
    assert len(os.listdir("/dev/fd")) == before


# ---- dates and locks --------------------------------------------------------------------------


def test_the_dates_of_the_root_come_from_the_today_of_the_root_module(root, hub, monkeypatch):
    """Patching ``today`` elsewhere, in the module of the library or where it is defined, changes
    nothing of what the root writes."""
    later, elsewhere, never = date(2027, 1, 2), date(2027, 3, 4), date(2028, 5, 6)
    monkeypatch.setattr(library_hub, "today", lambda: later)
    monkeypatch.setattr(library_disk, "today", lambda: elsewhere)
    monkeypatch.setattr(clock_module, "today", lambda: never)
    identity = made_and_closed(hub)
    hub.archive(identity, expected_revision=1)
    assert registered(root)["archived"] == "2027-01-02"
    assert "Last updated: 2027-01-02" in (root / "_index.md").read_text(encoding="utf-8")
    assert [entry["date"] for entry in entries(root)] == ["2027-01-02"] * 2  # made and archived today
    assert entries(place_of(root))[-1]["date"] == "2027-03-04"  # the line of the library is its own
    hub.restore(identity, expected_revision=2)
    assert registered(root)["restored"] == "2027-01-02" and "2028" not in json.dumps(hub.registry())


def test_archiving_holds_the_lock_of_the_root_while_another_library_is_read(root, hub, monkeypatch):
    fresh = made(hub, name="fresh")
    identity = made_and_closed(hub)
    applying, inside, release = library_disk.DiskLibrary.apply, threading.Event(), threading.Event()
    read, outcome = [], {}

    def slow_applying(self, *arguments, **keywords):  # step 3, after the directory was moved
        inside.set()
        assert release.wait(10)
        return applying(self, *arguments, **keywords)

    monkeypatch.setattr(library_disk.DiskLibrary, "apply", slow_applying)

    def archive():
        try:
            outcome["made"] = hub.archive(identity, expected_revision=1)
        except BaseException as error:  # reported below, where the test can say which thread
            outcome["made"] = error

    archiving = threading.Thread(target=archive)
    archiving.start()
    assert inside.wait(10)
    try:
        reader = threading.Thread(target=lambda: read.append(hub.registry()))
        reader.start()
        reader.join(0.5)
        assert reader.is_alive() and read == []  # a read of the root waits: its lock is held
        assert fresh.config()["title"] == TITLE  # another library is read as usual
    finally:
        release.set()
        archiving.join(10)
    assert len(outcome["made"]) == 2  # ``(revision, commit)``: the thread was not refused
    archived(root, identity, None, ("fresh", "topics/fresh", TITLE, TITLE))  # fresh stays where it is
    fresh.close()
