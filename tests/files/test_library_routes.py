"""The routes of the libraries under the ``files`` storage (LL-L2d-1b): making one, listing them,
reading one, changing its title and description, archiving and restoring it.

Each route is a thin layer on ``LibraryHub``: the tests ask the service, then look at what the root,
the library and its repository hold. They use real Git in temporary directories and no database.
"""

import json
from datetime import datetime

import jsonschema
from library_tools import git

from files.files_tools import (
    files_client,  # noqa: F401 - the fixture, imported for pytest
)
from lore_library import frontmatter

COLLECTION = "/v1/libraries"
FIELDS = {"id", "name", "title", "description", "status", "revision", "path", "created_at", "updated_at"}
ROOT_FILES = {"_index.md", "log.md", "topics", "wikis.json"}
TITLE = "考勤和休假制度"
HOURS = "全职员工的工作时间、请假和加班规定。"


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
    assert without_the_last_change(response.json()) == {
        **without_the_last_change(body),
        "status": "archived",
        "revision": 2,
        "path": "topics/.archive/attendance",
    }
    archived = response.json()
    assert not before.exists() and where(files_client, archived).is_dir()  # the directory was moved
    assert entry(files_client, body)["status"] == "archived"
    assert listed(files_client) == {"items": [], "next_offset": None}
    both = {"items": [archived], "next_offset": None}  # listed as archived, and among all
    assert listed(files_client, status="archived") == listed(files_client, status="all") == both
    problem(files_client.get(item(body)), 409, "library-archived")

    response = moved(files_client, body, 2, "restore")  # the revision the listing gave
    assert response.status_code == 200, response.text
    assert response.headers["etag"] == '"3"'
    assert without_the_last_change(response.json()) == {
        **without_the_last_change(body),
        "revision": 3,
    }
    restored = response.json()
    assert instant(restored["updated_at"]) >= instant(archived["updated_at"])
    assert before.is_dir() and entry(files_client, body)["status"] == "active"
    assert listed(files_client, status="archived") == {"items": [], "next_offset": None}
    assert read(files_client, body) == response.json()
    assert commits(files_client, body) == [
        "archive: restored topic attendance",
        "archive: archived topic attendance",
        "init: attendance",
    ]
