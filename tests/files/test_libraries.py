"""How a route of the ``files`` storage gets a library: ``OpenLibraries`` and the dependency
``opened_library`` (LL-L2d-1a).

No route of the service addresses a library yet (LL-L2d-1b and LL-L2d-1c add them), so the tests
hang one route of their own on a started service. It declares what every route with
``{library_id}`` will: ``library: DiskLibrary = Depends(opened_library)``.
"""

import json
import shutil

import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient

from files.files_tools import (
    files_client,  # noqa: F401 - the fixture, imported for pytest
    library_root,
    lock_is_free,
    no_database,
    runtime_dir,
)
from lore_library.app import create_app
from lore_library.config import FILES
from lore_library.files_api import OpenLibraries, opened_library
from lore_library.library_disk import DiskLibrary
from lore_library.library_git import LibraryError
from lore_library.library_hub import LibraryHub

NOBODY = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"  # a well-formed id, that of no library of the tests


def registered(client, name="notes"):
    """The id of a library that ``LibraryHub.create`` made below the root of the service."""
    with client.app.state.hub.create(name=name) as library:
        return library.config()["wiki_id"]


def status(client, library_id, status):
    """Change the status of the entry of ``library_id`` in ``wikis.json``, as archiving does."""
    path = client.app.state.hub.path / "wikis.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    entry = next(item for item in data["wikis"].values() if item.get("id") == library_id)
    entry["status"] = status
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def closed(held):
    """Whether a library or a library root, both held by one descriptor, has been closed."""
    return held._root is None


@pytest.fixture
def probe(tmp_path, monkeypatch):
    """A started service with one route of the test, which takes its library from
    ``opened_library``. It is hung after the contract was checked: the route is the test's, not the
    service's."""
    no_database(monkeypatch)
    root = library_root(tmp_path)
    root.mkdir()
    app = create_app(storage=FILES, library_root=root, runtime_dir=runtime_dir(tmp_path))
    router = APIRouter()

    @router.get("/probe/{library_id}", operation_id="probe")
    def route(library: DiskLibrary = Depends(opened_library)):  # noqa: B008 - as the design writes it
        return {"wiki_id": library.config()["wiki_id"]}

    app.include_router(router)
    with TestClient(app) as client:
        yield client


def problem(response, status, kind):
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["type"] == f"urn:lorelibrary:problem:{kind}"
    return response.json()


# -- OpenLibraries, called directly -----------------------------------------------------------


def test_a_library_is_opened_once_and_is_the_same_object_afterwards(files_client):
    libraries = files_client.app.state.libraries
    library_id = registered(files_client)
    first, second = libraries.get(library_id), libraries.get(library_id)
    assert isinstance(first, DiskLibrary) and first is second
    assert first.config()["wiki_id"] == library_id
    assert first.path.parent == files_client.app.state.hub.path / "topics"


def test_a_library_that_is_not_registered_is_not_found(files_client):
    libraries = files_client.app.state.libraries
    with pytest.raises(LibraryError) as refused:
        libraries.get(NOBODY)
    assert refused.value.reason == "library-not-found"  # the reason a route answers with 404


def test_an_archived_library_is_refused_even_when_it_was_open(files_client):
    libraries = files_client.app.state.libraries
    library_id = registered(files_client)
    opened = libraries.get(library_id)
    status(files_client, library_id, "archived")  # by hand, as LL-L2c-2b will by a route
    with pytest.raises(LibraryError) as refused:
        libraries.get(library_id)  # the registry is read first, every time
    assert refused.value.reason == "library-archived"
    status(files_client, library_id, "active")
    assert libraries.get(library_id) is opened  # nothing was dropped: the same object again


def test_forget_closes_the_library_and_the_next_get_opens_it_again(files_client):
    libraries = files_client.app.state.libraries
    library_id = registered(files_client)
    opened = libraries.get(library_id)
    libraries.forget(NOBODY)  # a library that is not open: nothing happens
    libraries.forget(library_id)
    assert closed(opened)
    again = libraries.get(library_id)
    assert again is not opened and not closed(again)
    assert again.config()["wiki_id"] == library_id


def test_the_service_closes_what_it_held_when_it_stops(tmp_path, monkeypatch):
    no_database(monkeypatch)
    root = library_root(tmp_path)
    root.mkdir()
    settings = {"library_root": root, "runtime_dir": runtime_dir(tmp_path)}
    with TestClient(create_app(storage=FILES, **settings)) as made:
        hub = made.app.state.hub
        assert isinstance(hub, LibraryHub) and hub.path == root
        with hub.create(name="first") as library:
            opened = made.app.state.libraries.get(library.config()["wiki_id"])
    assert closed(opened) and closed(hub)  # the libraries, then the root that lists them
    assert lock_is_free(runtime_dir(tmp_path), root)  # and the lock of the root went with them
    with TestClient(create_app(storage=FILES, **settings)):  # the root can be opened again
        pass


def test_the_service_uses_the_libraries_it_is_given(tmp_path, monkeypatch):
    no_database(monkeypatch)
    root = library_root(tmp_path)
    root.mkdir()
    with LibraryHub.open(root) as hub, hub.create(name="first") as library:
        library_id = library.config()["wiki_id"]
    given = OpenLibraries(LibraryHub.open(root))  # what a test passes is used as it is
    opened = given.get(library_id)
    try:
        settings = {"library_root": root, "runtime_dir": runtime_dir(tmp_path), "libraries": given}
        with TestClient(create_app(storage=FILES, **settings)) as made:
            assert made.app.state.libraries is given
            assert made.app.state.libraries.get(library_id) is opened
        assert closed(opened)  # and closed when the service stops
    finally:
        given.hub.close()


# -- through a route --------------------------------------------------------------------------


def test_a_route_takes_its_library_from_the_dependency(probe):
    library_id = registered(probe)
    assert probe.get(f"/probe/{library_id}").json() == {"wiki_id": library_id}


def test_a_route_answers_404_for_a_library_that_is_not_registered(probe):
    body = problem(probe.get(f"/probe/{NOBODY}"), 404, "library-not-found")
    assert body["detail"] == f"library-not-found: {NOBODY}"


def test_a_route_answers_409_for_an_archived_library(probe):
    library_id = registered(probe)
    status(probe, library_id, "archived")
    body = problem(probe.get(f"/probe/{library_id}"), 409, "library-archived")
    assert body["detail"].startswith("library-archived: ")


def test_a_route_answers_503_when_the_directory_of_a_library_is_gone(probe):
    library_id = registered(probe, name="gone")
    topics = probe.app.state.hub.path / "topics"
    shutil.move(topics / "gone", topics / "moved-away")
    body = problem(probe.get(f"/probe/{library_id}"), 503, "storage-failure")
    assert body["detail"].startswith("library-unavailable: ")
