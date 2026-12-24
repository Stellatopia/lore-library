"""The routes of the libraries under the ``files`` storage (LL-L2d-1b): making one, listing them,
reading one, changing its title and description, archiving and restoring it.

Each route is a thin layer on ``LibraryHub``: the tests ask the service, then look at what the root,
the library and its repository hold. They use real Git in temporary directories and no database.
"""

import json
import os
import shutil
import subprocess
from datetime import datetime

import jsonschema
import pytest
from library_tools import TEST_COMMITTER, git

from files.files_tools import (
    files_client,  # noqa: F401 - the fixture, imported for pytest
)
from lore_library import frontmatter, library_git
from lore_library.library_disk import DiskLibrary
from lore_library.library_git import LibraryError

COLLECTION = "/v1/libraries"
NOBODY = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"  # a well-formed id, that of no library of the tests
FIELDS = {"id", "name", "title", "description", "status", "revision", "path", "created_at", "updated_at"}
ROOT_FILES = {"_index.md", "log.md", "topics", "wikis.json"}
TITLE = "考勤和休假制度"
HOURS = "全职员工的工作时间、请假和加班规定。"
TOO_MANY_DIGITS = "9" * 5000  # beyond Python's 4300-digit limit for int(string)


def item(library):
    return f"{COLLECTION}/{library['id']}"


def problem(response, status, kind):
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["type"] == f"urn:lorelibrary:problem:{kind}"
    return response.json()


def described_by_the_contract(client, body, schema):
    """Whether ``body`` is what the served contract says a ``schema`` (``Library`` or ``LibraryPage``)
    is: what the routes answer is held to what they publish."""
    served = client.get("/openapi.json").json()
    jsonschema.validate(body, {"$ref": f"#/components/schemas/{schema}", "components": served["components"]})


def made(client, name="attendance", **values):
    """A library made through the service: the body the route answered, which has every field."""
    response = client.post(COLLECTION, json={"name": name, **values})
    assert response.status_code == 201, response.text
    assert set(response.json()) == FIELDS, response.json()
    described_by_the_contract(client, response.json(), "Library")
    return response.json()


def read(client, library):
    """The body of the library as the route gives it, with the ETag it gives it with."""
    response = client.get(item(library))
    assert response.status_code == 200, response.text
    assert response.headers["etag"] == f'"{response.json()["revision"]}"'
    described_by_the_contract(client, response.json(), "Library")
    return response.json()


def without_the_last_change(library):
    """The body of a library without ``updated_at``, which a write moves."""
    return {key: value for key, value in library.items() if key != "updated_at"}


def as_archived(library):
    """The body of a library that was archived, as a listing gives it: no route opens an archived
    library, so created_at and updated_at are null, and the listing carries the revision, the one
    restoring the library needs (LL-204, as the architecture session decided)."""
    return {**library, "created_at": None, "updated_at": None}


def restore_with_listed(client, library):
    """Restore ``library`` with the revision the listing of the archived libraries gives."""
    return moved(client, library, listed(client, status="archived")["items"][0]["revision"], "restore")


def changed(client, library, revision, values):
    """The answer to ``PATCH`` on ``library`` by a caller who saw ``revision``."""
    return client.patch(item(library), json=values, headers={"If-Match": f'"{revision}"'})


def moved(client, library, revision, step):
    return client.post(f"{item(library)}/{step}", headers={"If-Match": f'"{revision}"'})


def listed(client, **parameters):
    response = client.get(COLLECTION, params=parameters)
    assert response.status_code == 200, response.text
    assert "etag" not in response.headers
    described_by_the_contract(client, response.json(), "LibraryPage")
    return response.json()


def where(client, library):
    """The directory of the library, as the service says it is."""
    return client.app.state.hub.path / library["path"]


def commits(client, library):
    """The subjects of the commits of the library, newest first."""
    log = git("log", "--oneline", cwd=where(client, library))
    return [line.split(" ", 1)[1] for line in log.splitlines()]


def entry(client, library):
    """The entry of the library in the registry of the root."""
    registry = json.loads((client.app.state.hub.path / "wikis.json").read_text(encoding="utf-8"))
    return registry["wikis"][library["name"]]


def config(client, library):
    """The front matter of the ``config.md`` of the library, as it is in the work tree."""
    head, _ = frontmatter.split((where(client, library) / "config.md").read_text(encoding="utf-8"))
    return frontmatter.load(head)


def instant(value):
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is not None, value
    return parsed


# ---- the main path ---------------------------------------------------------------------------


def test_an_empty_root_lists_nothing_and_the_first_library_makes_the_root_whole(files_client):
    root = files_client.app.state.hub.path
    assert listed(files_client) == {"items": [], "next_offset": None}
    assert [path.name for path in root.iterdir()] == []  # nothing is written for a root that holds nothing
    made(files_client)
    assert {path.name for path in root.iterdir()} == ROOT_FILES


