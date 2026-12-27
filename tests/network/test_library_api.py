"""Whole-library membership over the files API, isolated PostgreSQL and a LightRAG stand-in."""

from uuid import uuid4

import pytest
from test_rebuild import (
    created_library,
    fake_lightrag,  # noqa: F401 - pytest fixture
    incremental,  # noqa: F401 - pytest fixture
    network_db,  # noqa: F401 - pytest fixture
    uploaded,
)

from lore_library.library_git import LibraryError
from lore_library.network.page_runtime import NETWORK_DATABASE_VARIABLE, NetworkRuntime


def path(network):
    return f"/v1/networks/{network}/libraries"


def select(client, network, library, *, first=True):
    response = client.post(path(network), json={"library_id": library})
    assert response.status_code == 200, response.text
    assert response.json() == {"network_id": network, "library_id": library, "first": first}


def memberships(client, network):
    response = client.get(path(network))
    assert response.status_code == 200, response.text
    return response.json()["items"]


def test_whole_library_is_shared_once_per_network(incremental, fake_lightrag, monkeypatch):  # noqa: F811
    client, index, a, b, shared = incremental
    service = index.network
    lib = created_library(client, "rainfall")["id"]
    raw = uploaded(client, lib, "reading.md", b"Synthetic rainfall reading.")
    library = index.libraries.get(lib)
    revision = library.revision()
    calls = []
    update = index.update_selected

    def counted(mappings):
        calls.append([(row["network_id"], row["source_id"]) for row in mappings])
        update(mappings)

    monkeypatch.setattr(index, "update_selected", counted)
    monkeypatch.setattr(index, "rebuild", lambda *_: pytest.fail("unexpected rebuild"))
    assert not client.cookies
    select(client, a, lib)
    assert [row["library_id"] for row in memberships(client, b)] == [shared]
    select(client, b, lib)
    for network in (a, b):
        rows = memberships(client, network)
        assert rows == service.list_libraries(network)
        assert [row["library_id"] for row in rows] == [shared, lib]
        assert all(row["network_id"] == network and not row["is_default"] for row in rows)
        select(client, network, lib, first=False)
        assert memberships(client, network) == rows
        mappings = service.list_mappings(network, library_id=lib)
        assert [m["source_id"] for m in mappings] == [raw["id"]]
    assert library.revision() == revision
    assert library.source(raw["id"]) == b"Synthetic rainfall reading."
    assert calls == [[(a, raw["id"])], [(b, raw["id"])]]
    assert len(fake_lightrag.inserted) == 2

    pending = uploaded(client, lib, "pending.md", b"Pending private material.")
    key = (lib, pending["id"], pending["version"])
    vote = service.approve(a, *key)
    refused = uploaded(client, lib, "refused.md", b"Rejected private material.")
    rejection = service.reject(b, lib, refused["id"], refused["version"], "Synthetic refusal")
    c = service.create_network("third")["id"]
    assert memberships(client, c) == []
    select(client, c, lib)
    assert [row["library_id"] for row in memberships(client, c)] == [lib]
    for network in (a, b, c):
        before = service.list_mappings(network, library_id=lib)
        select(client, network, lib, first=False)
        assert service.list_mappings(network, library_id=lib) == before
    assert service.locate(a, lib, source_id=pending["id"]) == vote
    assert service.source_rejection(lib, refused["id"]) == rejection
    assert {m["source_id"]: m["status"] for m in service.list_mappings(c)} == {
        raw["id"]: "approved",
        pending["id"]: "pending",
        refused["id"]: "rejected",
    }
    assert calls == [[(network, raw["id"])] for network in (a, b, c)]
    assert len(fake_lightrag.inserted) == 3
    assert all("private material" not in entry["text"] for entry in fake_lightrag.inserted)
    assert service.approve_with_result(b, *key)["activated_network_ids"] == []
    assert service.approve_with_result(c, *key)["activated_network_ids"] == sorted([a, b, c])