def test_a_library_made_is_one_commit_so_its_revision_is_1(files_client):
    response = files_client.post(COLLECTION, json={"name": "attendance"})
    assert response.status_code == 201, response.text
    body = response.json()
    assert response.headers["etag"] == '"1"' and response.headers["location"] == item(body)
    assert body == {
        "id": body["id"],
        "name": "attendance",
        "title": "attendance",  # no title was given: the name is the title
        "description": "attendance",  # and stands in for the description
        "status": "active",
        "revision": 1,
        "path": "topics/attendance",
        "created_at": body["updated_at"],
        "updated_at": body["updated_at"],
    }
    assert instant(body["created_at"]).utcoffset().total_seconds() == 0
    assert entry(files_client, body)["id"] == config(files_client, body)["wiki_id"] == body["id"]
    assert commits(files_client, body) == ["init: attendance"]
    assert git("status", "--porcelain", cwd=where(files_client, body)) == ""


def test_a_library_made_with_a_title_and_a_description_is_listed_and_read_as_it_was_made(files_client):
    body = made(files_client, title=TITLE, description=HOURS)
    assert (body["title"], body["description"]) == (TITLE, HOURS)
    assert listed(files_client) == {"items": [body], "next_offset": None}
    assert read(files_client, body) == body


def test_the_title_and_the_description_are_changed_in_one_commit(files_client):
    body = made(files_client, title=TITLE, description=HOURS)
    response = changed(files_client, body, 1, {"title": "考勤制度", "description": "每天八小时"})
    assert response.status_code == 200, response.text
    assert response.headers["etag"] == '"2"'
    assert without_the_last_change(response.json()) == {
        **without_the_last_change(body),
        "title": "考勤制度",
        "description": "每天八小时",
        "revision": 2,
    }
    assert instant(response.json()["updated_at"]) >= instant(body["updated_at"])
    assert response.json()["created_at"] == body["created_at"]
    fields = config(files_client, body)
    assert (fields["title"], fields["description"]) == ("考勤制度", "每天八小时")
    assert entry(files_client, body)["description"] == "每天八小时"  # the entry of the root follows
    assert commits(files_client, body) == ["config: updated config", "init: attendance"]
    assert git("status", "--porcelain", cwd=where(files_client, body)) == ""
    assert read(files_client, body) == response.json()


def test_of_a_change_only_what_was_given_changes(files_client):
    body = made(files_client, title=TITLE, description=HOURS)
    response = changed(files_client, body, 1, {"title": "考勤制度"})
    assert response.status_code == 200, response.text
    assert instant(response.json()["updated_at"]) >= instant(body["updated_at"])
    assert without_the_last_change(response.json()) == {
        **without_the_last_change(body),
        "title": "考勤制度",
        "revision": 2,
    }
    assert config(files_client, body)["description"] == HOURS


def test_an_archived_library_is_moved_listed_as_archived_and_restored(files_client):
    body = made(files_client, title=TITLE, description=HOURS)
    before = where(files_client, body)
    response = moved(files_client, body, 1, "archive")
    assert response.status_code == 200, response.text
    assert response.headers["etag"] == '"2"'
    assert response.json() == {  # its revision from the root, the rest from the entry: the library, ...
        **body,
        "status": "archived",
        "revision": 2,
        "path": "topics/.archive/attendance",
        "created_at": None,  # ... moved, is not opened again to say when
        "updated_at": None,
    }
    archived = response.json()
    assert not before.exists() and where(files_client, archived).is_dir()  # the directory was moved
    assert entry(files_client, body)["status"] == "archived"
    assert listed(files_client) == {"items": [], "next_offset": None}
    both = {"items": [as_archived(archived)], "next_offset": None}  # listed as archived, and among all
    assert listed(files_client, status="archived") == listed(files_client, status="all") == both
    problem(files_client.get(item(body)), 409, "library-archived")

    response = moved(files_client, body, 2, "restore")  # the revision archiving it answered
    assert response.status_code == 200, response.text
    assert response.headers["etag"] == '"3"'
    assert without_the_last_change(response.json()) == {
        **without_the_last_change(body),
        "revision": 3,
    }
    restored = response.json()
    assert instant(restored["updated_at"]) >= instant(body["updated_at"])
    assert before.is_dir() and entry(files_client, body)["status"] == "active"
    assert listed(files_client, status="archived") == {"items": [], "next_offset": None}
    assert read(files_client, body) == response.json()
    assert commits(files_client, body) == [
        "archive: restored topic attendance",
        "archive: archived topic attendance",
        "init: attendance",
    ]


# ---- a library is asked for by its id --------------------------------------------------------


def test_a_library_is_one_object_and_is_opened_again_after_it_was_moved(files_client, monkeypatch):
    hub, libraries = files_client.app.state.hub, files_client.app.state.libraries
    body = made(files_client)
    opened = []
    opening = hub.open_library

    def counted(library_id):  # how many times the service opens this library
        opened.append(opening(library_id))
        return opened[-1]

    monkeypatch.setattr(hub, "open_library", counted)
    for _ in range(2):
        read(files_client, body)
    assert changed(files_client, body, 1, {"title": "New"}).status_code == 200
    assert read(files_client, body)["title"] == "New"
    assert len(opened) == 1  # one object, however many routes asked for the library
    assert libraries.get(body["id"]) is opened[0]
    assert moved(files_client, body, 2, "archive").status_code == 200
    assert opened[0]._root is None  # closed and dropped: its directory was moved
    refused = files_client.get(item(body))
    assert refused.status_code == 409 and len(opened) == 1  # archived: refused before any opening
    assert moved(files_client, body, 3, "restore").status_code == 200
    assert read(files_client, body)["status"] == "active"
    held = [library for library in opened if library._root is not None]  # what the service holds now
    assert len(held) == 1 and held[0] is not opened[0]  # opened again, where it is now
    assert held[0].path == where(files_client, body) and libraries.get(body["id"]) is held[0]


def test_a_listing_opens_no_library_that_the_service_holds(files_client, monkeypatch):
    """A library in use is read through the one object the service holds. Opened again for a
    listing, it would recover the repository while a write might be going on."""
    libraries = files_client.app.state.libraries
    body = made(files_client)
    opened = []
    opening = DiskLibrary.open

    def counted(owner, path, **options):  # every library opened, by the root or by a route
        opened.append(opening(path, **options))
        return opened[-1]

    monkeypatch.setattr(DiskLibrary, "open", classmethod(counted))
    held = libraries.get(body["id"])  # the object the service holds
    assert len(opened) == 1
    assert listed(files_client) == {"items": [body], "next_offset": None}
    assert listed(files_client, status="all") == {"items": [body], "next_offset": None}
    assert len(opened) == 1  # the listing opened nothing beside it, ...
    assert held._root is not None and libraries.get(body["id"]) is held  # ... and closed nothing
    assert read(files_client, body) == body and len(opened) == 1
    libraries.forget(body["id"])  # the object is dropped, as after an archive or a restore
    assert listed(files_client) == {"items": [body], "next_offset": None}
    assert len(opened) == 2 and libraries.get(body["id"]) is opened[1]  # opened once, and held
    assert listed(files_client) == {"items": [body], "next_offset": None} and len(opened) == 2


@pytest.mark.parametrize("step", ["get", "patch", "archive", "restore"])
def test_a_library_that_is_not_registered_is_not_found(files_client, step):
    url = f"{COLLECTION}/{NOBODY}"
    response = {
        "get": files_client.get(url),
        "patch": changed(files_client, {"id": NOBODY}, 1, {"title": "New"}),
        "archive": files_client.post(f"{url}/archive", headers={"If-Match": '"1"'}),
        "restore": files_client.post(f"{url}/restore", headers={"If-Match": '"1"'}),
    }[step]
    body = problem(response, 404, "library-not-found")
    assert body["detail"] == f"library-not-found: {NOBODY}"


@pytest.mark.parametrize("step", ["get", "patch"])
def test_an_archived_library_is_a_conflict_to_every_route_but_archive_and_restore(files_client, step):
    body = made(files_client)
    assert moved(files_client, body, 1, "archive").status_code == 200
    response = {
        "get": files_client.get(item(body)),
        "patch": changed(files_client, body, 2, {"title": "New"}),
    }[step]
    body = problem(response, 409, "library-archived")
    assert body["detail"].startswith("library-archived: topics/.archive/attendance is archived")


# ---- what changes nothing, as under postgres -------------------------------------------------


def test_archiving_an_archived_library_changes_nothing_and_is_200(files_client):
    body = made(files_client)
    archived = moved(files_client, body, 1, "archive").json()
    before = entry(files_client, body), commits(files_client, archived)
    again = files_client.post(f"{item(body)}/archive", headers={"If-Match": '"1"'})  # any revision: ...
    assert again.status_code == 200, again.text  # ... an archived library has none to compare
    assert again.json() == as_archived(archived) and "etag" not in again.headers
    assert (entry(files_client, body), commits(files_client, archived)) == before
    assert git("status", "--porcelain", cwd=where(files_client, archived)) == ""
    assert where(files_client, archived).is_dir() and not where(files_client, body).exists()
    assert listed(files_client) == {"items": [], "next_offset": None}