def test_invalid_requests_never_select_or_index(incremental, fake_lightrag, monkeypatch):  # noqa: F811
    client, index, a, b, _ = incremental
    before = [memberships(client, network) for network in (a, b)]
    lib = created_library(client, "available")["id"]
    source = uploaded(client, lib, "eligible.md", b"Eligible reading.")
    archived = created_library(client, "archived")
    response = client.post(
        f"/v1/libraries/{archived['id']}/archive", headers={"If-Match": f'"{archived["revision"]}"'}
    )
    assert response.status_code == 200, response.text
    monkeypatch.setattr(index, "update_selected", lambda *_: pytest.fail("unexpected update"))

    def refused(response, status=422, kind="invalid-input"):
        assert response.status_code == status, response.text
        assert response.headers["content-type"].startswith("application/problem+json")
        assert response.json()["type"] == f"urn:lorelibrary:problem:{kind}"

    valid = {"library_id": lib}
    for field, value in (
        ("source_id", source["id"]),
        ("file_ids", [source["id"]]),
        ("approved", True),
        ("status", "approved"),
        ("index_status", "indexed"),
        ("remove", True),
    ):
        refused(client.post(path(a), json={**valid, field: value}))
        refused(client.post(path(a), json=valid, params={field: "1"}))
    for body in ({}, [], {"library_id": None}, {"library_id": " "}, {"library_id": 1}):
        refused(client.post(path(a), json=body))
    headers = {"Content-Type": "application/json"}
    refused(client.post(path(a), content=b'{"library_id": "\\ud800"}', headers=headers))
    refused(client.post(path(a), content=b"{", headers=headers), 400, "malformed-json")
    refused(client.post(path(a), json={"library_id": str(uuid4())}), 404, "library-not-found")
    conflict = client.post(path(a), json={"library_id": archived["id"]})
    refused(conflict, 409, "library-archived")
    assert "topics/.archive" not in conflict.text
    missing = str(uuid4())
    for request in (client.get, lambda url: client.post(url, json=valid)):
        refused(request(path("bad-id")))
        refused(request(path(missing)), 404, "network-not-found")
    assert [memberships(client, network) for network in (a, b)] == before
    assert not index.network.list_mappings(a) and not index.network.list_mappings(b)
    assert not fake_lightrag.inserted


def test_membership_survives_failed_or_unconfigured_index(incremental, fake_lightrag):  # noqa: F811
    client, index, a, b, _ = incremental
    lib = created_library(client, "observatory")["id"]
    uploaded(client, lib, "fault.md", b"Synthetic processing failure.")
    fake_lightrag.fail_processing_if_text_contains = "Synthetic processing failure"
    select(client, a, lib)
    assert index.status(a)["documents"][0]["error"]
    select(client, a, lib, first=False)
    client.app.state.network = NetworkRuntime(index.network, None)
    select(client, b, lib)
    for network in (a, b):
        assert memberships(client, network)[-1]["library_id"] == lib
    assert index.status(b)["documents"] == []
    assert len(fake_lightrag.inserted) == 1


def test_membership_storage_failures_are_public_problems(incremental, monkeypatch):  # noqa: F811
    client, index, a, _, lib = incremental

    def unavailable(library_id):
        raise LibraryError("hub-unavailable", "/private/synthetic/root")

    monkeypatch.setattr(index.libraries, "get", unavailable)
    response = client.post(path(a), json={"library_id": lib})
    assert response.status_code == 503
    assert response.json()["type"] == "urn:lorelibrary:problem:storage-failure"
    assert "/private/synthetic" not in response.text
    monkeypatch.delenv(NETWORK_DATABASE_VARIABLE, raising=False)
    client.app.state.network = None
    for response in (client.get(path(a)), client.post(path(a), json={"library_id": lib})):
        assert response.status_code == 503
        assert response.json()["type"] == "urn:lorelibrary:problem:persistence-unavailable"