def test_restoring_a_library_in_use_changes_nothing_and_is_200(files_client):
    body = made(files_client, title=TITLE)
    response = moved(files_client, body, 1, "restore")
    assert response.status_code == 200, response.text
    assert response.json() == body and response.headers["etag"] == '"1"'
    assert read(files_client, body) == body  # nothing was written: the same revision, the same commits
    refused = moved(files_client, body, 2, "restore")  # the revision is looked at, as it is to write
    assert (
        problem(refused, 412, "stale-revision")["detail"]
        == "stale-revision: the library is at revision 1, not 2"
    )
    assert read(files_client, body) == body


def test_a_change_that_changes_nothing_is_not_a_commit(files_client):
    body = made(files_client, title=TITLE, description=HOURS)
    for values in ({"title": TITLE}, {"description": HOURS}, {"title": TITLE, "description": HOURS}):
        response = changed(files_client, body, 1, values)
        assert response.status_code == 200, response.text
        assert response.json() == body and response.headers["etag"] == '"1"'
    assert commits(files_client, body) == ["init: attendance"]
    assert problem(changed(files_client, body, 2, {"title": TITLE}), 412, "stale-revision")
    (where(files_client, body) / "notes.md").write_text("by hand\n", encoding="utf-8")
    assert changed(files_client, body, 1, {"title": TITLE}).json() == body  # and commits nothing of others
    assert git("status", "--porcelain", cwd=where(files_client, body)).strip() == "?? notes.md"


# ---- what is asked of a change ---------------------------------------------------------------


def test_a_library_of_a_name_that_is_taken_is_refused_and_nothing_is_made(files_client):
    made(files_client)
    body = problem(files_client.post(COLLECTION, json={"name": "attendance"}), 409, "duplicate-library-name")
    assert body["detail"] == "library-exists: a library named attendance is registered already"
    assert [found["name"] for found in listed(files_client)["items"]] == ["attendance"]
    topics = files_client.app.state.hub.path / "topics"
    assert [path.name for path in topics.iterdir()] == ["attendance"]


@pytest.mark.parametrize(
    "values",
    [
        {"name": "Attendance"},  # a capital letter
        {"name": "day_off"},  # an underscore
        {"name": "-attendance"},
        {"name": "a" * 41},
        {"name": "hub"},  # the name the root keeps for itself
        {"name": ""},
        {"name": "   "},
        {"name": 7},
        {"title": "x" * 201},
        {"title": 7},
        {"description": "x" * 2001},
        {"description": 7},
        {"description": None, "title": "ok", "scope": "everywhere"},  # a field that is not taken
    ],
    ids=repr,
)
def test_what_cannot_name_or_describe_a_library_is_invalid_input_and_nothing_is_made(files_client, values):
    body = problem(files_client.post(COLLECTION, json={"name": "fresh", **values}), 422, "invalid-input")
    assert body.get("detail") is None or body["detail"].startswith("invalid-library: ")
    assert listed(files_client) == {"items": [], "next_offset": None}


def test_a_library_without_a_name_is_not_made(files_client):
    for values in ({}, {"title": "New"}):
        problem(files_client.post(COLLECTION, json=values), 422, "invalid-input")
    assert listed(files_client) == {"items": [], "next_offset": None}


def test_the_name_of_a_library_is_trimmed_as_under_postgres(files_client):
    assert made(files_client, name="  attendance  ")["name"] == "attendance"


def test_changing_a_library_without_the_revision_is_refused_before_anything_is_touched(files_client):
    body = made(files_client, title=TITLE)
    response = files_client.patch(item(body), json={"title": "New"})
    problem(response, 428, "missing-precondition")
    assert read(files_client, body) == body


@pytest.mark.parametrize(("given", "seen"), [('"2"', 2), ('"12"', 12)])
def test_changing_a_library_at_another_revision_is_refused_and_nothing_is_written(files_client, given, seen):
    body = made(files_client, title=TITLE)
    response = files_client.patch(item(body), json={"title": "New"}, headers={"If-Match": given})
    assert problem(response, 412, "stale-revision")["detail"] == (
        f"stale-revision: the library is at revision 1, not {seen}"
    )
    assert read(files_client, body) == body


@pytest.mark.parametrize("given", ['W/"1"', "1", '"0"', '"1", "1"'])
def test_an_if_match_that_is_not_one_strong_etag_is_invalid_input(files_client, given):
    body = made(files_client)
    response = files_client.patch(item(body), json={"title": "New"}, headers={"If-Match": given})
    problem(response, 422, "invalid-input")
    assert files_client.post(f"{item(body)}/archive", headers={"If-Match": given}).status_code == 422
    assert read(files_client, body) == body


def test_an_if_match_of_too_many_digits_is_invalid_input_and_writes_nothing(files_client):
    """#344: an If-Match beyond what Python parses as an int is 422, never 500."""
    body = made(files_client, title=TITLE)
    response = files_client.patch(
        item(body), json={"title": "New"}, headers={"If-Match": f'"{TOO_MANY_DIGITS}"'}
    )
    problem(response, 422, "invalid-input")
    assert read(files_client, body) == body
    assert commits(files_client, body) == ["init: attendance"]
    assert git("status", "--porcelain", cwd=where(files_client, body)) == ""
    # a normal revision still succeeds after the refused one
    assert changed(files_client, body, 1, {"title": "New"}).status_code == 200


@pytest.mark.parametrize("values", [{"name": "renamed"}, {}, {"title": None}, {"title": "x" * 201}], ids=repr)
def test_a_change_that_names_the_library_gives_nothing_or_is_too_long_is_invalid_input(files_client, values):
    body = made(files_client, title=TITLE)
    problem(changed(files_client, body, 1, values), 422, "invalid-input")
    assert read(files_client, body) == body


@pytest.mark.parametrize(
    ("body_of", "kind"),
    [(b"{", "malformed-json"), (b'{"name": NaN}', "malformed-json"), (b"[]", "invalid-input")],
)
def test_a_body_that_is_not_json_is_not_well_formed(files_client, body_of, kind):
    response = files_client.post(COLLECTION, content=body_of, headers={"Content-Type": "application/json"})
    problem(response, 400 if kind == "malformed-json" else 422, kind)


def test_a_body_that_is_not_json_is_malformed_and_one_of_another_media_is_refused(files_client):
    problem(files_client.post(COLLECTION, content=b"name=attendance"), 400, "malformed-json")
    body = made(files_client)
    response = files_client.patch(
        item(body), json={"title": "New"}, headers={"Content-Type": "text/plain", "If-Match": '"1"'}
    )
    problem(response, 422, "invalid-input")
    assert read(files_client, body) == body


def test_a_description_given_as_null_or_as_nothing_clears_it(files_client):
    """As under ``postgres``: a description given as null clears it, and so does an empty text."""
    body = made(files_client, title=TITLE, description=HOURS)
    response = changed(files_client, body, 1, {"description": None})
    assert response.status_code == 200, response.text
    cleared = {**body, "description": "", "revision": 2}
    assert without_the_last_change(response.json()) == without_the_last_change(cleared)
    assert config(files_client, body)["description"] == entry(files_client, body)["description"] == ""
    assert read(files_client, body) == response.json()
    response = changed(files_client, cleared, 2, {"title": "考勤制度"})  # a library without a description ...
    assert response.json()["description"] == "考勤制度"  # ... again: its entry follows the new title
    body = made(files_client, name="empty-text", title=TITLE, description=HOURS)
    response = changed(files_client, body, 1, {"description": ""})
    assert response.status_code == 200 and response.json()["description"] == "", response.text
    assert entry(files_client, body)["description"] == ""
    body = made(files_client, name="null-when-made", description=None)
    assert body["description"] == body["title"]  # null makes no description: the title stands in


def test_an_empty_title_is_empty_alone_and_in_a_listing_and_is_written_as_given(files_client):
    """The name is not spelled in place of a title a route is given: a library then reads the same
    alone and in a listing."""
    body = made(files_client)
    response = changed(files_client, body, 1, {"title": ""})
    assert response.status_code == 200, response.text
    assert config(files_client, body)["title"] == ""  # written as given, not replaced by the name
    assert response.json()["title"] == ""
    assert read(files_client, body) == response.json()
    assert listed(files_client)["items"] == listed(files_client, status="all")["items"] == [response.json()]


@pytest.mark.parametrize("described", [None, HOURS], ids=["never-described", "described"])
def test_the_description_of_the_entry_follows_a_new_title_only_where_the_title_stood_in_for_one(
    files_client, described
):
    body = made(files_client, title=TITLE, **({"description": described} if described else {}))
    response = changed(files_client, body, 1, {"title": "考勤制度"})
    assert response.status_code == 200, response.text
    assert (
        response.json()["description"]
        == entry(files_client, body)["description"]
        == (described or "考勤制度")
    )
    fields = config(files_client, body)
    assert fields["description"] == described if described else not fields.get("description")
    assert listed(files_client)["items"] == [response.json()]


# ---- the listing -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "parameters",
    [{"status": "gone"}, {"limit": 0}, {"limit": 101}, {"limit": "many"}, {"offset": -1}, {"offset": "x"}],
    ids=repr,
)
def test_a_listing_that_asks_what_the_root_does_not_list_is_invalid_input(files_client, parameters):
    problem(files_client.get(COLLECTION, params=parameters), 422, "invalid-input")


@pytest.mark.parametrize("parameter", ["limit", "offset"])
def test_a_listing_parameter_of_too_many_digits_is_invalid_input_and_writes_nothing(
    files_client, parameter
):
    """#344: a decimal string beyond what Python parses as an int is 422, never 500."""
    body = made(files_client, title=TITLE)
    response = files_client.get(COLLECTION, params={parameter: TOO_MANY_DIGITS})
    problem(response, 422, "invalid-input")
    assert read(files_client, body) == body
    page = listed(files_client)
    assert set(page) == {"items", "next_offset"}
    assert page == {"items": [body], "next_offset": None}
    assert commits(files_client, body) == ["init: attendance"]
    assert git("status", "--porcelain", cwd=where(files_client, body)) == ""
    assert listed(files_client, **{parameter: "1" if parameter == "limit" else "0"}) == page
    assert listed(files_client, limit=100, offset=2147483647) == {"items": [], "next_offset": None}


def test_a_listing_is_a_page_as_under_postgres(files_client):
    bodies = [made(files_client, name=name) for name in ("alpha", "beta", "gamma")]
    first = listed(files_client, limit=2)
    assert first == {"items": bodies[:2], "next_offset": 2}
    assert listed(files_client, offset=2) == {"items": bodies[2:], "next_offset": None}
    assert listed(files_client, offset=3) == {"items": [], "next_offset": None}
    assert listed(files_client, status="all", limit=1, offset=1) == {"items": bodies[1:2], "next_offset": 2}


def test_a_library_registered_and_gone_is_left_out_of_the_listing_and_said_in_the_log(files_client, caplog):
    body = made(files_client)
    where(files_client, body).rename(files_client.app.state.hub.path / "moved-away")
    assert listed(files_client) == {"items": [], "next_offset": None}
    assert len(caplog.records) == 1 and "topics/attendance is registered" in caplog.records[0].getMessage()


def test_a_library_is_read_from_its_own_files_while_a_library_beside_it_cannot_be_listed(files_client):
    """A listing is refused when a registered library is not a directory the root can enter. The
    route that reads one library does not go through the listing, so it is not refused with it."""
    body = made(files_client)
    made(files_client, name="broken")
    broken = files_client.app.state.hub.path / "topics" / "broken"
    shutil.rmtree(broken)
    broken.write_text("not a library any more", encoding="utf-8")
    refused = files_client.get(COLLECTION)
    assert refused.status_code == 503 and refused.json()["detail"] == "not-a-directory: broken"
    assert read(files_client, body) == body


@pytest.mark.parametrize("step", ["archive", "restore"])
def test_archiving_or_restoring_is_answered_without_a_new_listing(files_client, monkeypatch, step):
    """The step is written by then. Its answer is made from what the root gave, from the entry of the
    library and from the library where it is now, not from a listing: a listing that fails (a
    library beside it that cannot be listed, say) is no reason to answer 503 to a step that
    succeeded."""
    hub = files_client.app.state.hub
    body = made(files_client)
    if step == "restore":
        body = moved(files_client, body, 1, "archive").json()

    def refusing(status="active"):
        raise LibraryError("not-a-directory", "a library beside it")

    monkeypatch.setattr(hub, "libraries", refusing)
    response = moved(files_client, body, body["revision"], step)
    assert response.status_code == 200, response.text
    assert response.headers["etag"] == f'"{body["revision"] + 1}"'
    answered = response.json()
    assert answered["status"] == ("archived" if step == "archive" else "active")
    assert where(files_client, answered).is_dir()
    monkeypatch.undo()  # the listing works again: the answer was what it lists
    if step == "archive":
        assert listed(files_client, status="archived")["items"] == [as_archived(answered)]
    else:
        assert read(files_client, body) == answered


def test_an_archived_library_is_restored_with_the_revision_the_listing_gives(files_client):
    """After a restart no caller holds the revision archiving answered; the listing is where it
    comes from now (LL-204). Until it did, restoring by it was impossible."""
    body = made(files_client)
    moved(files_client, body, 1, "archive")
    response = restore_with_listed(files_client, body)
    assert response.status_code == 200, response.text
    assert response.headers["etag"] == '"3"'
    assert read(files_client, body)["status"] == "active"


def test_listing_archived_libraries_opens_no_library_object(files_client, monkeypatch):
    """The revision of an archived library is read by one Git process on its repository, not by
    opening the library: a library is held by one object in the service (LL-204)."""

    def no_opening(owner, path, **options):
        raise AssertionError(f"an archived library was opened at {path}")

    body = made(files_client)
    moved(files_client, body, 1, "archive")
    monkeypatch.setattr(DiskLibrary, "open", classmethod(no_opening))
    items = listed(files_client, status="archived")["items"]
    assert items == [
        {
            **body,
            "status": "archived",
            "revision": 2,
            "path": "topics/.archive/attendance",
            "created_at": None,
            "updated_at": None,
        }
    ]
    monkeypatch.undo()
    moved(files_client, body, 2, "restore")
    assert read(files_client, body)["revision"] == 3


def committed_by_hand(directory, when):
    """A commit someone else makes in the library, at ``when``, written in the zone it names."""
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    environment["GIT_COMMITTER_DATE"] = when
    result = subprocess.run(
        [
            "git",
            "-C",
            str(directory),
            "-c",
            f"user.name={TEST_COMMITTER[0]}",
            "-c",
            f"user.email={TEST_COMMITTER[1]}",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--allow-empty",
            "-m",
            "by hand",
        ],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_the_times_of_a_library_are_utc_whatever_the_zone_its_commits_were_made_in(files_client):
    body = made(files_client)
    committed_by_hand(where(files_client, body), "2026-12-21T18:30:00+08:00")
    response = files_client.get(item(body))
    assert response.status_code == 200, response.text
    assert response.json()["updated_at"] == "2026-12-21T10:30:00Z" and response.json()["revision"] == 2
    assert response.json()["created_at"] == body["created_at"]  # of the first commit, still in UTC
    assert listed(files_client)["items"] == [response.json()]


# ---- a write that fails ----------------------------------------------------------------------


def git_failing(monkeypatch, *commands):
    """Make every Git command whose first word is one of ``commands`` fail, as a Git that is broken."""
    real = library_git._git

    def failing(directory, arguments, instant=None, check=True):
        if arguments[0] in commands:
            raise LibraryError("git-failed", "injected failure")
        return real(directory, arguments, instant, check)

    monkeypatch.setattr(library_git, "_git", failing)


def test_a_change_whose_write_git_fails_is_a_storage_failure_and_the_library_stays_as_it_was(
    files_client, monkeypatch
):
    body = made(files_client, title=TITLE)
    git_failing(monkeypatch, "add")
    response = changed(files_client, body, 1, {"title": "New"})
    assert problem(response, 503, "storage-failure")["detail"] == "git-failed: injected failure"
    assert read(files_client, body) == body  # the library opens, and says what it said
    assert git("status", "--porcelain", cwd=where(files_client, body)) == ""


def test_a_library_whose_repository_cannot_be_made_is_a_failure_of_the_storage_and_nothing_stays(
    files_client, monkeypatch
):
    git_failing(monkeypatch, "init")
    response = files_client.post(COLLECTION, json={"name": "attendance"})
    assert problem(response, 503, "storage-failure")["detail"] == "git-failed: injected failure"
    assert listed(files_client) == {"items": [], "next_offset": None}
    assert [path.name for path in (files_client.app.state.hub.path / "topics").iterdir()] == []


# ---- the order of a write --------------------------------------------------------------------


def test_what_others_left_uncommitted_is_committed_first_and_the_change_is_not_refused(files_client):
    """The route does not commit what others left before calling the root: the root compares the
    revision the caller saw first. Here that is done right, so the change goes through."""
    body = made(files_client, title=TITLE)
    (where(files_client, body) / "notes.md").write_text("by hand\n", encoding="utf-8")
    response = changed(files_client, body, 1, {"title": "New"})
    assert response.status_code == 200, response.text
    assert response.json()["revision"] == 3  # one commit for what was left, one for the change
    assert commits(files_client, body) == [
        "config: updated config",
        "sync: 1 files changed outside LoreLibrary",
        "init: attendance",
    ]
    assert git("status", "--porcelain", cwd=where(files_client, body)) == ""


def test_what_others_left_uncommitted_is_not_committed_by_a_read(files_client):
    body = made(files_client, title=TITLE)
    (where(files_client, body) / "notes.md").write_text("by hand\n", encoding="utf-8")
    assert read(files_client, body)["revision"] == 1
    assert listed(files_client)["items"] == [body]
    assert git("status", "--porcelain", cwd=where(files_client, body)).strip() == "?? notes.md"


@pytest.mark.parametrize("step", ["archive", "restore"])
def test_archiving_or_restoring_at_another_revision_is_refused_and_nothing_is_moved(files_client, step):
    body = made(files_client)
    if step == "restore":  # a library to restore: archived, at the revision archiving it answered
        body = moved(files_client, body, 1, "archive").json()
    response = moved(files_client, body, body["revision"] + 1, step)
    assert problem(response, 412, "stale-revision")["detail"].startswith("stale-revision: ")
    listed_as = body if step == "archive" else as_archived(body)  # archived: not opened by a listing
    assert listed(files_client, status="all")["items"] == [listed_as]
    assert where(files_client, body).is_dir()


@pytest.mark.parametrize("step", ["archive", "restore"])
@pytest.mark.parametrize("given", [None, "1"], ids=["missing", "malformed"])
def test_archiving_or_restoring_is_refused_without_one_well_formed_revision(files_client, step, given):
    body = made(files_client)
    if step == "restore":
        body = moved(files_client, body, 1, "archive").json()
    before = entry(files_client, body), commits(files_client, body)
    response = files_client.post(f"{item(body)}/{step}", headers={} if given is None else {"If-Match": given})
    problem(
        response, 428 if given is None else 422, "missing-precondition" if given is None else "invalid-input"
    )
    assert (entry(files_client, body), commits(files_client, body)) == before  # nothing was written


@pytest.mark.parametrize("step", ["archive", "restore"])
def test_archiving_or_restoring_with_an_if_match_of_too_many_digits_is_invalid_and_writes_nothing(
    files_client, step
):
    """#344: an If-Match beyond what Python parses as an int is 422, never 500, and nothing moves."""
    body = made(files_client, title=TITLE)
    if step == "restore":
        body = moved(files_client, body, 1, "archive").json()
    before = entry(files_client, body), commits(files_client, body), listed(files_client, status="all")
    response = files_client.post(f"{item(body)}/{step}", headers={"If-Match": f'"{TOO_MANY_DIGITS}"'})
    problem(response, 422, "invalid-input")
    assert (
        entry(files_client, body),
        commits(files_client, body),
        listed(files_client, status="all"),
    ) == before
    assert where(files_client, body).is_dir()
    # a normal revision still succeeds after the refused one
    assert moved(files_client, body, body["revision"], step).status_code == 200


# -- adopting a library of llm-wiki (LL-L2e) -----------------------------------------------


def adopted(client, name="attendance"):
    """A library of llm-wiki laid out below topics/ of the root, adopted through the route: the
    body the route answered."""
    from test_library_hub_adopt import wiki

    wiki(client.app.state.hub.path, name=name)
    response = client.post(f"{COLLECTION}/adopt", json={"name": name})
    assert response.status_code == 201, response.text
    assert response.headers["location"] == f"/v1/libraries/{response.json()['id']}"
    assert response.headers["etag"] == f'"{response.json()["revision"]}"'
    described_by_the_contract(client, response.json(), "Library")
    return response.json()


def test_a_library_of_llm_wiki_is_adopted_and_read_like_one_made(files_client):
    body = adopted(files_client)
    assert body["name"] == "attendance" and body["status"] == "active"
    assert body["path"] == "topics/attendance" and body["revision"] == 1
    assert read(files_client, body)["id"] == body["id"]
    assert [record["name"] for record in listed(files_client)["items"]] == ["attendance"]
    config = json.loads((files_client.app.state.hub.path / "wikis.json").read_text(encoding="utf-8"))
    assert config["wikis"]["attendance"]["id"] == body["id"]
    assert listed(files_client)["items"][0]["description"] == "考勤和休假制度"  # of its config.md


def test_adopting_a_library_that_is_adopted_already_is_refused(files_client):
    body = adopted(files_client)
    response = files_client.post(f"{COLLECTION}/adopt", json={"name": "attendance"})
    assert problem(response, 409, "duplicate-library-name")["detail"].startswith("library-exists: ")
    assert read(files_client, body)["revision"] == 1


def test_adopting_takes_the_name_alone(files_client):
    adopted(files_client)
    response = files_client.post(f"{COLLECTION}/adopt", json={"name": "notes", "title": "New"})
    problem(response, 422, "invalid-input")


def test_adopting_a_directory_that_is_not_a_library_of_llm_wiki_is_refused(files_client):
    hub = files_client.app.state.hub
    path = hub.path / "topics" / "attendance"
    (path / "wiki" / "references").mkdir(parents=True)
    (path / "config.md").write_text("---\ntitle: Attendance\n---\n\n# Wiki Configuration\n", encoding="utf-8")
    response = files_client.post(f"{COLLECTION}/adopt", json={"name": "attendance"})
    body = problem(response, 422, "invalid-input")
    assert "is missing" in body["detail"] and "llm-wiki lint --fix" in body["detail"]
    assert not (path / ".git").exists()
    # a refusal writes nothing: the registry of a root that held nothing is not there yet
    registered = (
        json.loads((hub.path / "wikis.json").read_text(encoding="utf-8"))["wikis"]
        if (hub.path / "wikis.json").exists()
        else {}
    )
    assert "attendance" not in registered


def test_adopting_a_name_that_cannot_name_a_library_is_refused(files_client):
    for name in ("hub", "Attendance", "with.dot"):
        response = files_client.post(f"{COLLECTION}/adopt", json={"name": name})
        problem(response, 422, "invalid-input")
    assert listed(files_client) == {"items": [], "next_offset": None}
